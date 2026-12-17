"""Rules that drop postings before any model call: title, level, years required, clearance."""

from __future__ import annotations

import re

from app.services.prep.sources import Posting

# Titles that are never a fit (management, research, hardware and other non-target tracks).
TITLE_DROP = re.compile(
    r"\b(manager|director|head of|vp\b|vice president|program manager|project manager|product manager|intern(ship)?|"
    r"scientist|researcher|research engineer|architect|staff|principal|partner|distinguished|fellow|designer|"
    r"firmware|embedded|hardware|hw\b|silicon|asic|fpga|kernel|driver|rf\b|bmc|swift|objective-c|ios|macos|"
    r"sap\b|hana|clearance|top secret|ts/sci|ctj|sales|recruit|account|technician|analyst|"
    r"mechanical|electrical|physical design|verification|validation engineer|test engineer|sdet)\b", re.I)
# A software role says so in its title. "Engineer" alone also matches manufacturing, packaging and
# hardware roles, which Apple's keyword search returns for "software engineer".
TITLE_KEEP = re.compile(
    r"\b(software|sde|swe|developer|programmer|full[- ]?stack|back[- ]?end|front[- ]?end|site reliability|sre|"
    r"devops|web engineer|platform engineer|cloud engineer|infrastructure engineer)\b", re.I)

CLEARANCE = re.compile(
    r"(security clearance|clearance is required|active (secret|ts)|top secret|ts/sci|polygraph|"
    r"u\.?s\.? citizen(ship)? (is )?required|must be a u\.?s\.? citizen|\bitar\b|export control|"
    r"\bear\b.{0,40}(restrict|requir)|\bu\.?s\.? persons?\b)", re.I)  # \b: "itar" is inside "military"

HARD_SKILL = re.compile(r"(swift|objective-c|verilog|vhdl|firmware|device driver|kernel development)", re.I)

YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:or more\s+)?(?:\+\s*)?years?", re.I)
PHD = re.compile(r"\b(ph\.?\s?d|doctorate|doctoral)\b", re.I)

# Levels outside 2.5-6 years of experience.
LEVEL_DROP = {"IC2", "IC5", "IC6", "IC7", "ICT2", "ICT5", "ICT6"}


def years_required(required: str) -> int | None:
    """Minimum years the posting asks for, read the way a recruiter would.

    Each line (or bullet) is one requirement; alternatives inside a line ("4+ years, OR a master's and
    3+ years") take the smallest, except alternatives that need a PhD, which the candidate doesn't have.
    Across lines the largest requirement wins.
    """
    worst = None
    for line in re.split(r"\n|•|;", required or ""):
        options = []
        for clause in re.split(r"\bor\b", line, flags=re.I):
            if PHD.search(clause):
                continue
            nums = [int(n) for n in YEARS.findall(clause) if 0 < int(n) <= 20]
            if nums:
                options.append(max(nums))
        if options:
            need = min(options)
            worst = need if worst is None else max(worst, need)
    return worst


def title_reason(p: Posting) -> str | None:
    if not p.us:
        return "outside the US"
    if not TITLE_KEEP.search(p.title or ""):
        return "not a software engineering title"
    m = TITLE_DROP.search(p.title or "")
    if m:
        return f"title: {m.group(0).lower()}"
    return None


def detail_reason(p: Posting, max_years: int) -> str | None:
    if not p.us:
        return "outside the US"
    level = p.meta.get("level")
    if level in LEVEL_DROP:
        return f"level {level}"
    req = p.required or p.text
    yrs = years_required(req)
    if yrs is not None and yrs > max_years:
        return f"asks {yrs}+ years"
    m = CLEARANCE.search(p.text)
    if m:
        return f"requires {m.group(0).lower()}"
    m = HARD_SKILL.search(req)
    if m:
        return f"hard requirement: {m.group(0).lower()}"
    return None
