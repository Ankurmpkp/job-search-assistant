"""Review workspace for one agent run: talk it through, edit the documents, then decide.

Everything the agent produced stays editable. Each edit (by hand or through the conversation) stores a
new Generation and points the run at it, so earlier versions are kept and the PDF always matches what
you see. Deciding to apply ignores the agent's fit threshold: it is your call.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM
from app.models import AgentRun, Application, Generation, Job, Resume, Stage
from app.services import tracker, triage
from app.services.tailor import check_bullets, check_letter, job_brief, system_prompt, tailor

HISTORY_TURNS = 8

REVIEW_RULES = """You are helping the candidate review one job application before they decide to send it.
You see the job, the fit scores, the current tailored bullets and the current cover letter.
- Answer questions about this job and this application: fit, gaps, how to position experience, what to emphasize.
- When asked to change the bullets or the letter, return the full edited version in bullets / letter and set
  edit_bullets / edit_letter to true. Otherwise set them to false and return empty values.
- Keep every bullet's source_id. Never add facts, numbers, tools or employers that are not on the resume.
  If the user asks for something the resume cannot back, say so in reply instead of writing it.
- Bullets: one line each, plain language, no em dashes, no first person. Letter: under 250 words.
- Keep reply short (under 120 words). Decline anything unrelated to this application."""

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "edit_bullets": {"type": "boolean"},
        "bullets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"source_id": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["source_id", "text"],
                "additionalProperties": False,
            },
        },
        "edit_letter": {"type": "boolean"},
        "letter": {"type": "string"},
    },
    "required": ["reply", "edit_bullets", "bullets", "edit_letter", "letter"],
    "additionalProperties": False,
}


class WorkspaceError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_run(db: Session, run_id: int) -> AgentRun:
    run = db.get(AgentRun, run_id)
    if run is None:
        raise LookupError("run not found")
    if run.job_id is None:
        raise WorkspaceError("this run has no job (the posting could not be loaded)")
    return run


def current(db: Session, run: AgentRun) -> dict[str, Generation | None]:
    """Latest bullets and letter for the run. Older runs did not store ids, so fall back to the job's latest."""
    out: dict[str, Generation | None] = {}
    for kind in ("bullets", "cover_letter"):
        gid = (run.generations or {}).get(kind)
        gen = db.get(Generation, gid) if gid else None
        if gen is None and run.job_id:
            gen = db.scalar(select(Generation).where(Generation.job_id == run.job_id, Generation.kind == kind)
                            .order_by(Generation.id.desc()))
        out[kind] = gen
    return out


def _point(db: Session, run: AgentRun, gen: Generation) -> None:
    run.generations = {**(run.generations or {}), gen.kind: gen.id}  # new dict so JSON change is tracked
    db.commit()


def _resume_for(db: Session, run: AgentRun, docs: dict) -> Resume:
    for g in (docs.get("bullets"), docs.get("cover_letter")):
        if g is not None:
            return db.get(Resume, g.resume_id)
    job = db.get(Job, run.job_id)
    fit = triage.score_job(db, job)
    r = db.scalar(select(Resume).where(Resume.name == fit.get("recommended_resume")))
    r = r or db.scalar(select(Resume).order_by(Resume.id))
    if r is None:
        raise WorkspaceError("upload a resume first")
    return r


def detail(db: Session, run: AgentRun) -> dict:
    job = db.get(Job, run.job_id) if run.job_id else None
    docs = current(db, run) if job else {"bullets": None, "cover_letter": None}
    app = db.scalar(select(Application).where(Application.job_id == run.job_id)) if job else None
    resumes = [r.name for r in db.scalars(select(Resume).order_by(Resume.name))]
    return {
        "run": run,
        "job": job,
        "fit": triage.score_job(db, job) if job else None,
        "bullets": docs["bullets"],
        "cover_letter": docs["cover_letter"],
        "application": app,
        "messages": run.messages or [],
        "resumes": resumes,
    }


# ---- edits -------------------------------------------------------------------

def save_bullets(db: Session, run: AgentRun, items: list[dict], note: str = "edited by hand") -> Generation:
    docs = current(db, run)
    base = docs["bullets"]
    if base is None:
        raise WorkspaceError("no tailored bullets yet; tailor first")
    resume = db.get(Resume, base.resume_id)
    originals = {b.get("source_id"): b.get("original", "") for b in base.output.get("bullets", [])}
    bullets = []
    for b in items:
        sid, text = b.get("source_id"), (b.get("text") or "").strip()
        if sid not in originals:
            raise WorkspaceError(f"unknown bullet {sid}")
        if text:
            bullets.append({"source_id": sid, "text": text, "original": originals[sid]})
    output = {**base.output, "bullets": bullets, "note": note}
    sources = {r.id: r for r in resume.bullets if r.id in originals}
    gen = Generation(job_id=run.job_id, resume_id=resume.id, kind="bullets", output=output,
                     warnings=check_bullets(output, sources, resume))
    db.add(gen)
    db.commit()
    _point(db, run, gen)
    return gen


def save_letter(db: Session, run: AgentRun, letter: str, note: str = "edited by hand") -> Generation:
    docs = current(db, run)
    resume = _resume_for(db, run, docs)
    letter = letter.strip()
    if not letter:
        raise WorkspaceError("the letter is empty")
    gen = Generation(job_id=run.job_id, resume_id=resume.id, kind="cover_letter",
                     output={"letter": letter, "note": note}, warnings=check_letter(letter, resume))
    db.add(gen)
    db.commit()
    _point(db, run, gen)
    return gen


