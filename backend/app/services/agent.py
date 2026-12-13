"""Application agent: given a posting, the model decides what to do next, one action at a time.

The loop is ordinary code. Each step sends the current state to the small model, which picks
one action from a fixed list (with arguments) as JSON. Code checks the action is allowed, runs
it, records what happened and what it cost, and asks again, until the model finishes or a cap
is hit:

- at most `agent_max_steps` decisions per run,
- at most `agent_max_cost_usd` per run, checked before every action that costs money,
- the daily budget guard in the LLM client still applies to every call,
- an action that would repeat one already done is refused and reported back to the model,
- two refused actions in a row end the run.

Decisions use the cheap model. Only the tailoring actions call the larger model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM, BudgetExceeded, LLMError
from app.models import AgentRun, Application, Job, Resume
from app.services import job_fetch, tracker, triage
from app.services.tailor import job_brief, tailor

ACTIONS = ("tailor_bullets", "write_cover_letter", "add_to_tracker", "apply_via_tsenta", "finish")

# Rough upper bound on what one tailoring call costs, for the per-run cap check.
TAILOR_COST_ESTIMATE = {"tailor_bullets": 0.02, "write_cover_letter": 0.012}

SYSTEM = """You are a job application agent working for one candidate. For one job posting you decide,
one action at a time, what to prepare. Spend money only when it is likely to pay off.

Actions (pick exactly one per turn):
- tailor_bullets(resume): rewrite the candidate's most relevant bullets for this job with the larger model (~1-2 cents).
- write_cover_letter(resume): draft a cover letter with the larger model (~1 cent).
- add_to_tracker(): save the job to the application tracker as "saved" with the resume to use.
- apply_via_tsenta(resume): send the tailored resume PDF (and cover letter, if written) to Tsenta, which creates the
  application and waits for the candidate's approval there. Only after tailor_bullets succeeded, only when auto-apply
  is on, and only for a verdict of apply. Uses one Tsenta application credit.
- finish(verdict, summary): stop. verdict is apply, maybe or skip. summary is 1-3 plain sentences for the candidate.

How to decide:
- Use the fit scores. Best score under 50, or a must-have gap the candidate clearly lacks: finish with skip, spend nothing.
- 50-69: tailor bullets with the recommended resume, add to tracker, finish with maybe and name the gaps.
- 70 and up: tailor bullets, add to tracker, finish with apply.
- With auto-apply on and a best score of 70 or more: tailor_bullets, (cover letter if the rules allow), add_to_tracker,
  apply_via_tsenta, then finish with apply. Never apply below 70.
- Write a cover letter only if it is allowed AND (the posting asks for one OR the best score is 80 or more).
- Use the recommended resume unless another resume scores clearly higher.
- Never repeat an action that already succeeded. If an action failed, do not retry it; work around it or finish.
- Keep "thought" to one short sentence.

