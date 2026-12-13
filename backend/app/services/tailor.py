"""Tailored resume bullets and cover letters, written by the larger model.

Cost controls specific to this feature:
- The resume and the writing rules form a fixed system prompt, cached across jobs.
- The job is sent as its extracted facts, not the full posting.
- Code picks the most relevant bullets first, so the model rewrites 6, not 30.
- Output is capped JSON. A deterministic check then flags anything the model added
  that is not on the resume (new numbers, new skills).
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM
from app.models import Generation, Job, Resume, ResumeBullet
from app.services.skills import extract_skills

TOP_BULLETS = 6

RULES = """You help one job seeker tailor their resume. Hard rules:
- Use only facts present in the resume below. Never invent employers, numbers, tools, titles or outcomes.
- Keep every number exactly as written in the source bullet. Do not add numbers.
- Plain, specific language. No buzzwords, no em dashes, no first person in bullets.
- If the job asks for something the resume does not show, list it under missing_requirements instead of claiming it."""

BULLETS_SCHEMA = {
    "type": "object",
    "properties": {
        "bullets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"source_id": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["source_id", "text"],
                "additionalProperties": False,
            },
        },
        "skills_to_emphasize": {"type": "array", "items": {"type": "string"}},
        "missing_requirements": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["bullets", "skills_to_emphasize", "missing_requirements"],
    "additionalProperties": False,
}

LETTER_SCHEMA = {
    "type": "object",
    "properties": {"letter": {"type": "string"}},
    "required": ["letter"],
    "additionalProperties": False,
}

_NUM = re.compile(r"\d+(?:[.,]\d+)?%?")


def system_prompt(resume: Resume) -> str:
    return f"{RULES}\n\n<resume name=\"{resume.name}\">\n{resume.text}\n</resume>"


def job_brief(job: Job) -> str:
    lines = [f"Role: {job.title}" + (f" at {job.company}" if job.company else "")]
    if job.seniority:
        lines.append(f"Level: {job.seniority}")
    if job.must_have:
        lines.append("Must have: " + ", ".join(job.must_have))
    if job.nice_to_have:
        lines.append("Nice to have: " + ", ".join(job.nice_to_have))
    if job.summary:
        lines.append("What the role does: " + " ".join(job.summary))
    return "\n".join(lines)


def pick_bullets(job: Job, resume: Resume, k: int = TOP_BULLETS) -> list[ResumeBullet]:
    want = set(job.must_have) | set(job.nice_to_have)
    must = set(job.must_have)

    def score(b: ResumeBullet) -> tuple:
        s = set(b.skills)
        return (len(s & must) * 2 + len(s & want), -b.position)

    ranked = sorted(resume.bullets, key=score, reverse=True)
    return ranked[:k]


def check_bullets(output: dict, sources: dict[int, ResumeBullet], resume: Resume) -> list[str]:
    warnings = []
    resume_skills = set(resume.skills)
    for i, b in enumerate(output.get("bullets", []), start=1):
        src = sources.get(b.get("source_id"))
        if src is None:
            warnings.append(f"Bullet {i} does not point to a real resume bullet; review it closely.")
            continue
        new_nums = set(_NUM.findall(b["text"])) - set(_NUM.findall(src.text))
        if new_nums:
            warnings.append(f"Bullet {i} has numbers not in the original: {', '.join(sorted(new_nums))}.")
        new_skills = set(extract_skills(b["text"])) - resume_skills
        if new_skills:
            warnings.append(f"Bullet {i} mentions skills not on your resume: {', '.join(sorted(new_skills))}.")
    return warnings


def check_letter(letter: str, resume: Resume) -> list[str]:
    warnings = []
    new_nums = set(_NUM.findall(letter)) - set(_NUM.findall(resume.text))
    if new_nums:
        warnings.append(f"Letter has numbers not on your resume: {', '.join(sorted(new_nums))}.")
    new_skills = set(extract_skills(letter)) - set(resume.skills)
    if new_skills:
        warnings.append(f"Letter mentions skills not on your resume: {', '.join(sorted(new_skills))}.")
    words = len(letter.split())
    if words > 300:
        warnings.append(f"Letter is {words} words; aim for under 250.")
    return warnings


def tailor(db: Session, llm: LLM, job: Job, resume: Resume, kind: str, regenerate: bool = False) -> tuple[Generation, float, bool, bool]:
    """Return (generation, cost_usd, cache_hit, downgraded)."""
    s = get_settings()
    brief = job_brief(job)
    if kind == "bullets":
        chosen = pick_bullets(job, resume)
        listing = "\n".join(f"[{b.id}] {b.text}" for b in chosen)
        prompt = (
            f"{brief}\n\nRewrite these resume bullets for this role. Keep each one to one line, "
            f"lead with the skill the job wants, return one item per source bullet.\n{listing}"
        )
        out = llm.complete(db, feature="tailor", tier="smart", system=system_prompt(resume), prompt=prompt,
                           max_tokens=s.max_tokens_tailor, schema=BULLETS_SCHEMA, use_cache=not regenerate)
        data = out.data or {"bullets": [], "skills_to_emphasize": [], "missing_requirements": []}
        warnings = check_bullets(data, {b.id: b for b in chosen}, resume)
        sources = {b.id: b.text for b in chosen}
        data["bullets"] = [{**b, "original": sources.get(b.get("source_id"), "")} for b in data.get("bullets", [])]
    elif kind == "cover_letter":
        prompt = (
            f"{brief}\n\nWrite a cover letter for this role: 3 short paragraphs, under 250 words, "
            f"no greeting placeholder like [Name]. Pick the two most relevant experiences."
        )
        out = llm.complete(db, feature="cover_letter", tier="smart", system=system_prompt(resume), prompt=prompt,
                           max_tokens=s.max_tokens_cover_letter, schema=LETTER_SCHEMA, use_cache=not regenerate)
        data = out.data or {"letter": ""}
        warnings = check_letter(data.get("letter", ""), resume)
    else:
        raise ValueError("kind must be 'bullets' or 'cover_letter'")

    gen = Generation(job_id=job.id, resume_id=resume.id, kind=kind, output=data, warnings=warnings)
    db.add(gen)
    db.commit()
    db.refresh(gen)
    return gen, out.cost_usd, out.cache_hit, out.downgraded
