"""Fill a job application form from a profile, one page at a time, and say what is left.

Works on any careers site: it reads each field's label, matches it to a profile answer,
fills it, uploads the resume, and moves through the steps (Apply, Next, Review, Submit).
It never guesses: a required field it has no answer for stops the run with that question,
so the answer can be added to profile.json once and reused.

It also stops on sign-in pages, CAPTCHAs and "verify you are human" checks. It does not try
to get past them; the person handles those in the bot's browser window.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Profile key -> label patterns. Order matters: first match wins, so specific before general.
RULES: list[tuple[str, str]] = [
    ("first_name", r"first name|given name|legal first"),
    ("last_name", r"last name|family name|surname|legal last"),
    ("full_name", r"^(full |legal )?name\b|your name"),
    ("email", r"e-?mail"),
    ("phone", r"phone|mobile|cell"),
    ("linkedin", r"linkedin"),
    ("github", r"github"),
    ("website", r"website|portfolio|personal (site|url)"),
    ("zip", r"zip|postal"),
    ("city", r"\bcity\b|town"),
    ("state", r"\bstate\b|province|region"),
    ("country", r"\bcountry\b"),
    ("current_company", r"current (company|employer)|most recent (company|employer)"),
    ("current_title", r"current (job )?title|most recent title"),
    ("years_experience", r"years of (professional |relevant )?experience"),
    ("school", r"school|university|college|institution"),
    ("degree", r"\bdegree\b"),
    ("needs_sponsorship", r"sponsor|visa|h-?1b"),
    ("authorized_to_work_us", r"authori[sz]ed to work|legally (eligible|authorized)|eligible to work|work authori[sz]ation"),
    ("willing_to_relocate", r"relocat"),
    ("earliest_start", r"start date|earliest.*start|when can you start|notice period"),
    ("gender", r"gender|\bsex\b"),
    ("race", r"race|ethnicity|hispanic"),
    ("veteran", r"veteran"),
    ("disability", r"disabilit"),
]

RESUME_LABEL = re.compile(r"resume|résumé|\bcv\b|curriculum", re.I)
LETTER_LABEL = re.compile(r"cover letter", re.I)

# Sites add the job title to a button's accessible name ("Submit Resume: Software Engineer 200699081"), so a colon and
# anything after it is allowed.
START = re.compile(r"^(apply( now| for this job| to job)?|start (your )?application|i'?m interested)(:.*)?$", re.I)
# Apple's job page opens the form with a "Submit Resume" link to /apply/. Only a link to an apply page counts as a start
# button; a "Submit Resume" button inside a form is the final submit (SUBMIT), which the pause setting covers.
START_LINK = re.compile(r"^submit (resume|application)(:.*)?$", re.I)
NEXT = re.compile(r"^(next|continue|save (and|&) continue|review( application)?|proceed|next step)$", re.I)
SUBMIT = re.compile(r"^(submit( (my )?(application|resume))?|send application|finish|complete application)(:.*)?$", re.I)
DONE = re.compile(r"(thank you for (applying|your application|your interest)|application (has been |was )?(submitted|received)|"
                  r"we('ve| have) received your application|successfully (submitted|applied))", re.I)
GONE = re.compile(r"(no job details found|job (is )?no longer (available|posted|open|accepting)|"
                  r"(this|the) (job|position|role|posting) (has been|was|is) (closed|removed|filled|expired|no longer)|"
                  r"no longer accepting applications|page (you('re| are) looking for )?(was )?not found)", re.I)
CAPTCHA = re.compile(r"(recaptcha|hcaptcha|arkoselabs|funcaptcha|challenges\.cloudflare|captcha)", re.I)
# Hosts whose pages are sign-in steps even without a password box (Amazon's first step only asks for an email or
# alias and has a "Continue" button the bot would otherwise take for Next).
SIGNIN_URL = re.compile(r"^https?://([^/]*\.)?(atoz-login\.amazon\.work|passport\.amazon\.jobs|idp\.amazon\.work|"
                        r"login\.microsoftonline\.com|login\.live\.com|accounts\.google\.com|idmsa\.apple\.com|"
                        r"appleid\.apple\.com)(/|$)|^https?://account\.amazon\.jobs/[^?#]*login|"
                        r"^https?://(www\.)?(facebook|metacareers)\.com/login", re.I)
HUMAN = re.compile(r"(verify (that )?you('re| are) (a )?human|are you a robot|unusual traffic|press (and|&) hold)", re.I)


@dataclass
class Field:
    kind: str  # text | textarea | select | radio | checkbox | file
    label: str
    required: bool
    handle: object  # locator (or list of radio locators)
    options: list[str] = field(default_factory=list)
    filled: bool = False


SPONSOR = re.compile(r"sponsor|\bvisa\b|h-?1b")
NEGATED = re.compile(r"without|no need|not (need|require)|do not|don'?t|never|free of")
NEEDS = re.compile(r"(will|would|do|does|now or in the future).{0,60}(require|need)|require.{0,30}sponsor|need.{0,30}sponsor")


def sponsorship_answer(text: str, profile: dict) -> str | None:
    """Questions about sponsorship are answered from both work answers, or not at all.

    "Do you need sponsorship?" -> needs_sponsorship. "Authorized ... without / with no need for sponsorship?"
    -> Yes only if authorized and no sponsorship needed. Any other wording -> None, so the bot pauses."""
    auth = str(profile.get("authorized_to_work_us", "")).strip().lower()
    need = str(profile.get("needs_sponsorship", "")).strip().lower()
    if need not in ("yes", "no"):
        return None
    if NEGATED.search(text):
        if auth not in ("yes", "no"):
            return None
        return "Yes" if auth == "yes" and need == "no" else "No"
    if NEEDS.search(text):
        return need.capitalize()
    return None


def answer_for(label: str, profile: dict) -> str | None:
    """Profile answer for a field label, or None. Custom answers win over the built-in rules."""
    text = " ".join(label.lower().split())
    for q, a in (profile.get("answers") or {}).items():
        if q.lower() in text and str(a).strip():
            return str(a)
    if SPONSOR.search(text):
        return sponsorship_answer(text, profile)
    for key, pat in RULES:
        if re.search(pat, text):
            if key == "full_name":
                v = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()

            else:
                v = str(profile.get(key, "") or "").strip()
            return v or None
    return None


def pick_option(answer: str, options: list[str]) -> str | None:
    """The option matching an answer: exact, then prefix, then contains; Yes/No aware."""
    a = answer.strip().lower()
    opts = [(o, o.strip().lower()) for o in options if o.strip()]
    for o, low in opts:
        if low == a:
            return o
    for o, low in opts:
        if low.startswith(a) or a.startswith(low):
            return o
    if a in ("yes", "no"):
        for o, low in opts:
            if re.match(rf"^{a}\b", low):
                return o
    for o, low in opts:
        if a in low:
            return o
    if "decline" in a or "not want" in a or "wish to answer" in a or "prefer not" in a:
        for o, low in opts:
            if re.search(r"decline|prefer not|not (wish|want) to|don'?t wish", low):
                return o
    return None


def visible_captcha(page) -> bool:
    """A CAPTCHA the person has to solve: a visible challenge or checkbox frame, at any nesting depth.

    Background ("invisible") reCAPTCHA and its corner badge are on many pages and need nothing from anyone,
    so they don't count. Checkboxes (Cloudflare's is about 65px tall) and challenges do."""
    for fr in page.frames:
        url = fr.url or ""
        if fr is page.main_frame or not CAPTCHA.search(url) or "size=invisible" in url:
            continue
        try:
            el = fr.frame_element()
            box = el.bounding_box() if el.is_visible() else None
        except Exception:
            continue
        if box and box["width"] >= 150 and box["height"] >= 50:
            return True
    return False


SIGNIN = "the site wants you to sign in"


def signin_page(page) -> bool:
    """A sign-in step: a known login host, or any page with a visible password box."""
    if SIGNIN_URL.search(page.url or ""):
        return True
    try:
        return page.locator("input[type=password]:visible").count() > 0
    except Exception:
        return False


def blocker(page) -> str | None:
    """A sign-in page, CAPTCHA or human check the bot must not try to pass. None if clear."""
    try:
        if visible_captcha(page):
            return "a CAPTCHA appeared"
        body = page.inner_text("body", timeout=5000)[:20000]
    except Exception:
        return None
    if HUMAN.search(body):
        return "the site asked to verify you're human"
    if signin_page(page):
        return SIGNIN
    return None


JS_FIELDS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelOf = el => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    const by = el.getAttribute('aria-labelledby');
    if (by) return by.split(' ').map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.innerText; }
    const wrap = el.closest('label'); if (wrap) return wrap.innerText;
    const fs = el.closest('fieldset'); if (fs && fs.querySelector('legend')) return fs.querySelector('legend').innerText;
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const t = (p.innerText || '').trim(); if (t && t.length < 300) return t;
    }
    return el.getAttribute('placeholder') || el.name || '';
  };
  const out = []; let n = 0;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.type || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'password', 'search'].includes(type)) continue;
    if (type !== 'file' && !vis(el)) continue;
    if (el.disabled || el.readOnly) continue;
    const id = 'jab-' + (n++); el.setAttribute('data-jab', id);
    const req = el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(labelOf(el).trim());
    let group = '';
    if (type === 'radio') { const fs = el.closest('fieldset,[role=radiogroup]');
      group = el.name || (fs ? (fs.querySelector('legend') || fs).innerText.slice(0, 200) : id); }
    const opts = el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text) : [];
    const filled = type === 'checkbox' || type === 'radio' ? el.checked :
                   type === 'file' ? el.files.length > 0 :
                   el.tagName === 'SELECT' ? el.selectedIndex > 0 || (el.value && !/select|choose/i.test(el.options[el.selectedIndex]?.text || '')) :
                   !!el.value;
    let own = '';
    if (type === 'radio' || type === 'checkbox') {
      if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) own = l.innerText; }
      if (!own && el.closest('label')) own = el.closest('label').innerText;
      own = own || el.value;
    }
    const fs = el.closest('fieldset,[role=radiogroup]');
    const q = type === 'radio' ? (fs ? ((fs.querySelector('legend') || {}).innerText || fs.getAttribute('aria-label') || '') : '') || labelOf(el) : labelOf(el);
    out.push({id, type, label: (q || '').trim().slice(0, 300), own: (own || '').trim(), required: !!req, options: opts, filled, group});
  }
  return out;
}
"""


