"""Apply bot: submits the roles you approved on the Daily prep page, in a browser on your Mac.

    python apply_bot.py login            # once: sign in to each careers site in the bot's browser
    python apply_bot.py install          # run in the background; clicking Approve on the site is all it takes
    python apply_bot.py run              # apply to everything approved now
    python apply_bot.py run --watch 15   # keep checking every 15 minutes
    python apply_bot.py run --pause-before-submit   # fill everything, but let you click Submit

It only applies to roles you clicked Approve on. It uses its own Chrome profile (kept in
~/.job-apply-bot), so your sign-ins stay on your Mac and no password is stored anywhere.
When a site shows a CAPTCHA, a sign-in page or a question your profile can't answer, the bot
stops on that role, leaves the window open for you, and the page shows what it needs.

Settings (environment or a .env file next to this script):
    APP_URL     https://your-app.run.app
    API_TOKEN   the app's API token
    PROFILE     path to your profile.json (default: profile.json next to this script)
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

import filler

HERE = Path(__file__).resolve().parent
BROWSER_DIR = Path.home() / ".job-apply-bot" / "chrome"
# Kept after a run: a paused form (or a site that uploads on Submit) still needs the file.
RESUME_DIR = Path.home() / ".job-apply-bot" / "resumes"
MAX_STEPS = 15
VERSION = "2026.12.17"

LOGIN_PAGES = {
    "Amazon": "https://account.amazon.jobs/en-US/login",
    "Microsoft": "https://apply.careers.microsoft.com/careers/dashboard",
    "Apple": "https://jobs.apple.com/en-us/profile/info",
    "Meta": "https://www.metacareers.com/login",
}


def load_env() -> None:
    f = HERE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


class App:
    def __init__(self, url: str, token: str):
        self.c = httpx.Client(base_url=url.rstrip("/"), timeout=120,
                              headers={"Authorization": f"Bearer {token}"} if token else {})

    host = ""

    def claim(self) -> list[dict]:
        r = self.c.post("/api/prep/apply-queue/claim", params={"host": self.host, "version": VERSION})
        r.raise_for_status()
        return r.json()

    def pdf(self, path: str, dest: Path) -> Path:
        r = self.c.get(path)
        r.raise_for_status()
        name = "resume.pdf"
        cd = r.headers.get("content-disposition", "")
        if 'filename="' in cd:
            name = cd.split('filename="', 1)[1].split('"', 1)[0]
        out = dest / name
        out.write_bytes(r.content)
        return out

    def report(self, item_id: int, outcome: str, note: str) -> None:
        self.c.post(f"/api/prep/items/{item_id}/report", json={"outcome": outcome, "note": note[:2000]}).raise_for_status()


def browser(p):
    BROWSER_DIR.mkdir(parents=True, exist_ok=True)
    # Playwright starts Chrome with a throwaway keychain key on macOS, so sign-in cookies saved by the bot and by
    # a normal Chrome window (used for Google sign-in) can't read each other and get dropped. Use the real one.
    kw = dict(user_data_dir=str(BROWSER_DIR), headless=False, viewport=None, accept_downloads=False,
              ignore_default_args=["--use-mock-keychain", "--password-store=basic"])
    try:
        return p.chromium.launch_persistent_context(channel="chrome", **kw)  # your installed Chrome
    except Exception:
        return p.chromium.launch_persistent_context(**kw)


AMAZON_JOB = re.compile(r"amazon\.jobs/(?:[a-z]{2}(?:-[a-z]{2})?/)?jobs/(\d+)", re.I)


def start_url(url: str) -> str:
    """Where the bot opens a role. Amazon now sends amazon.jobs job links through an employee login in a fresh
    browser; the same job on atoz.amazon has an Apply button for candidates."""
    m = AMAZON_JOB.search(url)
    return f"https://atoz.amazon/en-us/jobs/job/{m.group(1)}" if m else url


def current(ctx, page):
    """The tab the site is on now: the Apply button or a sign-in can open a new one."""
    if len(ctx.pages) > 0 and ctx.pages[-1] is not page and ctx.pages[-1].url not in ("about:blank", ""):
        page = ctx.pages[-1]
        page.wait_for_load_state("domcontentloaded")
    return page


def wait_for_signin(ctx, page, minutes: float):
    """Let the person sign in in the bot's own window, then carry on there. Returns the page, or None on timeout.

    Amazon's login lasts only as long as the browser is open, so signing in ahead of time doesn't stick."""
    if minutes <= 0:
        return None
    print(f"  Sign in in the bot's browser window (I'll wait up to {minutes:g} min). Don't close the window.")
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        page.wait_for_timeout(3000)
        try:
            page = current(ctx, page)
            if not filler.signin_page(page):
                page.wait_for_timeout(3000)  # let the site redirect back to the job
                page = current(ctx, page)
                if not filler.signin_page(page):
                    return page
        except Exception:
            continue
    return None


def apply_one(ctx, item: dict, resume: Path, profile: dict, pause_before_submit: bool,
              signin_wait: float = 0) -> tuple[str, str]:
    """Returns (outcome, note): applied | needs_you | failed."""
    page = ctx.new_page()
    resp = page.goto(start_url(item["url"]), wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    if filler.job_gone(page, resp.status if resp else None):
        return "failed", "This job is no longer posted (the page is gone). Click Skip."
    log: list[str] = []
    uploaded = False
    signed_in = False
    for _ in range(MAX_STEPS):
        page = current(ctx, page)
        if filler.done(page):
            return "applied", "Submitted by the apply bot. " + "; ".join(log[-3:])
        why = filler.blocker(page)
        if why == filler.SIGNIN and not signed_in:
            signed_in = True  # wait once per role; a second sign-in page means something else is wrong
            back = wait_for_signin(ctx, page, signin_wait)
            if back is not None:
                page = back
                log.append("you signed in")
                continue
        if why:
            return "needs_you", f"Paused: {why}. Finish it in the apply bot's browser window, then click I applied."
        step = filler.fill_page(page, profile, None if uploaded else str(resume))
        uploaded = uploaded or step.uploaded
        if step.filled:
            log.append(f"filled {len(step.filled)} fields")
        if step.missing:
            qs = "; ".join(dict.fromkeys(m.split("\n")[0][:120] for m in step.missing))
            return "needs_you", (f"Paused on questions the profile doesn't answer: {qs}. Add answers to profile.json "
                                 "(under \"answers\") and click Approve again, or finish it in the bot's window.")
        submit = filler.find_submit(page)
        if submit is not None:
            if pause_before_submit:
                return "needs_you", "Filled and ready. Check the form in the bot's window and click Submit yourself."
            submit.click()
            page.wait_for_timeout(4000)
            if filler.done(page):
                return "applied", "Submitted by the apply bot."
            log.append("clicked submit")
            continue
        nxt = (filler.find_button(page, filler.NEXT) or filler.find_button(page, filler.START)
               or filler.find_start_link(page))
        if nxt is None:
            return "needs_you", "Paused: couldn't find the next button on this page. Finish it in the bot's window."
        nxt.click()
        page.wait_for_timeout(3000)
    return "needs_you", f"Paused after {MAX_STEPS} steps without a confirmation page. Check the bot's window."


def cmd_login(_args) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = browser(p)
        for name, url in LOGIN_PAGES.items():
            ctx.new_page().goto(url)
        print("Sign in to each careers site in the tabs that opened (and fill in the site's profile if it asks).")
        input("Press Enter here when you're done... ")
        ctx.close()


def settings() -> tuple["App", Path]:
    url, token = os.environ.get("APP_URL", ""), os.environ.get("API_TOKEN", "")
    if not url:
        sys.exit("Set APP_URL (and API_TOKEN) in the environment or in apply_bot/.env")
    profile_path = Path(os.environ.get("PROFILE", HERE / "profile.json"))
    if not profile_path.exists():
        sys.exit(f"Copy profile.example.json to {profile_path} and fill it in first")
    return App(url, token), profile_path


class Browser:
    """The bot's Chrome, opened when there's work and reopened if you close its window."""

    def __init__(self, p):
        self.p, self.ctx = p, None

    def get(self):
        if self.ctx is None:
            self.ctx = browser(self.p)
            self.ctx.on("close", lambda _c: setattr(self, "ctx", None))
        return self.ctx

    def close(self):
        if self.ctx is not None:
            try:
                self.ctx.close()
            except Exception:
                pass
            self.ctx = None


def work(app: "App", profile_path: Path, br: Browser, force_pause: bool, signin_wait: float) -> int:
    """Apply to everything approved now. Returns how many roles it took."""
    items = app.claim()
    for it in items:
        profile = json.loads(profile_path.read_text())  # re-read: answers added since the last role count
        pause = force_pause or bool(it.get("pause_before_submit", True))  # unknown: leave Submit to you
        print(f"→ {it['company_name']}: {it['title']} ({it['url']})" + (" [you click Submit]" if pause else ""),
              flush=True)
        try:
            dest = RESUME_DIR / str(it["id"])
            dest.mkdir(parents=True, exist_ok=True)
            resume = app.pdf(it["resume_pdf"], dest)
            outcome, note = apply_one(br.get(), it, resume, profile, pause, signin_wait)
        except Exception as e:  # report and move on to the next role
            outcome, note = "failed", f"{type(e).__name__}: {e}"[:500]
        print(f"  {outcome}: {note}", flush=True)
        app.report(it["id"], outcome, note)
    return len(items)


def cmd_run(args) -> None:
    from playwright.sync_api import sync_playwright

    app, profile_path = settings()
    wait = args.signin_wait if sys.stdin.isatty() else 0
    with sync_playwright() as p:
        br = Browser(p)
        while True:
            if not work(app, profile_path, br, args.pause_before_submit, wait) and not args.watch:
                print("Nothing approved right now.")
            if not args.watch:
                break
            time.sleep(args.watch * 60)
        if br.ctx and not args.keep_open:
            input("Done. Press Enter to close the bot's browser (roles that need you stay listed on the page)... ")
            br.close()


def cmd_service(args) -> None:
    """Runs in the background (see `install`): asks the app for approved roles every POLL seconds, so clicking
    Approve on the Daily prep page is all it takes. Whether it leaves Submit to you is set per company there."""
    from playwright.sync_api import sync_playwright

    app, profile_path = settings()
    app.host = socket.gethostname()[:128]
    print(f"Apply bot service started; checking {os.environ.get('APP_URL')} every {args.poll}s.", flush=True)
    with sync_playwright() as p:
        br = Browser(p)
        while True:
            try:
                work(app, profile_path, br, False, args.signin_wait)
            except httpx.HTTPError as e:  # app asleep or offline: try again next time
                print(f"  couldn't reach the app: {e}", flush=True)
            except Exception as e:
                print(f"  {type(e).__name__}: {e}", flush=True)
            time.sleep(args.poll)


LABEL = "com.jobsearch.applybot"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / ".job-apply-bot" / "bot.log"


def cmd_install(_args) -> None:
    """Start the service now and at every login (macOS launchd)."""
    settings()  # fail early if .env or profile.json is missing
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("wb") as f:
        plistlib.dump({
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-u", str(HERE / "apply_bot.py"), "service"],
            "WorkingDirectory": str(HERE),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "StandardOutPath": str(LOG),
            "StandardErrorPath": str(LOG),
        }, f)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], check=True)
    print(f"Installed. The bot now runs in the background and starts at login. Log: {LOG}")


def cmd_uninstall(_args) -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("Stopped and removed the background service.")


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="sign in to the careers sites in the bot's browser").set_defaults(fn=cmd_login)
    r = sub.add_parser("run", help="apply to the roles approved on the Daily prep page")
    r.add_argument("--watch", type=int, default=0, metavar="MIN", help="keep checking every MIN minutes")
    r.add_argument("--pause-before-submit", action="store_true", help="fill forms but leave Submit to you")
    r.add_argument("--signin-wait", type=float, default=10, metavar="MIN",
                   help="minutes to wait for you to sign in in the bot's window (0: pause the role instead)")
    r.add_argument("--keep-open", action="store_true", help="don't ask before closing the browser")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("service", help="keep running and apply as soon as you click Approve (used by install)")
    s.add_argument("--poll", type=int, default=30, metavar="SEC", help="seconds between checks")
    s.add_argument("--signin-wait", type=float, default=10, metavar="MIN",
                   help="minutes to wait for you to sign in in the bot's window")
    s.set_defaults(fn=cmd_service)
    sub.add_parser("install", help="run the service in the background, now and at every login (macOS)"
                   ).set_defaults(fn=cmd_install)
    sub.add_parser("uninstall", help="stop and remove the background service").set_defaults(fn=cmd_uninstall)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
