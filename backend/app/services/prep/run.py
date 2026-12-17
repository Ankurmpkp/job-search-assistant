"""The daily prep job: scan, filter, score, queue, prepare the best roles with the agent, email the list.

Nothing here applies to a job. Rows wait in the queue until the candidate opens the posting,
applies on the company's site and marks the row applied (which moves it in the tracker).

Cost: scanning, filtering, scoring and the queue are plain code. Each posting that passes the
filters gets one cheap-model extraction (via triage, cached by content), and only the top
`prep_agent_runs` rows get an agent run. The daily budget guard covers all of it.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM, BudgetExceeded, LLMError
from app.models import Application, Job, LLMCall, Stage
from app.models_prep import PrepCompany, PrepItem, PrepRun, PrepSeen
from app.services import agent as agent_svc
from app.services import tracker, triage
from app.services.job_fetch import FetchError
from app.services.prep import filters
from app.services.prep.sources import SOURCES, Posting, Source

# Defaults carried over from the scheduled prep: Amazon fills its open slots (max 5 open),
# Microsoft caps at 10 open applications and 15 new rows a run, Apple 15 a run, Meta 3 per 90 days.
DEFAULTS = [
    dict(key="amazon", name="Amazon", app_limit=5, window_days=0, per_run=5, expire_from="posted"),
    dict(key="microsoft", name="Microsoft", app_limit=10, window_days=0, per_run=15, expire_from="posted"),
    dict(key="apple", name="Apple", app_limit=0, window_days=0, per_run=15, expire_from="posted"),
    dict(key="meta", name="Meta", app_limit=3, window_days=90, per_run=3, expire_from="queued"),
]

ALIASES = {
    "amazon": ("amazon", "aws", "amazon web services"),
    "microsoft": ("microsoft",),
    "apple": ("apple",),
    "meta": ("meta", "meta platforms", "facebook"),
}

OPEN = ("new", "hold", "check")  # waiting for a decision; these expire
BOT = ("approved", "applying", "needs_you", "failed")  # approved for the apply bot
VISIBLE = OPEN + BOT
ACTIVE_STAGES = (Stage.applied.value, Stage.screening.value, Stage.interview.value, Stage.offer.value)


STATUS_ORDER = {"needs_you": 0, "failed": 1, "applying": 2, "approved": 3, "new": 4, "check": 5, "hold": 6}


def queue_order(items) -> list[PrepItem]:
    """NEW first (best fit first), then rows to check by hand, then HOLD."""
    return sorted(items, key=lambda i: (STATUS_ORDER.get(i.status, 9), -(i.fit or 0), i.id))


def today_local() -> date:
    return datetime.now(ZoneInfo(get_settings().prep_timezone)).date()


def ensure_companies(db: Session) -> list[PrepCompany]:
    have = {c.key for c in db.scalars(select(PrepCompany))}
    for d in DEFAULTS:
        if d["key"] not in have:
            db.add(PrepCompany(**d, enabled=True, min_fit=75))
    db.commit()
    order = {d["key"]: i for i, d in enumerate(DEFAULTS)}
    return sorted(db.scalars(select(PrepCompany)), key=lambda c: order.get(c.key, 99))


def _is_company(name: str, key: str) -> bool:
    n = (name or "").strip().lower()
    return any(re.match(rf"{re.escape(a)}\b", n) for a in ALIASES.get(key, (key,)))


def sent_count(db: Session, comp: PrepCompany, today: date) -> int:
    """Applications that count against the company's limit, from the tracker."""
    apps = [a for a in db.scalars(select(Application).where(Application.stage != Stage.saved.value))
            if _is_company(a.company, comp.key)]
    if comp.window_days > 0:
        start = today - timedelta(days=comp.window_days)
        return sum(1 for a in apps if a.applied_on and a.applied_on >= start)
    return sum(1 for a in apps if a.stage in ACTIVE_STAGES)


def slots(db: Session, comp: PrepCompany, today: date) -> dict:
    # Approved for the bot counts as used, so approvals can't overshoot the limit.
    sent = sent_count(db, comp, today) + (db.scalar(
        select(func.count()).select_from(PrepItem).where(PrepItem.company == comp.key, PrepItem.status.in_(BOT))) or 0)
    open_slots = max(comp.app_limit - sent, 0) if comp.app_limit else None
    return {"sent": sent, "limit": comp.app_limit or None, "window_days": comp.window_days, "open": open_slots}