Reply with JSON only."""

STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "resume": {"type": "string"},
        "verdict": {"type": "string", "enum": ["apply", "maybe", "skip", ""]},
        "summary": {"type": "string"},
    },
    "required": ["thought", "action", "resume", "verdict", "summary"],
    "additionalProperties": False,
}


@dataclass
class RunState:
    job: Job
    fit: dict
    allow_cover_letter: bool
    auto_apply: bool = False
    steps: list[dict] = field(default_factory=list)
    cost: float = 0.0
    done: set[str] = field(default_factory=set)
    generations: dict[str, int] = field(default_factory=dict)
    application_id: int | None = None
    approval_url: str | None = None


def _asks_for_letter(job: Job) -> bool:
    return "cover letter" in (job.raw_text or "").lower()


def _state_prompt(st: RunState, steps_left: int, budget_left: float) -> str:
    fits = "\n".join(
        f"- {f['resume']}: score {f['score']} ({f['verdict']}); matched {', '.join(f['matched']) or 'none'}; "
        f"gaps {', '.join(f['gaps']) or 'none'}; {f['years_note']}"
        for f in st.fit["fits"]
    ) or "- no resumes uploaded"
    history = "\n".join(
        f"{i}. {s['action']}{'(' + s['resume'] + ')' if s.get('resume') else ''} -> {s['observation']}"
        for i, s in enumerate(st.steps, 1)
    ) or "none yet"
    return (
        f"<job>\n{job_brief(st.job)}\nPosting asks for a cover letter: {'yes' if _asks_for_letter(st.job) else 'no'}\n</job>\n"
        f"<fit>\n{fits}\nRecommended resume: {st.fit['recommended_resume']}\n</fit>\n"
        f"Cover letter allowed: {'yes' if st.allow_cover_letter else 'no'}\n"
        f"Auto-apply via Tsenta: {'on' if st.auto_apply else 'off'}\n"
        f"Actions so far:\n{history}\n"
        f"Steps left: {steps_left}. Run budget left: ${budget_left:.3f}.\n"
        "Choose the next action."
    )


def _resume_named(db: Session, name: str, st: RunState) -> Resume | None:
    name = (name or "").strip().lower() or (st.fit["recommended_resume"] or "")
    return db.scalar(select(Resume).where(Resume.name == name))


def _do(db: Session, llm: LLM, st: RunState, d: dict, budget_left: float) -> tuple[str, float]:
    """Run one action. Returns (observation, cost)."""
    action = d["action"]
    if action in st.done:
        return f"refused: {action} already done", 0.0

    if action in ("tailor_bullets", "write_cover_letter"):
        if action == "write_cover_letter" and not st.allow_cover_letter:
            return "refused: cover letters are not allowed for this run", 0.0
        if TAILOR_COST_ESTIMATE[action] > budget_left:
            return f"refused: not enough run budget left (${budget_left:.3f})", 0.0
        resume = _resume_named(db, d.get("resume", ""), st)
        if resume is None:
            return f"failed: no resume named {d.get('resume')!r}", 0.0
        kind = "bullets" if action == "tailor_bullets" else "cover_letter"
        gen, cost, hit, _ = tailor(db, llm, st.job, resume, kind)
        st.done.add(action)
        st.generations[kind] = gen.id
        d["resume"] = resume.name
        if kind == "bullets":
            n = len(gen.output.get("bullets", []))
            missing = gen.output.get("missing_requirements", [])
            obs = f"ok: {n} bullets tailored with {resume.name}"
            if missing:
                obs += f"; not on resume: {', '.join(missing[:4])}"
        else:
            obs = f"ok: cover letter drafted with {resume.name}"
        if gen.warnings:
            obs += f"; {len(gen.warnings)} fabrication warnings"
        if hit:
            obs += " (cached, free)"
        return obs, cost

    if action == "add_to_tracker":
        existing = db.scalar(select(Application).where(Application.job_id == st.job.id))
        if existing is not None:
            st.done.add(action)
            st.application_id = existing.id
            if existing.source != "agent":
                existing.source = "agent"
                db.commit()
            return f"ok: already in tracker as {existing.stage}", 0.0
        variant = d.get("resume") or st.fit["recommended_resume"]
        app = tracker.create(db, company=st.job.company or "Unknown company", role=st.job.title or "Role",
                             job_id=st.job.id, resume_variant=variant, notes="Added by the application agent", source="agent")
        st.done.add(action)
        st.application_id = app.id
        return f"ok: saved to tracker (follow up on {app.follow_up_on})", 0.0

    if action == "apply_via_tsenta":
        return _apply_tsenta(db, st, d)

    return f"refused: unknown action {action}", 0.0


def _ensure_application(db: Session, st: RunState, variant: str | None) -> Application:
    app = db.get(Application, st.application_id) if st.application_id else None
    app = app or db.scalar(select(Application).where(Application.job_id == st.job.id))
    if app is None:
        app = tracker.create(db, company=st.job.company or "Unknown company", role=st.job.title or "Role",
                             job_id=st.job.id, resume_variant=variant, notes="Added by the application agent", source="agent")
    st.application_id = app.id
    st.done.add("add_to_tracker")
    return app


def send_to_tsenta(db: Session, job: Job, bullets: "Generation", letter: "Generation | None",
                   application: Application | None = None) -> tuple[Application, "tsenta.ApplyResult | None"]:
    """Build the PDF from a bullets generation and create the Tsenta application. No fit or warning checks:
    callers decide. Returns (tracker row, result or None when it was already sent)."""
    from app.services import resume_pdf, tsenta

    pdf, _, _ = resume_pdf.generation_pdf(db, bullets)
    resume = db.get(Resume, bullets.resume_id)
    app = application or db.scalar(select(Application).where(Application.job_id == job.id))
    if app is None:
        app = tracker.create(db, company=job.company or "Unknown company", role=job.title or "Role",
                             job_id=job.id, resume_variant=resume.name, notes="Added by the application agent",
                             source="agent")
    if app.external and app.external.get("application_id"):
        return app, None
    res = tsenta.apply(db, job_url=job.url, pdf=pdf, resume_variant=resume.name,
                       cover_letter=letter.output.get("letter") if letter else None)
    app.external = {"service": "tsenta", "application_id": res.application_id, "approval_url": res.approval_url,
                    "status": res.status, "profile": res.profile_name}
    app.resume_variant = resume.name
    app.notes = (app.notes + "\n" if app.notes else "") + "Sent to Tsenta; waiting for approval."
    db.commit()
    return app, res


def _apply_tsenta(db: Session, st: RunState, d: dict) -> tuple[str, float]:
    from app.models import Generation
    from app.services import tsenta

    if not st.auto_apply:
        return "refused: auto-apply is off for this run", 0.0
    if "bullets" not in st.generations:
        return "refused: tailor_bullets must succeed first", 0.0
    best = max((f["score"] for f in st.fit["fits"]), default=0)
    if best < 70:
        return f"refused: best fit {best} is below the auto-apply threshold of 70", 0.0
    if not st.job.url:
        return "refused: no job link to apply to", 0.0
    gen = db.get(Generation, st.generations["bullets"])
    if gen.warnings:
        return f"refused: the tailored bullets have {len(gen.warnings)} fabrication warnings; review them first", 0.0
    letter = None
    if "cover_letter" in st.generations:
        lg = db.get(Generation, st.generations["cover_letter"])
        letter = None if lg.warnings else lg
    app = db.get(Application, st.application_id) if st.application_id else None
    try:
        app, res = send_to_tsenta(db, st.job, gen, letter, app)
    except tsenta.TsentaError as e:
        return f"failed: {e}", 0.0
    st.application_id = app.id
    st.done.update({"add_to_tracker", "apply_via_tsenta"})
    if res is None:
        return "ok: already sent to Tsenta earlier", 0.0
    st.approval_url = res.approval_url
    return f"ok: Tsenta application created ({res.status}); approve it on Tsenta", 0.0


def _failed_run(db: Session, message: str, steps: list[dict]) -> AgentRun:
    rec = AgentRun(job_id=None, status="error", summary=message, steps=steps, cost_usd=0.0)
    db.add(rec)
    db.commit()
    rec.generations, rec.application_id, rec.fit, rec.approval_url = {}, None, None, None
    return rec


def run(db: Session, llm: LLM, *, url: str | None = None, text: str | None = None, job_id: int | None = None,
        allow_cover_letter: bool = True, auto_apply: bool = False,
        fetcher: job_fetch.Fetcher | None = None) -> AgentRun:
    s = get_settings()
    first_steps: list[dict] = []
    fetched: job_fetch.FetchedJob | None = None
    if job_id is not None:
        job = db.get(Job, job_id)
        if job is None:
            raise ValueError("job not found")
    else:
        if url and not (text and len(text.strip()) >= 50):
            try:
                fetched = job_fetch.fetch_job(url, fetcher)
            except job_fetch.FetchError as e:
                step = {"thought": "", "action": "fetch_job", "resume": "", "observation": f"failed: {e}",
                        "decision_cost_usd": 0.0}
                return _failed_run(db, f"Could not fetch the posting: {e}", [step])
            text = job_fetch.as_posting_text(fetched)
            first_steps.append({"thought": "", "action": "fetch_job", "resume": "", "decision_cost_usd": 0.0,
                                "observation": f"ok: {fetched.title or 'posting'}"
                                               f"{' at ' + fetched.company if fetched.company else ''} "
                                               f"from {fetched.source} ({len(fetched.text)} chars)"})
        if not (text and len(text.strip()) >= 50):
            raise ValueError("give a job link, a job_id or at least 50 characters of posting text")
        job, _, _ = triage.triage(db, llm, text, url=url)
        if fetched:
            # The board's own fields beat what the extractor guessed.
            job.title = fetched.title or job.title
            job.company = fetched.company if fetched.source != "page" and fetched.company else (job.company or fetched.company)
            job.location = fetched.location or job.location
            job.url = fetched.apply_url or url
            db.commit()

    if auto_apply:
        from app.services import tsenta
        auto_apply = tsenta.status(db)["connected"]
    st = RunState(job=job, fit=triage.score_job(db, job), allow_cover_letter=allow_cover_letter, auto_apply=auto_apply)
    st.steps.extend(first_steps)
    record = AgentRun(job_id=job.id, status="running", steps=[])
    db.add(record)
    db.commit()

    verdict, summary, status = "", "", "stopped"
    try:
        for step in range(s.agent_max_steps):
            budget_left = s.agent_max_cost_usd - st.cost
            out = llm.complete(
                db, feature="agent_step", tier="cheap", system=SYSTEM,
                prompt=_state_prompt(st, s.agent_max_steps - step, budget_left),
                max_tokens=s.max_tokens_agent_step, schema=STEP_SCHEMA, use_cache=False,
            )
            st.cost += out.cost_usd
            d = out.data if isinstance(out.data, dict) else json.loads(out.text)
            if d.get("action") not in ACTIONS:
                d["action"] = "finish"
            entry = {"thought": d.get("thought", ""), "action": d["action"], "resume": d.get("resume", ""),
                     "decision_cost_usd": round(out.cost_usd, 6)}
            if d["action"] == "finish":
                verdict = d.get("verdict") or "maybe"
                summary = d.get("summary", "")
                entry["observation"] = f"finished: {verdict}"
                st.steps.append(entry)
                status = "done"
                break
            try:
                obs, cost = _do(db, llm, st, d, s.agent_max_cost_usd - st.cost)
            except (LLMError, BudgetExceeded) as e:
                obs, cost = f"failed: {e}", 0.0
            st.cost += cost
            entry.update(resume=d.get("resume", ""), observation=obs, action_cost_usd=round(cost, 6))
            st.steps.append(entry)
            if st.cost >= s.agent_max_cost_usd:
                summary = f"Stopped: run budget of ${s.agent_max_cost_usd:.2f} used."
                break
            if len(st.steps) >= 2 and all(x["observation"].startswith("refused") for x in st.steps[-2:]):
                summary = "Stopped: the agent kept choosing actions that were not allowed."
                break
        else:
            summary = summary or f"Stopped after {s.agent_max_steps} steps without finishing."
    except BudgetExceeded as e:
        status, summary = "stopped", str(e)
    except LLMError as e:
        status, summary = "error", str(e)

    record.status = status
    record.verdict = verdict
    record.summary = summary
    record.steps = st.steps
    record.cost_usd = round(st.cost, 6)
    record.generations = dict(st.generations)
    if "apply_via_tsenta" in st.done:
        record.decision = "applied"
    db.commit()
    record.application_id = st.application_id
    record.approval_url = st.approval_url
    record.fit = st.fit
    return record
