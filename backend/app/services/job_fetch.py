"""Fetch a job posting from its URL, as plain text. No model call.

Known applicant-tracking systems are read through their public JSON endpoints, which are
stable and complete. Anything else falls back to the page's schema.org JobPosting data, then
to the visible page text. Sites that block automated access (LinkedIn, Indeed, Glassdoor)
are refused up front with a clear message, so the user can paste the text instead.

Fetching is restricted: http(s) only, public IP addresses only (checked on every redirect),
a size cap and a timeout, so a pasted URL cannot be used to reach internal services.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10.0
MAX_REDIRECTS = 4
USER_AGENT = "Mozilla/5.0 (compatible; job-search-assistant/1.0; personal use)"

BLOCKED_HOSTS = {
    "linkedin.com": "LinkedIn",
    "indeed.com": "Indeed",
    "glassdoor.com": "Glassdoor",
    "ziprecruiter.com": "ZipRecruiter",
}


class FetchError(ValueError):
    pass


@dataclass
class FetchedJob:
    text: str
    title: str = ""
    company: str = ""
    location: str = ""
    apply_url: str = ""
    source: str = "page"


# ---- html to text -------------------------------------------------------

_BLOCK = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "section", "article", "tr", "header", "footer"}
_SKIP = {"script", "style", "noscript", "svg", "nav", "form", "button", "iframe", "template"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP and self.skip:
            self.skip -= 1
        elif tag in _BLOCK or tag == "li":
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    p = _Text()
    p.feed(markup)
    text = "".join(p.parts)
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    out, blank = [], False
    for ln in lines:
        if ln in ("", "-"):
            blank = bool(out)
            continue
        if blank:
            out.append("")
        out.append(ln)
        blank = False
    return "\n".join(out).strip()


# ---- safe http ------------------------------------------------------------

def _check_public(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError("only http(s) links are supported")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise FetchError(f"could not resolve {u.hostname}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise FetchError("that link points to a private address")


class Fetcher:
    """Small wrapper so tests can inject an httpx transport and skip DNS checks."""

    def __init__(self, transport: httpx.BaseTransport | None = None, check_ips: bool = True):
        self.client = httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False,
                                   headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8"})
        self.check_ips = check_ips

    def request(self, method: str, url: str, **kw) -> httpx.Response:
        for _ in range(MAX_REDIRECTS + 1):
            if self.check_ips:
                _check_public(url)
            with self.client.stream(method, url, **kw) as r:
                if r.status_code in (301, 302, 303, 307, 308) and "location" in r.headers:
                    url = urljoin(url, r.headers["location"])
                    if r.status_code == 303:
                        method, kw = "GET", {}
                    continue
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError("page is too large")
                # iter_bytes() already decompressed the body, so drop the encoding headers.
                headers = {k: v for k, v in r.headers.items() if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
                resp = httpx.Response(r.status_code, headers=headers, content=body, request=r.request)
            if resp.status_code in (401, 403, 429):
                raise FetchError(f"the site refused automated access (HTTP {resp.status_code}); paste the posting text instead")
            if resp.status_code >= 400:
                raise FetchError(f"could not load the posting (HTTP {resp.status_code})")
            return resp
        raise FetchError("too many redirects")

    def get_json(self, url: str, **kw):
        try:
            return self.request("GET", url, **kw).json()
        except json.JSONDecodeError as e:
            raise FetchError("unexpected response from the job board") from e


# ---- known job boards -----------------------------------------------------

def _greenhouse(f: Fetcher, url: str, u) -> FetchedJob | None:
    host = u.hostname or ""
    parts = [p for p in u.path.split("/") if p]
    board = job_id = None
    if host.endswith("greenhouse.io") and "jobs" in parts:
        i = parts.index("jobs")
        if i >= 1 and i + 1 < len(parts):
            board, job_id = parts[i - 1], parts[i + 1]
    q = parse_qs(u.query)
    if not job_id and "gh_jid" in q:
        job_id = q["gh_jid"][0]
        board = (q.get("for") or q.get("board") or [None])[0]
    if not (board and job_id and job_id.isdigit()):
        return None
    d = f.get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
    body = html_to_text(html.unescape(d.get("content", "")))
    company = d.get("company_name") or board.replace("-", " ").title()
    return FetchedJob(text=body, title=d.get("title", ""), company=company,
                      location=(d.get("location") or {}).get("name", ""), apply_url=d.get("absolute_url") or url,
                      source="greenhouse")


def _lever(f: Fetcher, url: str, u) -> FetchedJob | None:
    if not (u.hostname or "").endswith("lever.co"):
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    company, posting = parts[0], parts[1]
    d = f.get_json(f"https://api.lever.co/v0/postings/{company}/{posting}")
    chunks = [d.get("descriptionPlain") or html_to_text(d.get("description", ""))]
    for lst in d.get("lists", []):
        chunks.append(f"{lst.get('text', '')}\n" + html_to_text(lst.get("content", "")))
    if d.get("additionalPlain"):
        chunks.append(d["additionalPlain"])
    cats = d.get("categories") or {}
    return FetchedJob(text="\n\n".join(c for c in chunks if c), title=d.get("text", ""),
                      company=company.replace("-", " ").title(), location=cats.get("location", ""),
                      apply_url=d.get("applyUrl") or url, source="lever")


def _ashby(f: Fetcher, url: str, u) -> FetchedJob | None:
    if not (u.hostname or "").endswith("ashbyhq.com"):
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    org, job_id = parts[0], parts[1]
    d = f.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{org}", params={"includeCompensation": "true"})
    job = next((j for j in d.get("jobs", []) if j.get("id") == job_id), None)
    if job is None:
        raise FetchError("posting not found on that Ashby job board (it may be closed)")
    text = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml", ""))
    return FetchedJob(text=text, title=job.get("title", ""), company=org.replace("-", " ").title(),
                      location=job.get("location", ""), apply_url=job.get("applyUrl") or url, source="ashby")


def _workday(f: Fetcher, url: str, u) -> FetchedJob | None:
    host = u.hostname or ""
    if "myworkdayjobs.com" not in host:
        return None
    tenant = host.split(".")[0]
    parts = [p for p in u.path.split("/") if p]
    if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]):
        parts = parts[1:]  # locale prefix, e.g. en-US
    if "job" not in parts:
        return None
    i = parts.index("job")
    site, rest = parts[i - 1] if i >= 1 else "", "/".join(parts[i + 1:])
    if not (site and rest):
        return None
    d = f.get_json(f"https://{host}/wday/cxs/{tenant}/{site}/job/{rest}", headers={"Accept": "application/json"})
    info = d.get("jobPostingInfo") or {}
    org = (d.get("hiringOrganization") or {}).get("name", "") or tenant.title()
    return FetchedJob(text=html_to_text(info.get("jobDescription", "")), title=info.get("title", ""), company=org,
                      location=info.get("location", ""), apply_url=info.get("externalUrl") or url, source="workday")


def _from_jsonld(markup: str) -> dict | None:
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', markup, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and "JobPosting" in str(it.get("@type", "")):
                return it
    return None


def _generic(f: Fetcher, url: str) -> FetchedJob:
    r = f.request("GET", url)
    markup = r.text
    jp = _from_jsonld(markup)
    if jp:
        org = jp.get("hiringOrganization") or {}
        loc = jp.get("jobLocation") or {}
        if isinstance(loc, list):
            loc = loc[0] if loc else {}
        addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
        location = ", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion")) if x) if isinstance(addr, dict) else ""
        return FetchedJob(text=html_to_text(html.unescape(jp.get("description", ""))), title=jp.get("title", ""),
                          company=org.get("name", "") if isinstance(org, dict) else "", location=location,
                          apply_url=str(r.url), source="jsonld")
    main = re.search(r"<main\b.*?</main>", markup, re.S | re.I)
    text = html_to_text(main.group(0) if main else markup)
    title = re.search(r"<title[^>]*>(.*?)</title>", markup, re.S | re.I)
    return FetchedJob(text=text, title=html.unescape(title.group(1)).strip()[:200] if title else "",
                      apply_url=str(r.url), source="page")


def fetch_job(url: str, fetcher: Fetcher | None = None) -> FetchedJob:
    url = url.strip()
    u = urlparse(url)
    host = (u.hostname or "").lower()
    for domain, name in BLOCKED_HOSTS.items():
        if host == domain or host.endswith("." + domain):
            raise FetchError(f"{name} blocks automated access. Open the posting, copy the description and paste it instead "
                             "(or use the company's own careers link)")
    f = fetcher or Fetcher()
    job = None
    try:
        for reader in (_greenhouse, _lever, _ashby, _workday):
            job = reader(f, url, u)
            if job:
                break
        job = job or _generic(f, url)
    except httpx.HTTPError as e:
        raise FetchError(f"could not load the posting ({type(e).__name__}); paste the posting text instead") from e
    if len(job.text) < 200:
        raise FetchError("could not find the job description on that page; paste the posting text instead")
    return job


def as_posting_text(job: FetchedJob) -> str:
    """Header lines the triage extractor reads first, then the description."""
    head = [x for x in (job.title, job.company, job.location) if x]
    return "\n".join(head) + "\n\n" + job.text if head else job.text
