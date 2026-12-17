"""Job triage: parse a posting once, then score fit against every resume variant.

Cost path for one new posting: free rules extraction, then one small-model call
for the fields rules cannot get (title, company, must-have vs nice-to-have).
A posting seen before costs nothing. Fit scoring is plain arithmetic.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM, BudgetExceeded, LLMError
from app.models import Job, Resume
from app.services import skills as sk

MAX_JOB_CHARS = 12_000

_BOILERPLATE = re.compile(
    r"equal opportunity|equal employment|reasonable accommodation|e-verify|pay transparency|"
    r"without regard to (race|religion)|protected veteran|privacy notice|cookie",
    re.IGNORECASE,
)

EXTRACT_SYSTEM = """You extract structured facts from job postings for a job seeker.
Rules:
- Copy facts from the posting only. If a field is not stated, return an empty string or empty list.
- must_have: skills, tools or qualifications the posting marks as required. Short noun phrases, max 12.
- nice_to_have: items marked preferred, bonus or nice to have. Max 8.
- summary: at most 3 short lines on what the role actually does day to day.
- title and company exactly as written. location as written, or "Remote"."""

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "company": {"type": "string"},
        "location": {"type": "string"},
        "must_have": {"type": "array", "items": {"type": "string"}},
        "nice_to_have": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "company", "location", "must_have", "nice_to_have", "summary"],
    "additionalProperties": False,
}


def clean_job_text(text: str) -> str:
    """Drop legal boilerplate paragraphs and collapse whitespace. Fewer tokens, same facts."""
    paras = re.split(r"\n\s*\n", text.replace("\r", ""))
    kept = [p.strip() for p in paras if p.strip() and not _BOILERPLATE.search(p)]
    cleaned = "\n\n".join(re.sub(r"[ \t]+", " ", p) for p in kept)
    return cleaned[:MAX_JOB_CHARS]


def content_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(norm.encode()).hexdigest()


def _first_line_title(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:256]
    return ""


def _canon(items: list[str]) -> tuple[list[str], list[str]]:
    """Map free-text requirements to vocabulary skills; return (canonical, unmatched)."""
    canonical: set[str] = set()
    unmatched: list[str] = []
    for item in items:
        found = sk.extract_skills(item)
        if found:
            canonical.update(found)
        else:
            unmatched.append(item)
    return sorted(canonical), unmatched


def triage(db: Session, llm: LLM, text: str, url: str | None = None, use_llm: bool = True) -> tuple[Job, bool, list[str]]:
    """Return (job, was_cached, notes)."""
    notes: list[str] = []
    h = content_hash(text)
    existing = db.scalar(select(Job).where(Job.content_hash == h))
    if existing is not None:
        return existing, True, ["Seen before: served from the database, no model call."]

    cleaned = clean_job_text(text)
    if len(text) > MAX_JOB_CHARS:
        notes.append(f"Posting was long; only the first {MAX_JOB_CHARS} characters after cleanup were analysed.")

    rule_skills = sk.extract_skills(cleaned)
    job = Job(
        content_hash=h, url=url, raw_text=text,
        title=_first_line_title(cleaned), seniority=sk.seniority(cleaned),
        remote=sk.remote(cleaned), min_years=sk.min_years(cleaned),
        must_have=rule_skills, nice_to_have=[], summary=[], extracted_by="rules",
    )

    if use_llm:
        try:
            out = llm.complete(db, feature="triage", tier="cheap", system=EXTRACT_SYSTEM, prompt=cleaned,
                               max_tokens=get_settings().max_tokens_extract, schema=EXTRACT_SCHEMA)
            d = out.data or {}
            must_c, must_raw = _canon(d.get("must_have", []))
            nice_c, nice_raw = _canon(d.get("nice_to_have", []))
            # Rules-found skills the model did not place go to must-have only if nothing else did.
            job.must_have = must_c or rule_skills
            job.nice_to_have = sorted(set(nice_c) - set(job.must_have))
            job.title = d.get("title") or job.title
            job.company = d.get("company", "")
            job.location = d.get("location", "")
            job.summary = d.get("summary", [])[:3]
            job.extracted_by = "model"
            if must_raw:
                notes.append("Requirements outside the skill list (check by hand): " + "; ".join(must_raw[:6]))
        except BudgetExceeded as e:
            notes.append(f"{e}. Used free rules-only extraction.")
        except LLMError as e:
            notes.append(f"Model extraction failed ({e}). Used free rules-only extraction.")

    db.add(job)
    db.commit()
    db.refresh(job)
    return job, False, notes


@dataclass
class Fit:
    resume: str
    score: int
    verdict: str
    matched: list[str]
    gaps: list[str]
    nice_matched: list[str]
    years_note: str


def _verdict(score: int) -> str:
    return "strong" if score >= 75 else "possible" if score >= 55 else "stretch"


# Programming languages. Postings that list several ("C#, C++, Java, or Perl") almost always mean any one of them.
LANGUAGES = {"Python", "Java", "Go", "JavaScript", "TypeScript", "C#", "C++", "Kotlin", "Ruby", "PHP", "Rust"}


# Coverage for a posting that names no skills at all: unknown, so a passing score (about 83 with the
# years met) but below postings whose named skills the resume actually covers.
NO_SKILLS_COVERAGE = 0.8


def _coverage(wanted: set[str], have: set[str]) -> float:
    """Share of the requirements the resume meets. Two or more languages count as one requirement,
    met by any of them, so "Java, C++ or C#" is not scored as three separate gaps."""
    langs = wanted & LANGUAGES
    rest = wanted - LANGUAGES if len(langs) >= 2 else wanted
    total = len(rest) + (1 if len(langs) >= 2 else 0)
    met = len(rest & have) + (1 if len(langs) >= 2 and langs & have else 0)
    return met / total if total else 0.0


def _gaps(wanted: set[str], have: set[str]) -> set[str]:
    missing = wanted - have
    langs = wanted & LANGUAGES
    if len(langs) >= 2 and langs & have:
        missing -= LANGUAGES  # one of the listed languages is enough
    return missing


def fit_for(job: Job, resume: Resume) -> Fit:
    have = set(resume.skills)
    must = set(job.must_have)
    nice = set(job.nice_to_have)
    nice_cov = _coverage(nice, have) if nice else None
    if must:
        must_cov = _coverage(must, have)
    else:
        # No named skills (big-company postings often ask only for "a programming language"):
        # nothing to miss, so the score rests on the nice-to-haves and years.
        must_cov = nice_cov if nice_cov is not None else NO_SKILLS_COVERAGE
    if nice_cov is None:
        nice_cov = must_cov
    years_note = ""
    years_score = 1.0
    if job.min_years:
        years_score = min(1.0, resume.years_experience / job.min_years) if resume.years_experience else 0.5
        years_note = f"Asks {job.min_years}+ years; resume shows about {resume.years_experience:g}."
    score = round(100 * (0.70 * must_cov + 0.15 * nice_cov + 0.15 * years_score))
    return Fit(resume=resume.name, score=score, verdict=_verdict(score),
               matched=sorted(must & have), gaps=sorted(_gaps(must, have)),
               nice_matched=sorted(nice & have), years_note=years_note)


def score_job(db: Session, job: Job) -> dict:
    resumes = list(db.scalars(select(Resume).order_by(Resume.name)))
    fits = [fit_for(job, r) for r in resumes]
    skills_all = set(job.must_have) | set(job.nice_to_have)
    frontend = sum(1 for s in skills_all if sk.category(s) == "frontend")
    frontend_share = frontend / len(skills_all) if skills_all else 0.0

    best = None
    if fits:
        top = max(f.score for f in fits)
        tied = [f for f in fits if f.score >= top - 3]
        prefer = "full" if frontend_share >= 0.25 else "back"
        best = next((f for f in tied if prefer in f.resume.lower()), max(tied, key=lambda f: f.score))
    return {
        "fits": [asdict(f) for f in fits],
        "recommended_resume": best.resume if best else None,
        "frontend_share": round(frontend_share, 2),
    }
