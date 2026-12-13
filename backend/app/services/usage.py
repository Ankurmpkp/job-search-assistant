"""Spend reporting for the dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm.client import spend_today, start_of_today_utc
from app.models import LLMCall


def _group(db: Session, col, since: datetime) -> list[dict]:
    q = (
        select(
            col.label("key"),
            func.count().label("calls"),
            func.sum(cast(LLMCall.result_cache_hit, Integer)).label("cache_hits"),
            func.sum(LLMCall.input_tokens).label("input_tokens"),
            func.sum(LLMCall.cache_read_tokens).label("cache_read_tokens"),
            func.sum(LLMCall.output_tokens).label("output_tokens"),
            func.sum(LLMCall.cost_usd).label("cost_usd"),
            func.sum(LLMCall.uncached_cost_usd).label("uncached_cost_usd"),
        )
        .where(LLMCall.created_at >= since)
        .group_by(col)
        .order_by(func.sum(LLMCall.cost_usd).desc())
    )
    return [
        {
            "key": r.key,
            "calls": r.calls,
            "cache_hits": int(r.cache_hits or 0),
            "input_tokens": int(r.input_tokens or 0),
            "cache_read_tokens": int(r.cache_read_tokens or 0),
            "output_tokens": int(r.output_tokens or 0),
            "cost_usd": round(float(r.cost_usd or 0), 6),
            "saved_usd": round(float((r.uncached_cost_usd or 0) - (r.cost_usd or 0)), 6),
        }
        for r in db.execute(q)
    ]


def summary(db: Session, days: int = 7) -> dict:
    s = get_settings()
    since = start_of_today_utc() - timedelta(days=days - 1)
    rows = db.execute(
        select(LLMCall.created_at, LLMCall.cost_usd, LLMCall.uncached_cost_usd).where(LLMCall.created_at >= since)
    ).all()
    per_day: dict[str, dict] = {}
    for i in range(days):
        d = (since + timedelta(days=i)).date().isoformat()
        per_day[d] = {"date": d, "cost_usd": 0.0, "saved_usd": 0.0, "calls": 0}
    for created, cost, uncached in rows:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        d = created.astimezone(timezone.utc).date().isoformat()
        if d in per_day:
            per_day[d]["cost_usd"] += cost or 0
            per_day[d]["saved_usd"] += (uncached or 0) - (cost or 0)
            per_day[d]["calls"] += 1
    for v in per_day.values():
        v["cost_usd"] = round(v["cost_usd"], 6)
        v["saved_usd"] = round(v["saved_usd"], 6)

    today = spend_today(db)
    total = sum(v["cost_usd"] for v in per_day.values())
    saved = sum(v["saved_usd"] for v in per_day.values())
    downgraded = db.scalar(select(func.count()).where(LLMCall.downgraded.is_(True), LLMCall.created_at >= since)) or 0
    return {
        "budget": {
            "daily_usd": s.daily_budget_usd,
            "spent_today_usd": round(today, 6),
            "remaining_today_usd": round(max(0.0, s.daily_budget_usd - today), 6),
            "soft_limit_usd": round(s.daily_budget_usd * s.soft_limit_ratio, 4),
            "mode": "blocked" if today >= s.daily_budget_usd else "economy" if today >= s.daily_budget_usd * s.soft_limit_ratio else "normal",
        },
        "period_days": days,
        "total_usd": round(total, 6),
        "saved_usd": round(saved, 6),
        "downgraded_calls": downgraded,
        "per_day": list(per_day.values()),
        "by_feature": _group(db, LLMCall.feature, since),
        "by_model": _group(db, LLMCall.model, since),
        "backend": s.llm_backend,
        "models": {"cheap": s.cheap_model, "smart": s.smart_model},
    }
