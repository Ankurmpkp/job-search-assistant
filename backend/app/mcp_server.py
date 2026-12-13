"""MCP server: exposes the assistant as tools for Claude apps (claude.ai custom connector).

When Claude in claude.ai calls these tools, Claude itself does the reading and
writing on the user's plan, so none of these tools call a model. They return
data, store results and run the deterministic checks.
"""

from __future__ import annotations

from datetime import date

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Application, Job, Resume
from app.services import tracker, triage
from app.services.skills import extract_skills
from app.services.tailor import _NUM, check_letter, pick_bullets

INSTRUCTIONS = """Tools for one person's job search: their resumes, analysed job postings and application tracker.
Typical flow for a new posting: triage_job -> read the posting yourself and call save_job_details with the
title, company and must-have / nice-to-have skills -> get_fit. To tailor: get_relevant_bullets, write the
rewrite yourself using only facts from the resume, then check_tailored_text before showing it.
Never invent experience. Dates are ISO (YYYY-MM-DD)."""

mcp = MCPServer(name="job-search-assistant", instructions=INSTRUCTIONS)


def _app_dict(a: Application) -> dict:
    return {
        "id": a.id, "company": a.company, "role": a.role, "stage": a.stage,
        "job_id": a.job_id, "resume_variant": a.resume_variant,
        "applied_on": a.applied_on.isoformat() if a.applied_on else None,
        "follow_up_on": a.follow_up_on.isoformat() if a.follow_up_on else None,
        "notes": a.notes,
    }


def _job_dict(j: Job) -> dict:
    return {
        "id": j.id, "title": j.title, "company": j.company, "location": j.location,
        "seniority": j.seniority, "remote": j.remote, "min_years": j.min_years,
        "must_have": j.must_have, "nice_to_have": j.nice_to_have, "summary": j.summary, "url": j.url,
    }


def _resume(db, name: str | None) -> Resume:
    q = select(Resume).order_by(Resume.name)
    if name:
        q = q.where(Resume.name == name.strip().lower())
    r = db.scalars(q).first()
    if r is None:
        raise ValueError("no resume found; add one in the web app first" if not name else f"no resume named {name!r}")
    return r


# ---- resumes & jobs -------------------------------------------------------

@mcp.tool()
def list_resumes() -> list[dict]:
    """List resume variants with their detected skills and years of experience."""
    with SessionLocal() as db:
        return [{"name": r.name, "skills": r.skills, "years_experience": r.years_experience, "bullets": len(r.bullets)}
                for r in db.scalars(select(Resume).order_by(Resume.name))]


@mcp.tool()
def get_resume(name: str | None = None) -> dict:
    """Full text of a resume variant (default: the first one). Use it as the only source of facts when writing."""
    with SessionLocal() as db:
        r = _resume(db, name)
        return {"name": r.name, "text": r.text, "skills": r.skills}


@mcp.tool()
def triage_job(text: str, url: str | None = None) -> dict:
    """Store a job posting and score it against every resume using rule-based extraction.

    Returns the job id, the extracted facts and fit per resume. Rules cannot read title, company or
    the must-have split reliably: read the posting yourself and call save_job_details to refine them.
    """
    with SessionLocal() as db:
        job, cached, notes = triage.triage(db, llm=None, text=text, url=url, use_llm=False)  # type: ignore[arg-type]
        return {"job": _job_dict(job), "already_seen": cached, "notes": notes, "fit": triage.score_job(db, job)}


@mcp.tool()
def save_job_details(
    job_id: int,
    title: str,
    company: str,
    location: str = "",
    must_have: list[str] | None = None,
    nice_to_have: list[str] | None = None,
    summary: list[str] | None = None,
) -> dict:
    """Save the details you read from a posting, then return the updated fit.

    must_have / nice_to_have can be free text; they are mapped to the skill vocabulary, and items
    outside it are returned as unmatched so you can mention them to the user.
    """
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise ValueError(f"no job with id {job_id}")
        unmatched: list[str] = []
        if must_have is not None:
            canon, raw = triage._canon(must_have)
            job.must_have = canon or job.must_have
            unmatched += raw
        if nice_to_have is not None:
            canon, raw = triage._canon(nice_to_have)
            job.nice_to_have = sorted(set(canon) - set(job.must_have))
            unmatched += raw
        job.title, job.company, job.location = title, company, location or job.location
        if summary is not None:
            job.summary = summary[:3]
        job.extracted_by = "connector"
        db.commit()
        return {"job": _job_dict(job), "unmatched_requirements": unmatched, "fit": triage.score_job(db, job)}


