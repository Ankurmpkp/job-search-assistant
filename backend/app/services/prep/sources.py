"""Readers for each company's own careers site. Plain HTTP and parsing, no model calls.

Each source has two steps, so the cheap list can be filtered before the slow detail fetch:
- list_postings(): recent US postings with id, title, locations and posted date
- detail(posting): the posting's full text (description and qualifications)

Requests go through job_fetch.Fetcher, which only reaches public addresses and caps size.
"""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree

from app.services.job_fetch import Fetcher, FetchError, _from_jsonld, html_to_text

BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
# What a browser sends when it opens a page. Meta answers HTTP 400 to requests that look scripted.
PAGE_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


@dataclass
class Posting:
    company: str
    external_id: str
    title: str
    url: str
    locations: list[str] = field(default_factory=list)
    posted_on: date | None = None
    us: bool = True
    text: str = ""  # description + qualifications, once read
    required: str = ""  # minimum / basic qualifications only, for the years and clearance checks
    meta: dict = field(default_factory=dict)


class Source:
    key = ""
    name = ""
    pause = 0.0  # seconds between requests

    def __init__(self, fetcher: Fetcher | None = None, pause: float | None = None):
        self.f = fetcher or Fetcher()
        if pause is not None:
            self.pause = pause

    def _get_json(self, url: str, **kw):
        """GET JSON politely: pause between calls, back off on HTTP 429 up to 3 times."""
        for attempt in range(4):
            if self.pause:
                time.sleep(self.pause)
            try:
                return self.f.get_json(url, **kw)
            except FetchError as e:
                if "429" in str(e) and attempt < 3:
                    time.sleep(max(self.pause, 1) * 10)
                    continue
                raise
        raise FetchError("rate limited")

    def list_postings(self, since: date) -> list[Posting]:
        raise NotImplementedError

    def detail(self, p: Posting) -> Posting:
        return p


def _us(loc: str) -> bool:
    loc = loc.lower()
    return any(k in loc for k in ("united states", "usa", ", us", "us,", "remote - us", "remote, us")) or bool(
        re.search(r"\b(us|u\.s\.)\b", loc))


def _parse_date(s: str) -> date | None:
    s = (s or "").strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:25] if "T" in s else s, fmt).date()
        except ValueError:
            continue
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return date.fromisoformat(m.group(1)) if m else None


def _text(*parts: str) -> str:
    return "\n\n".join(html_to_text(html.unescape(p)) for p in parts if p)


# ---- Amazon ------------------------------------------------------------------

class Amazon(Source):
    """amazon.jobs public search JSON, newest first."""

    key, name = "amazon", "Amazon"
    QUERIES = ("software development engineer", "software engineer")
    URL = "https://www.amazon.jobs/en/search.json"

    def list_postings(self, since: date) -> list[Posting]:
        out: dict[str, Posting] = {}
        for q in self.QUERIES:
            for offset in range(0, 500, 100):
                d = self._get_json(self.URL, params={"base_query": q, "country": "USA", "sort": "recent",
                                                     "result_limit": 100, "offset": offset})
                jobs = d.get("jobs") or []
                older = 0
                for j in jobs:
                    posted = _parse_date(j.get("posted_date", ""))
                    if posted and posted < since:
                        older += 1
                        continue
                    jid = str(j.get("id_icims") or j.get("id") or "")
                    if not jid or jid in out:
                        continue
                    loc = j.get("normalized_location") or j.get("location") or ""
                    req = j.get("basic_qualifications", "")
                    out[jid] = Posting(
                        company=self.key, external_id=jid, title=j.get("title", ""), posted_on=posted,
                        url="https://www.amazon.jobs" + j["job_path"] if j.get("job_path") else f"https://www.amazon.jobs/en/jobs/{jid}",
                        locations=[loc] if loc else [],
                        us=j.get("country_code") in ("USA", "US") or (not j.get("country_code") and (not loc or _us(loc))),
                        text=_text(j.get("description", ""), "Basic qualifications\n" + req,
                                   "Preferred qualifications\n" + j.get("preferred_qualifications", "")),
                        required=_text(req))
                if not jobs or older == len(jobs):
                    break
        return list(out.values())


# ---- Microsoft ---------------------------------------------------------------

