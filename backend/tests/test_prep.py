"""Daily prep: scan, filter, score, queue with slot limits, expire, prepare, and the row actions."""

import json
from datetime import date, timedelta

import httpx

from app.models_prep import PrepCompany, PrepItem, PrepSeen
from app.services import job_fetch as jf
from app.services.prep import email as prep_email
from app.services.prep import filters
from app.services.prep import run as prep
from app.services.prep import sources as src
from app.services.prep.sources import Posting, Source

TODAY = date(2026, 12, 14)


class Stub(Source):
    def __init__(self, key, postings, fail_detail=()):
        super().__init__(fetcher=object(), pause=0)
        self.key, self.name, self.postings, self.fail = key, key.title(), postings, set(fail_detail)
        self.details = 0

    def list_postings(self, since):
        return list(self.postings)

    def detail(self, p):
        self.details += 1
        if p.external_id in self.fail:
            raise jf.FetchError("blocked")
        return p


def _posting(key, i, title="Software Engineer II", text=None, required="3+ years of software development"):
    return Posting(company=key, external_id=str(i), title=title, url=f"https://{key}.example/jobs/{i}",
                   locations=["Seattle, WA, USA"], posted_on=TODAY, text=text or "", required=required)


def _load(client, sample):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    client.put("/api/resumes", json={"name": "fullstack", "text": sample["resume_fullstack"]})


def _agent_finish(fake):
    fake.responders["agent_step"] = lambda req: {"thought": "", "resume": "", "verdict": "maybe",
                                                 "summary": "ok", "action": "finish"}


def _only(db, key, **kw):
    prep.ensure_companies(db)
    for c in db.query(PrepCompany):
        c.enabled = c.key == key
        if c.key == key:
            for k, v in kw.items():
                setattr(c, k, v)
    db.commit()


def test_years_reading():
    assert filters.years_required("3+ years of non-internship professional software development experience") == 3
    assert filters.years_required("8+ years of experience OR 4+ years with a PhD") == 8
    assert filters.years_required("Bachelor's and 4+ years OR Master's and 3+ years") == 3
    assert filters.years_required("5+ years coding\n2+ years with Python") == 5
    assert filters.years_required("Experience with APIs") is None


def test_title_and_detail_filters():
    assert filters.title_reason(_posting("x", 1, "Senior Software Engineer")) is None
    assert filters.title_reason(_posting("x", 1, "Principal Software Engineer")).startswith("title")
    assert filters.title_reason(_posting("x", 1, "Data Center Technician")) is not None
    p = _posting("x", 1, required="6+ years of experience")
    assert filters.detail_reason(p, 4) == "asks 6+ years"
    p = _posting("x", 1, text="Must be able to obtain an active Secret security clearance")
    assert filters.detail_reason(p, 4).startswith("requires")
    p = _posting("x", 1)
    p.meta["level"] = "IC5"
    assert filters.detail_reason(p, 4) == "level IC5"


def test_run_queues_ranks_and_respects_meta_slots(client, db, sample, fake, llm):
    _load(client, sample)
    _agent_finish(fake)
    _only(db, "meta", min_fit=0)
    db.add(PrepSeen(company="meta", external_id="old", outcome="baseline"))  # not a first run
    db.commit()
    ps = [_posting("meta", i, text=sample["job_backend"]) for i in range(1, 6)]
    ps.append(_posting("meta", 9, title="Staff Software Engineer", text=sample["job_backend"]))
    ps.append(_posting("meta", 10, text=sample["job_backend"], required="7+ years of experience"))
    rec = prep.run(db, llm, sources={"meta": Stub("meta", ps)}, today=TODAY, send_email=False)
    st = rec.companies["meta"]
    assert rec.status == "done"
    assert st["kept"] == 5 and st["queued_new"] == 3 and st["queued_hold"] == 2
    assert st["dropped"]["title"] == 1 and st["dropped"]["asks years"] == 1
    assert st["slots"] == {"sent": 0, "limit": 3, "window_days": 90, "open": 3}
    # A second run sees nothing new: every posting is remembered.
    rec2 = prep.run(db, llm, sources={"meta": Stub("meta", ps)}, today=TODAY, send_email=False)
    assert rec2.companies["meta"]["new"] == 0
    # Agent ran on the NEW rows only (up to the daily number).
    items = db.query(PrepItem).all()
    assert sum(1 for i in items if i.agent_run_id) == 3
    assert all(i.agent_run_id is None for i in items if i.status == "hold")