def expire(db: Session, today: date) -> dict[str, int]:
    days = get_settings().prep_expire_days
    comps = {c.key: c for c in db.scalars(select(PrepCompany))}
    out: Counter = Counter()
    for it in db.scalars(select(PrepItem).where(PrepItem.status.in_(OPEN))):
        if it.title and it.title != "Untitled role" and filters.title_reason(Posting(company=it.company, external_id=it.external_id,
                                                      title=it.title, url=it.url)):
            it.status = "skipped"  # queued under an older, looser title rule
            out[it.company] += 1
            continue
        comp = comps.get(it.company)
        ref = it.queued_on if (comp and comp.expire_from == "queued") or not it.posted_on else it.posted_on
        if ref and (today - ref).days > days:
            it.status = "expired"
            out[it.company] += 1
    db.commit()
    return dict(out)


def _mark_seen(db: Session, company: str, ext_id: str, outcome: str) -> None:
    db.merge(PrepSeen(company=company, external_id=ext_id, outcome=outcome[:128]))


def _in_tracker(db: Session, p: Posting) -> bool:
    return db.scalar(select(func.count()).select_from(Application).join(Job, Application.job_id == Job.id)
                     .where(Job.url == p.url)) > 0


def _why(fit: dict, best: dict) -> str:
    matched = ", ".join(best["matched"][:4]) or "few listed skills"
    gaps = ", ".join(best["gaps"][:3])
    s = f"Resume: {best['resume']}. Matches {matched}."
    if gaps:
        s += f" Gaps: {gaps}."
    if best.get("years_note"):
        s += f" {best['years_note']}"
    return s


def scan_company(db: Session, llm: LLM, src: Source, comp: PrepCompany, today: date, deadline: float) -> dict:
    s = get_settings()
    st: dict = {"name": comp.name, "listed": 0, "new": 0, "checked": 0, "kept": 0, "queued_new": 0, "queued_hold": 0,
                "check": 0, "dropped": Counter(), "error": "", "left_for_next_run": 0}
    since = today - timedelta(days=s.prep_lookback_days)
    try:
        postings = src.list_postings(since)
    except (FetchError, ValueError, KeyError, TypeError) as e:
        st["error"] = f"search failed: {e}"
        return st
    st["listed"] = len(postings)
    seen = set(db.scalars(select(PrepSeen.external_id).where(PrepSeen.company == comp.key)))
    seen |= set(db.scalars(select(PrepItem.external_id).where(PrepItem.company == comp.key)))

    if comp.key == "meta" and not seen:
        # First Meta run: the sitemap lists every open role (over a thousand) with no posting date, so
        # record them all as a baseline. Every later run reads only ids that were not there before.
        for p in postings:
            _mark_seen(db, comp.key, p.external_id, "baseline")
        db.commit()
        st["baseline"] = len(postings)
        postings = []

    new = [p for p in postings if p.external_id not in seen]
    st["new"] = len(new)
    candidates: list[tuple[int, Posting, Job, dict, dict]] = []
    reads = 0
    for p in new:
        if p.title:
            why = filters.title_reason(p)
            if why:
                st["dropped"][why.split(":")[0]] += 1
                _mark_seen(db, comp.key, p.external_id, why)
                continue
        if _in_tracker(db, p):
            st["dropped"]["already in tracker"] += 1
            _mark_seen(db, comp.key, p.external_id, "already in tracker")
            continue
        if reads >= s.prep_detail_cap or time.monotonic() > deadline:
            st["left_for_next_run"] += 1  # not marked seen: the next run picks it up
            continue
        reads += 1
        try:
            p = src.detail(p)
        except (FetchError, ValueError, KeyError, TypeError) as e:
            if p.title and not filters.title_reason(p):
                _add_item(db, comp.key, p, today, status="check", why=f"Could not read the posting ({e}); check it by hand.")
                st["check"] += 1
            _mark_seen(db, comp.key, p.external_id, f"check: {e}")
            continue
        st["checked"] += 1
        why = filters.title_reason(p) or filters.detail_reason(p, s.prep_max_years)
        if why:
            st["dropped"][re.sub(r"\d+\+? ?", "", why.split(":")[0]).strip()] += 1
            _mark_seen(db, comp.key, p.external_id, why)
            continue
        head = "\n".join(x for x in (p.title, comp.name, "; ".join(p.locations)) if x)
        try:
            job, _, _ = triage.triage(db, llm, f"{head}\n\n{p.text}", url=p.url)
        except (LLMError, BudgetExceeded):
            job, _, _ = triage.triage(db, llm, f"{head}\n\n{p.text}", url=p.url, use_llm=False)
        job.title, job.company, job.url = p.title or job.title, comp.name, p.url
        job.location = "; ".join(p.locations)[:256] or job.location
        db.commit()
        fit = triage.score_job(db, job)
        best = next((f for f in fit["fits"] if f["resume"] == fit["recommended_resume"]), None)
        score = best["score"] if best else 0
        if score < comp.min_fit:
            st["dropped"][f"fit under {comp.min_fit}"] += 1
            _mark_seen(db, comp.key, p.external_id, f"fit {score}")
            continue
        candidates.append((score, p, job, fit, best))
        _mark_seen(db, comp.key, p.external_id, f"kept, fit {score}")
    db.commit()

    st["kept"] = len(candidates)
    sl = slots(db, comp, today)
    waiting = db.scalar(select(func.count()).select_from(PrepItem)
                        .where(PrepItem.company == comp.key, PrepItem.status == "new")) or 0
    room = comp.per_run if sl["open"] is None else min(comp.per_run, max(sl["open"] - waiting, 0))
    for i, (score, p, job, fit, best) in enumerate(sorted(candidates, key=lambda c: -c[0])):
        status = "new" if i < room else "hold"
        _add_item(db, comp.key, p, today, status=status, fit=score, resume=best["resume"], why=_why(fit, best),
                  job_id=job.id)
        st["queued_new" if status == "new" else "queued_hold"] += 1
    db.commit()
    st["dropped"] = dict(st["dropped"])
    return st