@dataclass
class StepResult:
    filled: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # required questions with no answer
    uploaded: bool = False


def fill_page(page, profile: dict, resume_path: str | None) -> StepResult:
    """Fill every visible field the profile can answer. Leaves anything else alone."""
    res = StepResult()
    raw = page.evaluate(JS_FIELDS)
    radios: dict[str, list[dict]] = {}
    for f in raw:
        if f["type"] == "radio":
            radios.setdefault(f["group"], []).append(f)
            continue
        loc = page.locator(f'[data-jab="{f["id"]}"]')
        label = f["label"]
        if f["type"] == "file":
            if resume_path and not f["filled"] and (RESUME_LABEL.search(label) or not LETTER_LABEL.search(label)) and not res.uploaded:
                loc.set_input_files(resume_path)
                res.uploaded = True
                res.filled.append("resume upload")
            continue
        if f["filled"]:
            continue
        ans = answer_for(label, profile)
        if f["type"] == "checkbox":
            if re.search(r"(i agree|i acknowledge|i certify|i confirm|terms|privacy|consent)", label, re.I) and f["required"]:
                res.missing.append(label)  # agreements are the person's to accept
            elif ans and ans.lower() in ("yes", "true"):
                loc.check()
                res.filled.append(label)
            elif f["required"]:
                res.missing.append(label)
            continue
        if ans is None:
            if f["required"]:
                res.missing.append(label)
            continue
        if f["type"] == "select-one" or f["options"]:
            opt = pick_option(ans, f["options"])
            if opt is None:
                if f["required"]:
                    res.missing.append(f"{label} (no option matches '{ans}')")
                continue
            loc.select_option(label=opt)
        else:
            loc.fill(ans)
        res.filled.append(label)
    for group in radios.values():
        if any(r["filled"] for r in group):
            continue
        label = group[0]["label"]
        ans = answer_for(label, profile)
        opt = pick_option(ans, [r["own"] for r in group]) if ans else None
        if opt is None:
            if any(r["required"] for r in group) or ans:
                res.missing.append(label)
            continue
        target = next(r for r in group if r["own"] == opt)
        page.locator(f'[data-jab="{target["id"]}"]').check(force=True)
        res.filled.append(label)
    return res