def test_check_rows_expiry_and_actions(client, db, sample, fake, llm):
    _load(client, sample)
    _agent_finish(fake)
    _only(db, "amazon", min_fit=0)
    ps = [_posting("amazon", 1, text=sample["job_backend"]), _posting("amazon", 2, text=sample["job_backend"])]
    prep.run(db, llm, sources={"amazon": Stub("amazon", ps, fail_detail={"2"})}, today=TODAY,
             send_email=False)
    check = db.query(PrepItem).filter_by(external_id="2").one()
    assert check.status == "check" and check.fit is None

    r = client.get("/api/prep").json()
    amazon = next(c for c in r["companies"] if c["key"] == "amazon")
    row = next(i for i in amazon["items"] if i["external_id"] == "1")
    assert row["status"] == "new" and row["agent_run_id"]

    done = client.post(f"/api/prep/items/{row['id']}/applied").json()
    assert done["status"] == "applied"
    app = next(a for a in client.get("/api/applications").json() if a["id"] == done["application_id"])
    assert app["stage"] == "applied" and app["company"] == "Amazon"
    # It now uses an Amazon slot.
    amazon = next(c for c in client.get("/api/prep").json()["companies"] if c["key"] == "amazon")
    assert amazon["slots"]["sent"] == 1 and amazon["slots"]["open"] == 4

    assert client.post(f"/api/prep/items/{check.id}/skip").json()["status"] == "skipped"
    assert {i["external_id"] for i in client.get("/api/prep/history").json()} == {"1", "2"}

    # Rows posted more than 2 days ago expire on the next run.
    db.add(PrepItem(company="amazon", external_id="old", title="SDE", url="u", posted_on=TODAY - timedelta(days=3),
                    queued_on=TODAY - timedelta(days=3), status="new"))
    db.commit()
    rec = prep.run(db, llm, sources={"amazon": Stub("amazon", [])}, today=TODAY, send_email=False)
    assert rec.companies["amazon"]["expired"] == 1
    assert db.query(PrepItem).filter_by(external_id="old").one().status == "expired"


def test_low_fit_is_dropped_and_search_errors_are_reported(client, db, sample, fake, llm):
    _load(client, sample)
    _only(db, "apple", min_fit=101)

    class Broken(Stub):
        def list_postings(self, since):
            raise jf.FetchError("HTTP 403")

    rec = prep.run(db, llm, sources={"apple": Stub("apple", [_posting("apple", 1, text=sample["job_backend"])])},
                   today=TODAY, send_email=False)
    assert rec.companies["apple"]["dropped"] == {"fit under 101": 1}
    rec = prep.run(db, llm, sources={"apple": Broken("apple", [])}, today=TODAY, send_email=False)
    assert "403" in rec.companies["apple"]["error"]


def test_email_lists_rows_and_is_skipped_without_smtp(client, db, sample, fake, llm):
    _load(client, sample)
    _agent_finish(fake)
    _only(db, "microsoft", min_fit=0)
    rec = prep.run(db, llm, sources={"microsoft": Stub("microsoft", [_posting("microsoft", 7, text=sample["job_backend"])])},
                   today=TODAY, send_email=True)
    assert rec.email.startswith("skipped")
    subject, text, html = prep_email.build(db, rec)
    assert subject == "Daily FAANG prep: 1 role to review"
    assert "https://microsoft.example/jobs/7" in text and "Nothing has been submitted" in html


def test_run_endpoint_needs_token_when_set(client, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "API_TOKEN", "t" * 30)
    assert client.post("/api/prep/run").status_code == 401


# ---- source parsing ------------------------------------------------------------

def _fetcher(routes):
    def handler(req):
        for key, resp in routes.items():
            if key in str(req.url):
                return resp(req) if callable(resp) else resp
        return httpx.Response(404)
    return jf.Fetcher(transport=httpx.MockTransport(handler), check_ips=False)


def test_amazon_parses_search_json():
    data = {"hits": 2, "jobs": [
        {"id_icims": "111", "title": "Software Development Engineer II", "posted_date": "December 14, 2026",
         "job_path": "/en/jobs/111/sde-ii", "normalized_location": "Seattle, Washington, USA", "country_code": "USA",
         "basic_qualifications": "- 3+ years of software development experience", "description": "Build services."},
        {"id_icims": "222", "title": "SDE", "posted_date": "December 1, 2026", "job_path": "/en/jobs/222/x",
         "country_code": "USA"}]}
    s = src.Amazon(_fetcher({"search.json": httpx.Response(200, json=data)}), pause=0)
    ps = s.list_postings(TODAY - timedelta(days=1))
    assert [p.external_id for p in ps] == ["111"]
    assert ps[0].url == "https://www.amazon.jobs/en/jobs/111/sde-ii" and ps[0].us
    assert filters.years_required(ps[0].required) == 3


