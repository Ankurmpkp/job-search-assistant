"""Parse a plain-text or Markdown resume into sections and bullets, deterministically."""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Resume, ResumeBullet
from app.services.skills import extract_skills

_BULLET = re.compile(r"^\s*(?:[-*•▪◦]|\d+[.)])\s+(.*\S)\s*$")
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+(.+?)|([A-Z][A-Z &/]{2,40}))\s*:?\s*$")
_YEAR_RANGE = re.compile(
    r"((?:19|20)\d{2})\s*(?:-|–|—|to)\s*(?:[A-Za-z]{3,9}\.?\s+)?((?:19|20)\d{2}|present|current|now)", re.IGNORECASE
)


@dataclass
class ParsedBullet:
    section: str
    text: str
    skills: list[str]


def parse_bullets(text: str) -> list[ParsedBullet]:
    section = "General"
    out: list[ParsedBullet] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        b = _BULLET.match(line)
        if b:
            body = b.group(1)
            out.append(ParsedBullet(section=section, text=body, skills=extract_skills(body)))
            continue
        h = _HEADING.match(line)
        if h:
            section = (h.group(1) or h.group(2)).strip()[:128]
        elif len(line.strip()) < 120:
            # Short non-bullet lines (job titles, company lines) refine the section label.
            if _YEAR_RANGE.search(line) or "|" in line:
                section = line.strip().lstrip("#").strip()[:128]
    return out


_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DATED_RANGE = re.compile(
    r"(?:([A-Za-z]{3,9})\.?\s+)?((?:19|20)\d{2})\s*(?:-|–|—|to)\s*"
    r"(?:([A-Za-z]{3,9})\.?\s+)?((?:19|20)\d{2}|present|current|now)",
    re.IGNORECASE,
)
_EDU = re.compile(r"\b(education|degree|university|college|b\.?s\.?|m\.?s\.?|bachelor|master|ph\.?d|gpa|cgpa)\b", re.I)


def _month(word: str | None, default: int) -> int:
    return _MONTHS.get((word or "")[:3].lower(), default)


def years_from_text(text: str, this_year: int = 2026, this_month: int = 12) -> float:
    """Work experience in years: union of dated ranges, skipping the education section."""
    spans: list[tuple[int, int]] = []
    in_edu = False
    for line in text.splitlines():
        h = _HEADING.match(line)
        if h and not _BULLET.match(line):
            in_edu = bool(re.search(r"education", (h.group(1) or h.group(2) or ""), re.I))
        if in_edu or _EDU.search(line):
            continue
        for m in _DATED_RANGE.finditer(line):
            sy, end_raw = int(m.group(2)), m.group(4).lower()
            start = sy * 12 + _month(m.group(1), 1) - 1
            if end_raw.isdigit():
                end = int(end_raw) * 12 + _month(m.group(3), 12) - 1
            else:
                end = this_year * 12 + this_month - 1
            if start <= end:
                spans.append((start, end + 1))
    spans.sort()
    total, cur_s, cur_e = 0, None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return round(total / 12, 1)


def upsert_resume(db: Session, name: str, text: str) -> Resume:
    resume = db.scalar(select(Resume).where(Resume.name == name))
    if resume is None:
        resume = Resume(name=name, text=text)
        db.add(resume)
    resume.text = text
    resume.skills = extract_skills(text)
    resume.years_experience = years_from_text(text)
    resume.bullets.clear()
    db.flush()
    for i, b in enumerate(parse_bullets(text)):
        resume.bullets.append(ResumeBullet(position=i, section=b.section, text=b.text, skills=b.skills))
    db.commit()
    db.refresh(resume)
    return resume
