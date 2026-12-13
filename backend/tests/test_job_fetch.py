import json

import httpx
import pytest

from app.services import job_fetch as jf

DESC = "<p>We build payments infrastructure.</p><h3>Requirements</h3><ul><li>5+ years of Python and Django</li>" \
       "<li>PostgreSQL and REST APIs</li><li>Kubernetes experience</li></ul><p>" + "Details about the role. " * 12 + "</p>"


def _fetcher(routes: dict):
    def handler(req: httpx.Request):
        key = f"{req.method} {req.url.copy_with(query=None)}"
        if key not in routes:
            return httpx.Response(404)
        v = routes[key]
        if isinstance(v, httpx.Response):
            return v
        if isinstance(v, (dict, list)):
            return httpx.Response(200, json=v)
        return httpx.Response(200, text=v, headers={"content-type": "text/html"})
    return jf.Fetcher(transport=httpx.MockTransport(handler), check_ips=False)


def test_greenhouse():
    f = _fetcher({"GET https://boards-api.greenhouse.io/v1/boards/acme/jobs/123": {
        "title": "Backend Engineer", "location": {"name": "Remote"}, "content": json.dumps(DESC)[1:-1]
        .replace("<", "&lt;").replace(">", "&gt;"), "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/123",
        "company_name": "Acme"}})
    j = jf.fetch_job("https://job-boards.greenhouse.io/acme/jobs/123", f)
    assert (j.title, j.company, j.location, j.source) == ("Backend Engineer", "Acme", "Remote", "greenhouse")
    assert "- 5+ years of Python and Django" in j.text


def test_greenhouse_embed_query():
    f = _fetcher({"GET https://boards-api.greenhouse.io/v1/boards/acme/jobs/77": {"title": "SWE", "content": DESC}})
    assert jf.fetch_job("https://acme.com/careers?gh_jid=77&for=acme", f).title == "SWE"


def test_lever():
    f = _fetcher({"GET https://api.lever.co/v0/postings/globex/abc-1": {
        "text": "Software Engineer", "descriptionPlain": "Globex makes things. " * 10,
        "lists": [{"text": "What you need", "content": "<li>Go</li><li>PostgreSQL</li>"}],
        "categories": {"location": "Raleigh, NC"}, "applyUrl": "https://jobs.lever.co/globex/abc-1/apply"}})
    j = jf.fetch_job("https://jobs.lever.co/globex/abc-1", f)
    assert j.title == "Software Engineer" and j.location == "Raleigh, NC" and "- Go" in j.text
    assert j.apply_url.endswith("/apply")


def test_ashby():
    f = _fetcher({"GET https://api.ashbyhq.com/posting-api/job-board/initech": {"jobs": [
        {"id": "x1", "title": "Platform Engineer", "location": "NYC", "descriptionPlain": "Build the platform. " * 15}]}})
    j = jf.fetch_job("https://jobs.ashbyhq.com/initech/x1", f)
    assert j.title == "Platform Engineer" and j.source == "ashby"
    with pytest.raises(jf.FetchError, match="not found"):
        jf.fetch_job("https://jobs.ashbyhq.com/initech/nope", f)


def test_workday():
    f = _fetcher({"GET https://umbrella.wd5.myworkdayjobs.com/wday/cxs/umbrella/External/job/Raleigh/Backend-Dev_R123": {
        "jobPostingInfo": {"title": "Backend Developer", "location": "Raleigh", "jobDescription": DESC},
        "hiringOrganization": {"name": "Umbrella Corp"}}})
    j = jf.fetch_job("https://umbrella.wd5.myworkdayjobs.com/en-US/External/job/Raleigh/Backend-Dev_R123", f)
    assert (j.title, j.company) == ("Backend Developer", "Umbrella Corp")


def test_generic_jsonld_and_plain_page():
    ld = {"@context": "https://schema.org", "@type": "JobPosting", "title": "API Engineer", "description": DESC,
          "hiringOrganization": {"@type": "Organization", "name": "Hooli"},
          "jobLocation": {"address": {"addressLocality": "Austin", "addressRegion": "TX"}}}
    page = f'<html><head><title>x</title><script type="application/ld+json">{json.dumps(ld)}</script></head><body>nav</body></html>'
    plain = f"<html><head><title>Data Engineer - Pied Piper</title></head><body><nav>menu</nav><main>{DESC}</main></body></html>"
    f = _fetcher({"GET https://careers.hooli.com/jobs/1": page, "GET https://piedpiper.com/jobs/2": plain})
    j = jf.fetch_job("https://careers.hooli.com/jobs/1", f)
    assert (j.title, j.company, j.location, j.source) == ("API Engineer", "Hooli", "Austin, TX", "jsonld")
    p = jf.fetch_job("https://piedpiper.com/jobs/2", f)
    assert p.title.startswith("Data Engineer") and "menu" not in p.text and "Kubernetes" in p.text


def test_refusals():
    with pytest.raises(jf.FetchError, match="LinkedIn blocks"):
        jf.fetch_job("https://www.linkedin.com/jobs/view/123")
    with pytest.raises(jf.FetchError, match="private address"):
        jf.fetch_job("http://127.0.0.1:8000/admin")
    with pytest.raises(jf.FetchError, match="http"):
        jf.fetch_job("file:///etc/passwd")
    f = _fetcher({"GET https://a.com/j": httpx.Response(403), "GET https://b.com/j": "<html><main>short</main></html>"})
    with pytest.raises(jf.FetchError, match="refused automated access"):
        jf.fetch_job("https://a.com/j", f)
    with pytest.raises(jf.FetchError, match="could not find"):
        jf.fetch_job("https://b.com/j", f)


def test_redirect_is_rechecked(monkeypatch):
    calls = []

    def check(url):
        calls.append(url)
        if "10.0.0.1" in url:
            raise jf.FetchError("that link points to a private address")

    monkeypatch.setattr(jf, "_check_public", check)
    t = httpx.MockTransport(lambda req: httpx.Response(302, headers={"location": "http://10.0.0.1/internal"}))
    with pytest.raises(jf.FetchError, match="private"):
        jf.fetch_job("https://evil.example/job", jf.Fetcher(transport=t))
    assert calls == ["https://evil.example/job", "http://10.0.0.1/internal"]


def test_gzip_page_and_network_errors():
    import gzip

    page = f"<html><head><title>Role</title></head><body><main>{DESC}</main></body></html>".encode()
    gz = httpx.Response(200, content=gzip.compress(page), headers={"content-type": "text/html", "content-encoding": "gzip"})

    def handler(req):
        if req.url.host == "down.example":
            raise httpx.ConnectError("boom")
        return gz

    f = jf.Fetcher(transport=httpx.MockTransport(handler), check_ips=False)
    assert "Kubernetes" in jf.fetch_job("https://gz.example/job", f).text
    with pytest.raises(jf.FetchError, match="could not load the posting"):
        jf.fetch_job("https://down.example/job", f)