def test_microsoft_parses_search_and_details():
    ts = 1797300000  # 2026-12-14 UTC
    search = {"data": {"positions": [{"id": 555, "displayJobId": "200001", "name": "Software Engineer II",
                                      "locations": ["Redmond, Washington, United States"], "postedTs": ts}]}}
    detail = {"data": {"jobDescription": "<p>Software Engineering IC3</p><p>Required Qualifications:</p>"
                                         "<ul><li>Bachelor's and 2+ years</li></ul><p>Preferred Qualifications</p>"}}
    def api(resp):
        def handler(req):  # like the real API: 429 without the session cookie from the search page
            return resp if "sess=1" in req.headers.get("cookie", "") else httpx.Response(429, text="Please try again later")
        return handler
    s = src.Microsoft(_fetcher({"pcsx/search": api(httpx.Response(200, json=search)),
                                "position_details": api(httpx.Response(200, json=detail)),
                                "/careers?": httpx.Response(200, text="<html></html>", headers={"set-cookie": "sess=1; Path=/"})}),
                      pause=0)
    ps = s.list_postings(date(2026, 12, 13))
    assert len(ps) == 1 and ps[0].url.endswith("/careers/job/555")
    p = s.detail(ps[0])
    assert p.meta["level"] == "IC3" and filters.years_required(p.required) == 2


def test_meta_reads_sitemap_and_jsonld():
    sitemap = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               '<url><loc>https://www.metacareers.com/profile/job_details/123/</loc><lastmod>2026-12-14T19:35:09-08:00</lastmod></url></urlset>')
    ld = {"@type": "JobPosting", "title": "Software Engineer, Backend", "datePosted": "2026-12-13",
          "description": "Build things", "qualifications": ["4+ years of experience"],
          "jobLocation": [{"address": {"addressLocality": "Menlo Park", "addressRegion": "CA", "addressCountry": "US"}}]}
    page = f'<html><script type="application/ld+json">{json.dumps(ld)}</script></html>'
    s = src.Meta(_fetcher({"sitemap.xml": httpx.Response(200, text=sitemap),
                           "/job_details/123": httpx.Response(200, text=page)}), pause=0)
    ps = s.list_postings(TODAY)
    assert ps[0].external_id == "123" and ps[0].posted_on is None  # lastmod is the sitemap build time
    p = s.detail(ps[0])
    assert p.title == "Software Engineer, Backend" and p.us and p.locations == ["Menlo Park, CA"]
    assert filters.years_required(p.required) == 4


def test_apple_search_sends_format_and_reads_level():
    seen = {}
    rows = {"res": {"searchResults": [
        {"id": "200700596-0836", "positionId": "200700596", "postingTitle": "Software Engineer, Accessibility",
         "transformedPostingTitle": "software-engineer-accessibility", "postDateInGMT": "2026-12-14T03:29:52.136Z",
         "locations": [{"name": "Cupertino", "countryName": "United States of America"}], "jobSummary": "Build."}],
        "totalRecords": 1}}

    def search(req):
        body = json.loads(req.content)
        seen["body"] = body
        # the real API answers 200 with no results when "format" is missing
        return httpx.Response(200, json=rows if "format" in body and body["page"] == 1 else {"res": {"searchResults": []}})
    detail = {"res": {"minimumQualifications": "Bachelor's\n3+ years of relevant work experience",
                      "lowJobTitle": "Software Engineering Systems ICT2", "highJobTitle": "Software Engineering Systems ICT3",
                      "jobSummary": "Build.", "description": "More."}}
    s = src.Apple(_fetcher({"CSRFToken": httpx.Response(200, headers={"x-apple-csrf-token": "tok"}),
                            "api/v1/search": search, "jobDetails/200700596": httpx.Response(200, json=detail)}), pause=0)
    ps = s.list_postings(TODAY - timedelta(days=1))
    assert [p.external_id for p in ps] == ["200700596"] and seen["body"]["format"]
    p = s.detail(ps[0])
    assert p.meta["level"] == "ICT3" and filters.years_required(p.required) == 3


def test_first_meta_run_records_a_baseline_then_reads_new_ids(client, db, sample, fake, llm):
    _load(client, sample)
    _agent_finish(fake)
    _only(db, "meta", min_fit=0)
    old = [_posting("meta", i, text=sample["job_backend"]) for i in range(1, 4)]
    rec = prep.run(db, llm, sources={"meta": Stub("meta", old)}, today=TODAY, send_email=False)
    assert rec.companies["meta"]["baseline"] == 3 and rec.companies["meta"]["new"] == 0
    rec = prep.run(db, llm, sources={"meta": Stub("meta", old + [_posting("meta", 9, text=sample["job_backend"])])},
                   today=TODAY, send_email=False)
    assert rec.companies["meta"]["new"] == 1