def find_button(page, pattern: re.Pattern, roles=("button", "link")):
    for role in roles:
        loc = page.get_by_role(role, name=pattern)
        n = loc.count()
        for i in range(n):
            b = loc.nth(i)
            try:
                if b.is_visible() and b.is_enabled():
                    return b
            except Exception:
                continue
    for b in page.locator("input[type=submit]:visible").all():
        if pattern.search(b.get_attribute("value") or ""):
            return b
    return None


def job_gone(page, status: int | None) -> bool:
    """The posting was taken down: a 404/410, or the page says so."""
    if status in (404, 410):
        return True
    try:
        return bool(GONE.search(page.inner_text("body", timeout=5000)[:5000]))
    except Exception:
        return False


def find_submit(page):
    """The form's final submit button. Buttons only: a link named "Submit Resume" opens a form, it doesn't send one."""
    return find_button(page, SUBMIT, roles=("button",))


def find_start_link(page):
    """A "Submit Resume" style link that opens the application form (its href goes to an apply page)."""
    loc = page.get_by_role("link", name=START_LINK)
    for i in range(loc.count()):
        b = loc.nth(i)
        try:
            if b.is_visible() and "/apply" in (b.evaluate("e => e.href || ''") or ""):
                return b
        except Exception:
            continue
    return None


def done(page) -> bool:
    try:
        return bool(DONE.search(page.inner_text("body", timeout=5000)[:20000]))
    except Exception:
        return False