class Microsoft(Source):
    """Microsoft's careers search API (newest first, 10 per page) and its position details."""

    key, name = "microsoft", "Microsoft"
    pause = 3.0
    QUERIES = ("software engineer", "site reliability engineer")
    HOME = "https://apply.careers.microsoft.com/careers"
    SEARCH = "https://apply.careers.microsoft.com/api/pcsx/search"
    DETAIL = "https://apply.careers.microsoft.com/api/pcsx/position_details"
    H = {"User-Agent": BROWSER_UA, "Accept": "application/json"}

    def _start_session(self) -> None:
        """The API answers 429 "Please try again later" to calls without the cookies its search page sets,
        so load the page once first; the client keeps the cookies for the API calls."""
        try:
            self.f.request("GET", self.HOME, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"},
                           params={"query": "software engineer", "location": "United States", "sort_by": "timestamp"})
        except FetchError:
            pass  # the search call below reports the real error if the API still refuses

    def list_postings(self, since: date) -> list[Posting]:
        self._start_session()
        cutoff = datetime.combine(since, datetime.min.time(), tzinfo=timezone.utc).timestamp() - 5 * 3600
        out: dict[str, Posting] = {}
        for q in self.QUERIES:
            for start in range(0, 300, 10):
                d = self._get_json(self.SEARCH, headers=self.H, params={
                    "domain": "microsoft.com", "query": q, "location": "United States", "start": start,
                    "sort_by": "timestamp", "filter_include_remote": 1})
                ps = (d.get("data") or {}).get("positions") or []
                fresh = [p for p in ps if (p.get("postedTs") or 0) >= cutoff]
                for p in fresh:
                    pid = str(p.get("id"))
                    if pid in out:
                        continue
                    locs = p.get("locations") or []
                    locs = [x if isinstance(x, str) else x.get("name", "") for x in locs]
                    out[pid] = Posting(
                        company=self.key, external_id=pid, title=p.get("name", ""), locations=locs,
                        url=f"https://apply.careers.microsoft.com/careers/job/{pid}",
                        posted_on=datetime.fromtimestamp(p["postedTs"], timezone.utc).date() if p.get("postedTs") else None,
                        us=not locs or any(_us(x) for x in locs), meta={"display_id": p.get("displayJobId")})
                if len(fresh) < len(ps) or not ps:
                    break
        return list(out.values())

    def detail(self, p: Posting) -> Posting:
        d = self._get_json(self.DETAIL, headers=self.H,
                           params={"position_id": p.external_id, "domain": "microsoft.com", "hl": "en"})
        body = html_to_text(html.unescape((d.get("data") or {}).get("jobDescription", "")))
        p.text = body
        m = re.search(r"required\s+qualifications?:?(.*?)(preferred\s+qualifications?|other\s+requirements|$)", body, re.S | re.I)
        p.required = m.group(1) if m else body
        lvl = re.search(r"\bIC\s?(\d)\b", body)
        if lvl:
            p.meta["level"] = f"IC{lvl.group(1)}"
        return p


# ---- Apple -------------------------------------------------------------------