def test_fit_counts_listed_languages_as_one_and_empty_skill_lists_as_no_gaps():
    from app.models import Job, Resume
    from app.services import triage
    r = Resume(name="backend", skills=["Java", "Python", "PostgreSQL"], years_experience=6)
    alts = triage.fit_for(Job(must_have=["C#", "C++", "Java"], nice_to_have=[], min_years=3), r)
    assert alts.score == 100 and alts.gaps == []
    generic = triage.fit_for(Job(must_have=[], nice_to_have=[], min_years=3), r)
    assert 75 <= generic.score < 100
    missing = triage.fit_for(Job(must_have=["Java", "Kafka", "Redis", "React"], nice_to_have=[], min_years=3), r)
    assert missing.score < 75 and missing.gaps == ["Kafka", "React", "Redis"]

def test_approve_claim_and_report_for_the_apply_bot(client, db, sample, fake, llm):
    _load(client, sample)
    _agent_finish(fake)
    _only(db, "meta", min_fit=0, app_limit=1)
    db.add(PrepSeen(company="meta", external_id="old"))
    db.commit()
    ps = [_posting("meta", i, text=sample["job_backend"]) for i in (1, 2)]
    prep.run(db, llm, sources={"meta": Stub("meta", ps)}, today=TODAY, send_email=False)
    rows = {i.external_id: i for i in db.query(PrepItem)}
    new = next(i for i in rows.values() if i.status == "new")
    hold = next(i for i in rows.values() if i.status == "hold")

    # The stubbed agent never tailors, so give each row a tailored resume the way the review page would.
    from app.models import Generation, Resume
    res = db.query(Resume).first()
    for it in (new, hold):
        db.add(Generation(job_id=it.job_id, resume_id=res.id, kind="bullets", output={"bullets": []}, warnings=[]))
    db.commit()

    r = client.post(f"/api/prep/items/{new.id}/approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    # Meta's single slot is now taken by the approval.
    r = client.post(f"/api/prep/items/{hold.id}/approve")
    assert r.status_code == 409 and "slots" in r.json()["detail"]

    assert client.get("/api/prep").json()["bot"]["online"] is False
    batch = client.post("/api/prep/apply-queue/claim?host=mac").json()
    assert [b["id"] for b in batch] == [new.id] and batch[0]["resume_pdf"].startswith("/api/generations/")
    assert batch[0]["pause_before_submit"] is True  # the default: the bot leaves Submit to you
    bot = client.get("/api/prep").json()["bot"]
    assert bot["online"] is True and bot["host"] == "mac"
    assert client.post("/api/prep/apply-queue/claim").json() == []  # claimed rows aren't handed out twice

    r = client.post(f"/api/prep/items/{new.id}/report", json={"outcome": "needs_you", "note": "CAPTCHA"})
    assert r.json()["status"] == "needs_you" and r.json()["apply_note"] == "CAPTCHA"
    assert client.post(f"/api/prep/items/{new.id}/approve").json()["status"] == "approved"
    assert client.patch("/api/prep/companies/meta", json={"bot_pause": False}).json()["bot_pause"] is False
    assert client.post("/api/prep/apply-queue/claim").json()[0]["pause_before_submit"] is False
    done = client.post(f"/api/prep/items/{new.id}/report", json={"outcome": "applied", "note": "ok"}).json()
    assert done["status"] == "applied"
    app = next(a for a in client.get("/api/applications").json() if a["id"] == done["application_id"])
    assert app["stage"] == "applied"
    meta = next(c for c in client.get("/api/prep").json()["companies"] if c["key"] == "meta")
    assert meta["slots"] == {"sent": 1, "limit": 1, "window_days": 90, "open": 0}


def test_title_needs_a_software_signal_and_old_rows_are_cleared(client, db):
    for t in ("Color Engineer", "Manufacturing Quality Engineer (MQE) - Thermal", "Wireless Systems Engineer"):
        assert filters.title_reason(_posting("apple", 1, t)) is not None, t
    for t in ("Software Dev Engineer II - AMZ10563916", "SDE II, FinX", "Site Reliability Engineer II",
              "Software Engineer, Product", "Backend Engineer"):
        assert filters.title_reason(_posting("x", 1, t)) is None, t
    prep.ensure_companies(db)
    db.add(PrepItem(company="apple", external_id="c1", title="Color Engineer", url="u", posted_on=TODAY,
                    queued_on=TODAY, status="new"))
    db.add(PrepItem(company="apple", external_id="s1", title="Software Engineer", url="u", posted_on=TODAY,
                    queued_on=TODAY, status="new"))
    db.commit()
    prep.expire(db, TODAY)
    assert {i.external_id: i.status for i in db.query(PrepItem)} == {"c1": "skipped", "s1": "new"}


def test_clearance_check_does_not_match_military_in_eeo_text():
    eeo = "regardless of age, ancestry, citizenship, color, family or medical care leave, military and veteran status"
    assert filters.detail_reason(_posting("microsoft", 1, text=eeo), 4) is None
    assert filters.detail_reason(_posting("microsoft", 1, text="This role is subject to ITAR."), 4) == "requires itar"