def _add_item(db: Session, company: str, p: Posting, today: date, **kw) -> PrepItem:
    it = PrepItem(company=company, external_id=p.external_id, title=(p.title or "Untitled role")[:256],
                  location="; ".join(p.locations)[:256], url=p.url, posted_on=p.posted_on, queued_on=today, **kw)
    db.add(it)
    db.flush()
    return it


def prepare(db: Session, llm: LLM, it: PrepItem) -> PrepItem:
    """Run the application agent on one queued role: tailor, add to the tracker. Never applies."""
    if it.job_id is None:
        raise ValueError("this row has no posting text yet; open it and use the agent page")
    rec = agent_svc.run(db, llm, job_id=it.job_id, allow_cover_letter=False, auto_apply=False)
    it.agent_run_id = rec.id
    it.application_id = rec.application_id or it.application_id
    db.commit()
    return it


class ApplyError(ValueError):
    pass


def approve(db: Session, llm: LLM, it: PrepItem, today: date | None = None) -> PrepItem:
    """The candidate approved this role: prepare the tailored resume if needed and hand it to the apply bot."""
    comp = db.get(PrepCompany, it.company)
    name = comp.name if comp else it.company.title()
    if it.status not in OPEN + ("failed", "needs_you"):
        raise ApplyError(f"this row is already {it.status}")
    if comp is not None and it.status in OPEN:
        sl = slots(db, comp, today or today_local())
        if sl["open"] is not None and sl["open"] <= 0:
            raise ApplyError(f"no {name} slots left ({sl['sent']} of {sl['limit']})")
    if resume_generation(db, it) is None:
        if it.job_id is None:
            raise ApplyError("this row has no posting text; open it and apply by hand")
        prepare(db, llm, it)
        if resume_generation(db, it) is None:
            raise ApplyError("the agent did not produce a tailored resume; open Review resume and tailor it first")
    it.status, it.apply_note = "approved", ""
    db.commit()
    return it


def unapprove(db: Session, it: PrepItem) -> PrepItem:
    if it.status not in BOT:
        raise ApplyError(f"this row is {it.status}, not waiting for the apply bot")
    it.status = "new"
    db.commit()
    return it


def resume_generation(db: Session, it: PrepItem):
    """The tailored resume to upload: the run's current bullets (including edits on the review page)."""
    from app.models import AgentRun, Generation

    run = db.get(AgentRun, it.agent_run_id) if it.agent_run_id else None
    gid = ((run.generations or {}).get("bullets") if run else None)
    gen = db.get(Generation, gid) if gid else None
    if gen is None and it.job_id:
        gen = db.scalar(select(Generation).where(Generation.job_id == it.job_id, Generation.kind == "bullets")
                        .order_by(Generation.id.desc()))
    return gen


