"""Runs the bot against a small local multi-step application form. Needs Playwright with Chromium."""

import functools
import glob
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
pw = pytest.importorskip("playwright.sync_api")

import apply_bot  # noqa: E402


@pytest.fixture(scope="module")
def site():
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE / "site"))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def chrome():
    exe = (glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome") or [None])[0]
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def profile(tmp_path):
    prof = json.loads((HERE.parent / "profile.example.json").read_text())
    prof.update(first_name="Ann", last_name="Lee", email="ann@example.com", phone="5550100")
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    return prof, pdf


def test_pauses_on_unanswered_required_question(site, chrome, profile):
    prof, pdf = profile
    out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + "/job.html"}, pdf, prof, False)
    assert out == "needs_you" and "sponsorship" in note


def test_fills_every_step_and_submits(site, chrome, profile):
    prof, pdf = profile
    prof["needs_sponsorship"] = "No"
    out, _ = apply_bot.apply_one(chrome.new_context(), {"url": site + "/job.html"}, pdf, prof, False)
    assert out == "applied"


def test_pause_before_submit_leaves_submit_to_you(site, chrome, profile):
    prof, pdf = profile
    prof["needs_sponsorship"] = "No"
    out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + "/job.html"}, pdf, prof, True)
    assert out == "needs_you" and "Submit yourself" in note


def test_stops_on_sign_in_page(site, chrome, profile, tmp_path):
    prof, pdf = profile
    page = chrome.new_context()
    out, note = apply_bot.apply_one(page, {"url": site + "/login.html"}, pdf, prof, False)
    assert out == "needs_you" and "sign in" in note


def test_work_authorization_questions_follow_the_profile():
    import filler
    p = {"authorized_to_work_us": "Yes", "needs_sponsorship": "Yes"}
    assert filler.answer_for("Are you legally authorized to work in the United States?", p) == "Yes"
    assert filler.answer_for("Will you now or in the future require visa sponsorship?", p) == "Yes"
    for q in ("Are you authorized to work in the US without sponsorship?",
              "Can you work in the U.S. without the need for visa sponsorship?",
              "Are you eligible to work without requiring employer sponsorship now or in the future?",
              "Are you legally authorized to work in the US and do not require sponsorship?",
              "I am eligible to work in the US with no need for visa sponsorship"):
        assert filler.answer_for(q, p) == "No", q
    assert filler.answer_for("Authorized to work without sponsorship?", {"authorized_to_work_us": "Yes", "needs_sponsorship": "No"}) == "Yes"
    assert filler.answer_for("Authorized to work without sponsorship?", {"authorized_to_work_us": "Yes"}) is None
    # A sponsorship question it can't read clearly is left for the person.
    assert filler.answer_for("Sponsorship status", p) is None
    assert filler.answer_for("What type of visa do you hold?", p) is None


def test_background_recaptcha_is_ignored_but_a_challenge_stops(site, chrome):
    import filler
    page = chrome.new_context().new_page()
    page.goto(site + "/badge.html")
    assert filler.blocker(page) is None
    page.goto(site + "/challenge.html")
    assert filler.blocker(page) == "a CAPTCHA appeared"
    page.goto(site + "/turnstile.html")  # 65px checkbox inside a nested frame
    assert filler.blocker(page) == "a CAPTCHA appeared"


def test_waits_for_you_to_sign_in_then_carries_on(site, chrome, profile):
    prof, pdf = profile
    prof["needs_sponsorship"] = "No"
    out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + "/signin_then_job.html"}, pdf, prof, False,
                                    signin_wait=1)
    assert out == "applied", note


def test_amazon_links_open_on_atoz_and_its_logins_count_as_sign_in():
    import filler
    assert apply_bot.start_url("https://www.amazon.jobs/en/jobs/3012345/software-dev-engineer") == \
        "https://atoz.amazon/en-us/jobs/job/3012345"
    assert apply_bot.start_url("https://amazon.jobs/jobs/3012345") == "https://atoz.amazon/en-us/jobs/job/3012345"
    assert apply_bot.start_url("https://jobs.apple.com/en-us/details/200") == "https://jobs.apple.com/en-us/details/200"
    for u in ("https://atoz-login.amazon.work/?x=1", "https://passport.amazon.jobs/start",
              "https://account.amazon.jobs/en-US/login", "https://login.microsoftonline.com/common/oauth2",
              "https://idmsa.apple.com/appleauth/auth/signin", "https://www.metacareers.com/login/"):
        assert filler.SIGNIN_URL.search(u), u
    for u in ("https://atoz.amazon/en-us/jobs/job/3012345", "https://apply.careers.microsoft.com/careers/job/1",
              "https://jobs.apple.com/en-us/details/200", "https://www.metacareers.com/jobs/1/"):
        assert not filler.SIGNIN_URL.search(u), u


def test_service_work_follows_the_site_pause_setting(site, chrome, profile, tmp_path, monkeypatch):
    prof, pdf = profile
    prof["needs_sponsorship"] = "No"
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(prof))
    monkeypatch.setattr(apply_bot, "RESUME_DIR", tmp_path / "resumes")
    reports = []

    class FakeApp:
        def __init__(self, pause):
            self.items = [{"id": 1, "company_name": "Acme", "title": "SWE", "url": site + "/job.html",
                           "resume_pdf": "/x", "pause_before_submit": pause}]

        def claim(self):
            items, self.items = self.items, []
            return items

        def pdf(self, _path, _dest):
            return pdf

        def report(self, item_id, outcome, note):
            reports.append(outcome)

    br = apply_bot.Browser(None)
    br.ctx = chrome.new_context()
    assert apply_bot.work(FakeApp(True), path, br, False, 0) == 1
    assert apply_bot.work(FakeApp(False), path, br, False, 0) == 1
    assert reports == ["needs_you", "applied"]


def test_apple_submit_resume_link_opens_the_form_and_its_submit_button_honours_the_pause(site, chrome, profile):
    prof, pdf = profile
    out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + "/apple_job.html"}, pdf, prof, True)
    assert out == "needs_you" and "Submit yourself" in note, note
    out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + "/apple_job.html"}, pdf, prof, False)
    assert out == "applied", note


def test_a_job_that_was_taken_down_says_so(site, chrome, profile):
    prof, pdf = profile
    for url in ("/gone.html", "/missing-page.html"):  # says it's gone; real 404
        out, note = apply_bot.apply_one(chrome.new_context(), {"url": site + url}, pdf, prof, True)
        assert out == "failed" and "no longer posted" in note, note
