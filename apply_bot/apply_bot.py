"""Apply bot: submits the roles you approved on the Daily prep page, in a browser on your Mac.

    python apply_bot.py login            # once: sign in to each careers site in the bot's browser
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

    def claim(self) -> list[dict]:
        r = self.c.post("/api/prep/apply-queue/claim")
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


def apply_one(ctx, item: dict, resume: Path, profile: dict, pause_before_submit: bool) -> tuple[str, str]:
    """Returns (outcome, note): applied | needs_you | failed."""
    page = ctx.new_page()
    page.goto(item["url"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    log: list[str] = []
    uploaded = False
    for _ in range(MAX_STEPS):
        if len(ctx.pages) > 0 and ctx.pages[-1] is not page and ctx.pages[-1].url not in ("about:blank", ""):
            page = ctx.pages[-1]  # the Apply button opened a new tab
            page.wait_for_load_state("domcontentloaded")
        if filler.done(page):
            return "applied", "Submitted by the apply bot. " + "; ".join(log[-3:])
        why = filler.blocker(page)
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
        submit = filler.find_button(page, filler.SUBMIT)
        if submit is not None:
            if pause_before_submit:
                return "needs_you", "Filled and ready. Check the form in the bot's window and click Submit yourself."
            submit.click()
            page.wait_for_timeout(4000)
            if filler.done(page):
                return "applied", "Submitted by the apply bot."
            log.append("clicked submit")
            continue
        nxt = filler.find_button(page, filler.NEXT) or filler.find_button(page, filler.START)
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


def cmd_run(args) -> None:
    from playwright.sync_api import sync_playwright

    url, token = os.environ.get("APP_URL", ""), os.environ.get("API_TOKEN", "")
    if not url:
        sys.exit("Set APP_URL (and API_TOKEN) in the environment or in apply_bot/.env")
    profile_path = Path(os.environ.get("PROFILE", HERE / "profile.json"))
    if not profile_path.exists():
        sys.exit(f"Copy profile.example.json to {profile_path} and fill it in first")
    app = App(url, token)
    with sync_playwright() as p:
        ctx = None
        while True:
            profile = json.loads(profile_path.read_text())  # re-read: answers added between runs count
            items = app.claim()
            if items:
                ctx = ctx or browser(p)
                for it in items:
                    print(f"→ {it['company_name']}: {it['title']} ({it['url']})")
                    try:
                        dest = RESUME_DIR / str(it["id"])
                        dest.mkdir(parents=True, exist_ok=True)
                        resume = app.pdf(it["resume_pdf"], dest)
                        outcome, note = apply_one(ctx, it, resume, profile, args.pause_before_submit)
                    except Exception as e:  # report and move on to the next role
                        outcome, note = "failed", f"{type(e).__name__}: {e}"[:500]
                    print(f"  {outcome}: {note}")
                    app.report(it["id"], outcome, note)
            elif not args.watch:
                print("Nothing approved right now.")
            if not args.watch:
                break
            time.sleep(args.watch * 60)
        if ctx and not args.keep_open:
            input("Done. Press Enter to close the bot's browser (roles that need you stay listed on the page)... ")
            ctx.close()


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="sign in to the careers sites in the bot's browser").set_defaults(fn=cmd_login)
    r = sub.add_parser("run", help="apply to the roles approved on the Daily prep page")
    r.add_argument("--watch", type=int, default=0, metavar="MIN", help="keep checking every MIN minutes")
    r.add_argument("--pause-before-submit", action="store_true", help="fill forms but leave Submit to you")
    r.add_argument("--keep-open", action="store_true", help="don't ask before closing the browser")
    r.set_defaults(fn=cmd_run)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