def claim(db: Session, limit: int = 5) -> list[tuple[PrepItem, int]]:
    """Approved rows for the apply bot, marked applying. Returns (row, resume generation id)."""
    out = []
    for it in queue_order(db.scalars(select(PrepItem).where(PrepItem.status == "approved"))):
        if len(out) >= limit:
            break
        gen = resume_generation(db, it)
        if gen is None:
            it.status, it.apply_note = "failed", "no tailored resume to upload"
            continue
        it.status = "applying"
        out.append((it, gen.id))
    db.commit()
    return out


def report(db: Session, it: PrepItem, outcome: str, note: str = "") -> PrepItem:
    """What the apply bot did: applied, needs_you (paused for the candidate) or failed."""
    if it.status not in BOT:
        raise ApplyError(f"this row is {it.status}, not with the apply bot")
    if outcome == "applied":
        it = mark_applied(db, it)
        it.apply_note = note[:2000]
    elif outcome in ("needs_you", "failed"):
        it.status, it.apply_note = outcome, note[:2000]
    else:
        raise ApplyError("outcome must be applied, needs_you or failed")
    db.commit()
    return it


def mark_applied(db: Session, it: PrepItem) -> PrepItem:
    from app.services import tsenta_sync

    app = db.get(Application, it.application_id) if it.application_id else None
    if app is None and it.job_id:
        app = db.scalar(select(Application).where(Application.job_id == it.job_id))
    comp = db.get(PrepCompany, it.company)
    if app is None:
        app = tracker.create(db, company=comp.name if comp else it.company.title(), role=it.title, job_id=it.job_id,
                             resume_variant=it.resume, notes="From the daily prep queue", source="agent")
    if app.stage == Stage.saved.value:
        app = tracker.move(db, app, Stage.applied.value, "applied from the daily prep queue")
        tsenta_sync.push_stage(db, app)
    it.application_id = app.id
    it.status = "applied"
    db.commit()
    return it


def skip(db: Session, it: PrepItem) -> PrepItem:
    app = db.get(Application, it.application_id) if it.application_id else None
    if app is not None and app.stage == Stage.saved.value:
        tracker.move(db, app, Stage.withdrawn.value, "skipped in the daily prep queue")
    it.status = "skipped"
    db.commit()
    return it


def run(db: Session, llm: LLM, *, trigger: str = "manual", sources: dict[str, Source] | None = None,
        today: date | None = None, send_email: bool = True) -> PrepRun:
    s = get_settings()
    today = today or today_local()
    comps = ensure_companies(db)
    rec = PrepRun(trigger=trigger, status="running", companies={})
    db.add(rec)
    db.commit()
    started = rec.started_at
    deadline = time.monotonic() + s.prep_time_budget_s
    expired = expire(db, today)
    results: dict = {}
    try:
        for comp in comps:
            if not comp.enabled:
                continue
            src = (sources or {}).get(comp.key) or SOURCES[comp.key]()
            st = scan_company(db, llm, src, comp, today, deadline)
            st["expired"] = expired.get(comp.key, 0)
            st["slots"] = slots(db, comp, today)
            results[comp.key] = st

        ran = 0
        todo = db.scalars(select(PrepItem).where(PrepItem.status == "new", PrepItem.agent_run_id.is_(None),
                                                  PrepItem.job_id.is_not(None)).order_by(PrepItem.fit.desc()))
        for it in list(todo):
            if ran >= s.prep_agent_runs:
                break
            try:
                prepare(db, llm, it)
                ran += 1
            except BudgetExceeded:
                break
            except (LLMError, ValueError):
                continue
        rec.agent_runs = ran
        rec.status = "done"
    except Exception as e:  # keep a record of what failed; the queue keeps what was saved
        db.rollback()
        rec.status = "error"
        results["_error"] = str(e)[:500]
        raise
    finally:
        rec.companies = results
        rec.finished_at = datetime.now(timezone.utc)
        since = started if started.tzinfo else started.replace(tzinfo=timezone.utc)
        rec.cost_usd = round(float(db.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                                             .where(LLMCall.created_at >= since)) or 0.0), 6)
        db.commit()

    if send_email:
        from app.services.prep import email as prep_email
        rec.email = prep_email.send_run(db, rec)
        db.commit()
    return rec