@mcp.tool()
def get_fit(job_id: int) -> dict:
    """Fit score of a saved job against every resume, with matched skills, gaps and the recommended resume."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise ValueError(f"no job with id {job_id}")
        return {"job": _job_dict(job), "fit": triage.score_job(db, job)}


@mcp.tool()
def list_jobs(limit: int = 20) -> list[dict]:
    """Recently analysed job postings, newest first."""
    with SessionLocal() as db:
        jobs = db.scalars(select(Job).order_by(Job.created_at.desc()).limit(min(limit, 100)))
        return [{"id": j.id, "title": j.title, "company": j.company, "created_at": j.created_at.isoformat()} for j in jobs]


# ---- tailoring support ------------------------------------------------------

@mcp.tool()
def get_relevant_bullets(job_id: int, resume: str | None = None, limit: int = 6) -> dict:
    """The resume bullets that best match a job's skills, with ids. Rewrite these rather than the whole resume."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise ValueError(f"no job with id {job_id}")
        name = resume or triage.score_job(db, job)["recommended_resume"]
        r = _resume(db, name)
        bullets = pick_bullets(job, r, k=max(1, min(limit, 15)))
        return {"resume": r.name, "bullets": [{"id": b.id, "section": b.section, "text": b.text} for b in bullets]}


@mcp.tool()
def check_tailored_text(text: str, resume: str | None = None) -> dict:
    """Check tailored bullets or a cover letter against the resume before showing them.

    Flags numbers and skills that do not appear on the resume. Fix every warning or tell the user why.
    """
    with SessionLocal() as db:
        r = _resume(db, resume)
        warnings = check_letter(text, r)
        return {
            "resume": r.name,
            "ok": not warnings,
            "warnings": warnings,
            "numbers_found": sorted(set(_NUM.findall(text))),
            "skills_found": extract_skills(text),
        }


# ---- tracker ------------------------------------------------------------------

@mcp.tool()
def list_applications(stage: str | None = None) -> list[dict]:
    """Tracked applications, most recently updated first. Optional stage filter."""
    with SessionLocal() as db:
        q = select(Application).order_by(Application.updated_at.desc())
        if stage:
            q = q.where(Application.stage == stage)
        return [_app_dict(a) for a in db.scalars(q)]


@mcp.tool()
def pipeline_summary() -> str:
    """Counts per stage plus active applications and their follow-up dates."""
    with SessionLocal() as db:
        return tracker.snapshot(db, date.today())


@mcp.tool()
def due_followups() -> list[dict]:
    """Applications whose follow-up date is today or earlier."""
    with SessionLocal() as db:
        return [_app_dict(a) for a in tracker.due(db, date.today())]


@mcp.tool()
def add_application(company: str, role: str, stage: str = "saved", job_id: int | None = None,
                    resume_variant: str | None = None, notes: str = "") -> dict:
    """Track a new application. Stages: saved, applied, screening, interview, offer, rejected, withdrawn."""
    with SessionLocal() as db:
        return _app_dict(tracker.create(db, company=company, role=role, stage=stage, job_id=job_id,
                                        resume_variant=resume_variant, notes=notes))


@mcp.tool()
def move_application(application_id: int, stage: str, note: str = "") -> dict:
    """Move an application to a new stage. The follow-up date is reset for that stage."""
    with SessionLocal() as db:
        a = db.get(Application, application_id)
        if a is None:
            raise ValueError(f"no application with id {application_id}")
        return _app_dict(tracker.move(db, a, stage, note))


@mcp.tool()
def snooze_followup(application_id: int, days: int) -> dict:
    """Push an application's follow-up date out by a number of days (1-60)."""
    if not 1 <= days <= 60:
        raise ValueError("days must be between 1 and 60")
    with SessionLocal() as db:
        a = db.get(Application, application_id)
        if a is None:
            raise ValueError(f"no application with id {application_id}")
        return _app_dict(tracker.snooze(db, a, days))