def retailor(db: Session, llm: LLM, run: AgentRun, kind: str, resume_name: str | None) -> tuple[Generation, float]:
    """Fresh draft (new model call, no cache), optionally from the other resume."""
    docs = current(db, run)
    resume = db.scalar(select(Resume).where(Resume.name == resume_name)) if resume_name else _resume_for(db, run, docs)
    if resume is None:
        raise WorkspaceError(f"no resume named {resume_name!r}")
    gen, cost, _, _ = tailor(db, llm, db.get(Job, run.job_id), resume, kind, regenerate=True)
    _point(db, run, gen)
    run.cost_usd = round((run.cost_usd or 0) + cost, 6)
    db.commit()
    return gen, cost


# ---- conversation ------------------------------------------------------------

def _context(db: Session, run: AgentRun, docs: dict) -> str:
    job = db.get(Job, run.job_id)
    fit = triage.score_job(db, job)
    parts = [job_brief(job)]
    for f in fit.get("fits", []):
        parts.append(f"Fit with {f['resume']}: {f['score']} (matched: {', '.join(f.get('matched', [])[:10]) or 'none'}; "
                     f"missing: {', '.join(f.get('gaps', [])[:10]) or 'none'}. {f.get('years_note', '')}")
    b = docs.get("bullets")
    if b is not None:
        parts.append("Current bullets (source_id: text):")
        parts += [f"{x['source_id']}: {x['text']}" for x in b.output.get("bullets", [])]
        if b.warnings:
            parts.append("Fabrication warnings on these bullets: " + "; ".join(b.warnings))
    else:
        parts.append("No tailored bullets yet.")
    l = docs.get("cover_letter")
    parts.append("Current cover letter:\n" + l.output.get("letter", "") if l is not None else "No cover letter yet.")
    return "\n".join(parts)


def converse(db: Session, llm: LLM, run: AgentRun, message: str) -> dict:
    message = message.strip()
    if not message:
        raise WorkspaceError("empty message")
    s = get_settings()
    docs = current(db, run)
    resume = _resume_for(db, run, docs)
    history = [{"role": m["role"], "content": m["content"]} for m in (run.messages or [])][-HISTORY_TURNS * 2:]
    prompt = f"<application>\n{_context(db, run, docs)}\n</application>\n\n{message}"
    out = llm.complete(db, feature="review", tier="smart", system=f"{REVIEW_RULES}\n\n{system_prompt(resume)}",
                       prompt=prompt, max_tokens=s.max_tokens_tailor, schema=REVIEW_SCHEMA, history=history,
                       use_cache=False)
    data = out.data if isinstance(out.data, dict) else {"reply": out.text, "edit_bullets": False, "edit_letter": False}
    changed: list[str] = []
    if data.get("edit_bullets") and data.get("bullets") and docs.get("bullets") is not None:
        try:
            g = save_bullets(db, run, data["bullets"], note=f"edited in review: {message[:80]}")
            changed.append("bullets" + (f" ({len(g.warnings)} warnings)" if g.warnings else ""))
        except WorkspaceError:
            pass
    if data.get("edit_letter") and (data.get("letter") or "").strip():
        g = save_letter(db, run, data["letter"], note=f"edited in review: {message[:80]}")
        changed.append("cover letter" + (f" ({len(g.warnings)} warnings)" if g.warnings else ""))
    reply = (data.get("reply") or "").strip()
    run.messages = [*(run.messages or []),
                    {"role": "user", "content": message, "at": _now()},
                    {"role": "assistant", "content": reply, "at": _now(), "changed": changed,
                     "cost_usd": round(out.cost_usd, 6)}]
    run.cost_usd = round((run.cost_usd or 0) + out.cost_usd, 6)
    db.commit()
    return {"reply": reply, "changed": changed, "cost_usd": out.cost_usd}


# ---- decision ----------------------------------------------------------------

def decide(db: Session, run: AgentRun, decision: str, *, include_letter: bool = True) -> dict:
    """apply: send to Tsenta with the current documents, whatever the fit. skip: withdraw the tracker row."""
    from app.services import agent, tsenta

    job = db.get(Job, run.job_id)
    docs = current(db, run)
    app = db.scalar(select(Application).where(Application.job_id == job.id))
    if decision == "skip":
        if app is not None and Stage.withdrawn in tracker.ALLOWED.get(app.stage, set()):
            tracker.move(db, app, Stage.withdrawn, note="Skipped after review")
        run.decision = "skipped"
        db.commit()
        return {"decision": "skipped", "application_id": app.id if app else None, "approval_url": None}
    if decision != "apply":
        raise WorkspaceError("decision must be apply or skip")
    if docs["bullets"] is None:
        raise WorkspaceError("tailor the bullets before applying")
    if not job.url:
        raise WorkspaceError("this job has no link to apply to")
    if not tsenta.status(db)["connected"]:
        raise WorkspaceError("connect Tsenta in Settings first")
    letter = docs["cover_letter"] if include_letter else None
    try:
        app, res = agent.send_to_tsenta(db, job, docs["bullets"], letter, app)
    except tsenta.TsentaError as e:
        raise WorkspaceError(str(e)) from e
    run.decision = "applied"
    db.commit()
    approval = res.approval_url if res else (app.external or {}).get("approval_url")
    return {"decision": "applied", "application_id": app.id, "approval_url": approval,
            "already_sent": res is None}
