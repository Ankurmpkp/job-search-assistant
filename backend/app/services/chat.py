"""Job-only assistant chat.

Three layers, cheapest first:
1. Commands answered by code ("what's due", "pipeline status"): no model call.
2. Topic gate: keyword rules decide clear cases for free; only unclear messages
   go to a tiny small-model classification (about 60 output tokens, cached).
3. Answer with the small model, given a compact pipeline snapshot and resume skills,
   plus only the last few turns of history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm import LLM
from app.models import Resume
from app.services import tracker

JOB_TERMS = re.compile(
    r"\b(job|jobs|role|roles|position|resume|cv|cover letter|interview\w*|recruiter|hiring|hire|apply|applied|"
    r"application\w*|offer|salary|compensation|negotiat\w*|linkedin|portfolio|career|follow[- ]?up|"
    r"referral|networking|onboarding|notice period|employer|company|companies|star stor\w*|behavioral|"
    r"system design|leetcode|coding challenge|take[- ]home|ats|skills?|pipeline|rejected|rejection|"
    r"backend|frontend|full[- ]?stack|engineer\w*|developer)\b",
    re.IGNORECASE,
)
OFF_TOPIC = re.compile(
    r"\b(recipe|cook\w*|weather|movie|movies|song|lyrics|poem|joke|horoscope|sports?|football|cricket|"
    r"game of thrones|dating|girlfriend|boyfriend|vacation|travel plan|homework|stock tip|crypto price|"
    r"medical|diagnos\w*|celebrity)\b",
    re.IGNORECASE,
)

REFUSAL = (
    "I only help with your job search: postings, resumes, applications, interviews and offers. "
    "Try asking about one of those."
)

GATE_SYSTEM = """Decide if a message to a job-search assistant is about the user's job search or career
(jobs, applications, resumes, interviews, offers, salary, networking, skills for a role).
Return on_topic true or false."""
GATE_SCHEMA = {
    "type": "object",
    "properties": {"on_topic": {"type": "boolean"}},
    "required": ["on_topic"],
    "additionalProperties": False,
}

CHAT_SYSTEM = """You are a job-search assistant for one person. You only discuss their job search:
postings, resumes, applications, interviews, offers, salary and career moves. Politely decline anything else.
Be brief and concrete: at most 6 sentences or 6 bullets. Use the pipeline and skills given; do not invent
applications or experience. Never use em dashes."""


@dataclass
class ChatReply:
    reply: str
    route: str  # command | refused | model
    gate: str  # rules | model | none
    cost_usd: float = 0.0
    model: str | None = None
    suggestions: list[str] = field(default_factory=list)


def gate_rules(message: str) -> bool | None:
    """True on-topic, False off-topic, None unclear."""
    job = bool(JOB_TERMS.search(message))
    off = bool(OFF_TOPIC.search(message))
    if job:
        return True
    if off:
        return False
    return None


def _command(db: Session, message: str, today: date) -> str | None:
    m = message.lower().strip()
    if re.search(r"\b(what'?s|what is|anything|show)\b.*\b(due|overdue)\b|\bfollow[- ]?ups?\b.*\b(due|today|pending)\b|^due\??$", m):
        items = tracker.due(db, today)
        if not items:
            return "Nothing is due. You're caught up."
        lines = [f"- {a.company}, {a.role} ({a.stage}), due {a.follow_up_on.isoformat()}" for a in items]
        return "Follow-ups due:\n" + "\n".join(lines)
    if re.search(r"\b(pipeline|status|summary)\b", m) and len(m.split()) <= 6:
        return tracker.snapshot(db, today)
    return None


def chat(db: Session, llm: LLM, message: str, history: list[dict] | None = None, today: date | None = None) -> ChatReply:
    s = get_settings()
    today = today or date.today()
    history = (history or [])[-s.chat_history_turns:]

    answer = _command(db, message, today)
    if answer is not None:
        return ChatReply(reply=answer, route="command", gate="none")

    verdict = gate_rules(message)
    gate = "rules"
    cost = 0.0
    if verdict is None:
        gate = "model"
        out = llm.complete(db, feature="gate", tier="cheap", system=GATE_SYSTEM, prompt=message[:1000],
                           max_tokens=s.max_tokens_classify, schema=GATE_SCHEMA)
        cost += out.cost_usd
        verdict = bool((out.data or {}).get("on_topic", False))
    if not verdict:
        return ChatReply(reply=REFUSAL, route="refused", gate=gate, cost_usd=cost)

    skills = sorted({sk for r in db.scalars(select(Resume)) for sk in r.skills})
    context = f"{tracker.snapshot(db, today)}\nResume skills: {', '.join(skills) or 'no resume loaded'}\nToday: {today.isoformat()}"
    prompt = f"<context>\n{context}\n</context>\n\n{message}"
    out = llm.complete(db, feature="chat", tier="cheap", system=CHAT_SYSTEM, prompt=prompt,
                       max_tokens=s.max_tokens_chat, history=history)
    return ChatReply(reply=out.text.strip(), route="model", gate=gate, cost_usd=cost + out.cost_usd, model=out.model)