class Apple(Source):
    """jobs.apple.com search API (needs its CSRF token first) and job details."""

    key, name = "apple", "Apple"
    pause = 1.0
    BASE = "https://jobs.apple.com"
    QUERIES = ("software engineer",)

    def list_postings(self, since: date) -> list[Posting]:
        r = self.f.request("GET", f"{self.BASE}/api/v1/CSRFToken", headers={"User-Agent": BROWSER_UA})
        token = r.headers.get("x-apple-csrf-token", "")
        if not token:
            raise FetchError("Apple did not return a session token")
        h = {"User-Agent": BROWSER_UA, "x-apple-csrf-token": token, "Content-Type": "application/json",
             "Accept": "application/json", "Cookie": "; ".join(f"{k}={v}" for k, v in r.cookies.items())}
        out: dict[str, Posting] = {}
        for q in self.QUERIES:
            for page in range(1, 15):
                if self.pause:
                    time.sleep(self.pause)
                # Without "format" the API answers 200 with zero results.
                body = {"query": q, "filters": {"locations": ["postLocation-USA"]}, "page": page,
                        "locale": "en-us", "sort": "newest",
                        "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
                resp = self.f.request("POST", f"{self.BASE}/api/v1/search", headers=h, content=json.dumps(body))
                try:
                    d = resp.json()
                except json.JSONDecodeError as e:
                    raise FetchError("unexpected response from Apple's job search") from e
                rows = (d.get("res") or d).get("searchResults") or []
                older = 0
                for j in rows:
                    posted = _parse_date(j.get("postDateInGMT", "") or j.get("postingDate", ""))
                    if posted and posted < since:
                        older += 1
                        continue
                    pid = str(j.get("positionId") or j.get("id") or "")
                    if not pid or pid in out:
                        continue
                    slug = j.get("transformedPostingTitle") or ""
                    locs = [x.get("name", "") for x in j.get("locations") or [] if isinstance(x, dict)]
                    out[pid] = Posting(company=self.key, external_id=pid, title=j.get("postingTitle", ""),
                                       url=f"{self.BASE}/en-us/details/{pid}/{slug}", locations=locs, posted_on=posted,
                                       us=True, text=_text(j.get("jobSummary", "")))
                if not rows or older == len(rows):
                    break
        # One role posted in several cities shares the number before the dash.
        merged: dict[str, Posting] = {}
        for p in out.values():
            base = p.external_id.split("-")[0]
            if base in merged:
                merged[base].locations += [x for x in p.locations if x not in merged[base].locations]
            else:
                merged[base] = p
        return list(merged.values())

    def detail(self, p: Posting) -> Posting:
        d = self._get_json(f"{self.BASE}/api/v1/jobDetails/{p.external_id}", params={"locale": "en-us"},
                           headers={"User-Agent": BROWSER_UA, "Accept": "application/json"})
        d = d.get("res") or d
        p.required = _text(d.get("minimumQualifications", ""))
        p.text = _text(d.get("jobSummary", ""), d.get("description", ""), d.get("responsibilities", ""),
                       "Minimum qualifications\n" + d.get("minimumQualifications", ""),
                       "Preferred qualifications\n" + d.get("preferredQualifications", ""))
        lvl = re.search(r"\bICT\s?(\d)\b", d.get("highJobTitle") or "") or re.search(r"\bICT\s?(\d)\b", json.dumps(d))
        if lvl:
            p.meta["level"] = f"ICT{lvl.group(1)}"
        return p


# ---- Meta --------------------------------------------------------------------

class Meta(Source):
    """Meta's search page is script-rendered, so new job ids come from its sitemap and details from JSON-LD.

    The sitemap lists every open role at /profile/job_details/<id>/, and every <lastmod> is the time the
    sitemap was built, so it says nothing about when a role was posted. New roles are found by id instead:
    the first run records every id as a baseline (see run.scan_company) and later runs read only new ids.
    """

    key, name = "meta", "Meta"
    pause = 1.0
    SITEMAP = "https://www.metacareers.com/jobs/sitemap.xml"

    def list_postings(self, since: date) -> list[Posting]:
        r = self.f.request("GET", self.SITEMAP, headers=PAGE_HEADERS)
        try:
            root = ElementTree.fromstring(r.content)
        except ElementTree.ParseError as e:
            raise FetchError("could not read Meta's sitemap") from e
        out = []
        for url in root.iter():
            if not url.tag.endswith("url"):
                continue
            loc = next((c.text for c in url if c.tag.endswith("loc")), "") or ""
            lastmod = next((c.text for c in url if c.tag.endswith("lastmod")), "") or ""
            m = re.search(r"/(?:jobs|job_details)/(\d+)", loc)
            if not m:
                continue
            out.append(Posting(company=self.key, external_id=m.group(1), title="", url=loc.strip(),
                               posted_on=None, meta={"lastmod": lastmod}))
        return out

    def detail(self, p: Posting) -> Posting:
        if self.pause:
            time.sleep(self.pause)
        r = self.f.request("GET", p.url, headers=PAGE_HEADERS)
        jp = _from_jsonld(r.text)
        if not jp:
            raise FetchError("no job data on the page")
        p.title = jp.get("title", "") or p.title
        p.posted_on = _parse_date(jp.get("datePosted", "")) or p.posted_on
        places = jp.get("jobLocation") or []
        places = places if isinstance(places, list) else [places]
        locs, us = [], False
        for pl in places:
            addr = (pl or {}).get("address") or {} if isinstance(pl, dict) else {}
            if isinstance(addr, dict):
                locs.append(", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion")) if x)
                            or str(addr.get("addressCountry", "")))
                country = addr.get("addressCountry")
                country = country.get("name", "") if isinstance(country, dict) else str(country or "")
                us = us or country.upper() in ("US", "USA", "UNITED STATES")
        p.locations, p.us = [x for x in locs if x], us
        quals = jp.get("qualifications", "")
        quals = "\n".join(quals) if isinstance(quals, list) else str(quals)
        resp = jp.get("responsibilities", "")
        resp = "\n".join(resp) if isinstance(resp, list) else str(resp)
        p.required = _text(quals)
        p.text = _text(jp.get("description", ""), "Responsibilities\n" + resp, "Minimum qualifications\n" + quals)
        return p


SOURCES: dict[str, type[Source]] = {s.key: s for s in (Amazon, Microsoft, Apple, Meta)}


def lookback_start(today: date, days: int) -> date:
    return today - timedelta(days=max(days, 0))
