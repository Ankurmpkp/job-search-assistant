# Apply bot

Applies to the roles you **Approve** on the Daily prep page, using a browser on your Mac.
Nothing is applied to unless you clicked Approve on that role.

## Set up (once)

```bash
cd apply_bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp profile.example.json profile.json        # fill in your details and standard answers
printf 'APP_URL=https://<your-app>.run.app\nAPI_TOKEN=<your API token>\n' > .env
python apply_bot.py login                   # sign in to each careers site in the window that opens
```

If a site's sign-in refuses the bot's window (Google sign-in does: "This browser or app may not be secure"),
sign in once in a normal Chrome window that uses the bot's profile, then quit it:

```bash
open -na "Google Chrome" --args --user-data-dir="$HOME/.job-apply-bot/chrome" https://apply.careers.microsoft.com/careers/dashboard
```

The first time, macOS may ask to let Chrome use "Chrome Safe Storage" in your keychain: allow it, so the bot and
normal Chrome can share the sign-ins.

Amazon logs you out when the browser closes, so signing in ahead of time doesn't stick. During `run`, when a
site shows a sign-in page the bot waits (10 minutes by default, `--signin-wait MIN`, 0 to pause instead) for
you to sign in in its own window, then carries on there. Use Amazon's email option, not Google. Amazon roles
open on `atoz.amazon`, because `amazon.jobs` job links go through an employee login in a fresh browser.

`profile.json` and `.env` stay on your Mac (they are git-ignored). Sign-ins live in the bot's own
Chrome profile under `~/.job-apply-bot/`, so no password is saved by the bot or the app.

## Use

Run it from the website: install the bot as a background service once, then just click **Approve** on the
Daily prep page.

```bash
.venv/bin/python apply_bot.py install     # runs now and at every login; log in ~/.job-apply-bot/bot.log
.venv/bin/python apply_bot.py uninstall   # stop it
```

The service checks the app every 30 seconds. The page shows whether the bot is running, and each role moves
from APPROVED to APPLYING to APPLIED or NEEDS YOU. Tick **I click Submit** on a company to have the bot fill
the form and leave Submit to you in its window (on by default). The bot keeps its Chrome window open between
roles; while it's open, `login` and a normal Chrome window on the bot profile can't start, so run `uninstall`
first if you need those, then `install` again.

You can still run it by hand instead of the service:

```bash
.venv/bin/python apply_bot.py run --pause-before-submit   # fills everything, you click Submit
.venv/bin/python apply_bot.py run --watch 15              # keeps checking every 15 minutes
```

For each approved role it opens the posting, clicks Apply, fills each step from `profile.json`,
uploads the tailored resume, submits, waits for the confirmation page, and marks the role applied
(which moves it in the tracker and uses one of that company's slots).

## When it stops

The role shows **NEEDS YOU** on the page with the reason, and the window stays open:

- **A question your profile doesn't answer**: add it under `"answers"` in `profile.json`
  (a few words of the question → your answer), then click **Retry**. It's reused for every later application.
- **A CAPTCHA, a "verify you're human" check, or a sign-in page**: finish it in the bot's window,
  then click **I applied** (or **Retry**). The bot never tries to get past these.
- **Agreements and certifications** ("I certify…", terms, consent boxes) are always left for you.

Careers sites change their forms; if a site keeps stopping in the same place, send the reason shown on
the page and the handler can be adjusted.
