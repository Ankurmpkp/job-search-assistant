"""The single entry point for model calls.

Every call goes through four cost controls, in order:
1. result cache   - an identical request is answered from the database for free
2. model routing  - "cheap" tasks use the small model, "smart" tasks the larger one
3. budget guard   - near the daily cap smart work is downgraded; at the cap calls stop
4. usage log      - tokens and dollars are recorded per call for the dashboard
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.llm import pricing
from app.llm.backends import (
    AnthropicBackend,
    Backend,
    ClaudeCLIBackend,
    FakeBackend,
    LLMError,
    LLMRequest,
)
from app.models import LLMCache, LLMCall

__all__ = ["LLM", "LLMError", "BudgetExceeded", "Completion", "get_llm", "spend_today"]


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Completion:
    data: Any
    text: str
    model: str
    cost_usd: float
    cache_hit: bool
    downgraded: bool


def start_of_today_utc() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def spend_today(db: Session) -> float:
    total = db.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0)).where(LLMCall.created_at >= start_of_today_utc()))
    return float(total or 0.0)


class LLM:
    def __init__(self, backend: Backend, settings: Settings | None = None):
        self.backend = backend
        self.settings = settings or get_settings()

    def _model_for(self, tier: str, spent: float) -> tuple[str, bool]:
        s = self.settings
        if tier == "cheap":
            return s.cheap_model, False
        if spent >= s.daily_budget_usd * s.soft_limit_ratio:
            return s.cheap_model, True
        return s.smart_model, False

    @staticmethod
    def _cache_key(feature: str, tier: str, system: str, prompt: str, schema: dict | None, history: list[dict]) -> str:
        blob = json.dumps([feature, tier, system, prompt, schema, history], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def complete(
        self,
        db: Session,
        *,
        feature: str,
        tier: str,
        system: str,
        prompt: str,
        max_tokens: int,
        schema: dict | None = None,
        history: list[dict] | None = None,
        use_cache: bool = True,
    ) -> Completion:
        history = history or []
        key = self._cache_key(feature, tier, system, prompt, schema, history)

        if use_cache:
            hit = db.get(LLMCache, key)
            if hit is not None:
                db.add(LLMCall(feature=feature, tier=tier, model=hit.output.get("model", ""), backend=self.backend.name,
                               result_cache_hit=True, uncached_cost_usd=hit.output.get("cost", 0.0)))
                db.commit()
                return Completion(hit.output["data"], hit.output["text"], hit.output.get("model", ""), 0.0, True, False)

        spent = spend_today(db)
        model, downgraded = self._model_for(tier, spent)

        # Pre-flight: worst case of this call must fit in what is left today.
        in_tokens = pricing.estimate_tokens(system + prompt + "".join(m["content"] for m in history))
        worst = pricing.cost(model, in_tokens, max_tokens)
        if spent + worst > self.settings.daily_budget_usd:
            raise BudgetExceeded(
                f"daily budget ${self.settings.daily_budget_usd:.2f} reached (spent ${spent:.4f}); try again tomorrow or raise DAILY_BUDGET_USD"
            )

        effort = self.settings.smart_effort if tier == "smart" and not downgraded else "low"
        req = LLMRequest(feature=feature, tier=tier, model=model, system=system, prompt=prompt,
                         max_tokens=max_tokens, schema=schema, history=history, effort=effort)
        t0 = time.perf_counter()
        res = self.backend.complete(req)
        latency = int((time.perf_counter() - t0) * 1000)

        c = pricing.cost(res.model, res.input_tokens, res.output_tokens, res.cache_read_tokens, res.cache_write_tokens)
        uc = pricing.uncached_cost(res.model, res.input_tokens, res.output_tokens, res.cache_read_tokens, res.cache_write_tokens)
        db.add(LLMCall(
            feature=feature, tier=tier, model=res.model, backend=self.backend.name,
            input_tokens=res.input_tokens, output_tokens=res.output_tokens,
            cache_read_tokens=res.cache_read_tokens, cache_write_tokens=res.cache_write_tokens,
            cost_usd=c, uncached_cost_usd=uc, downgraded=downgraded, latency_ms=latency,
        ))
        if use_cache:
            db.merge(LLMCache(key=key, output={"data": res.data, "text": res.text, "model": res.model, "cost": uc}))
        db.commit()
        return Completion(res.data, res.text, res.model, c, False, downgraded)


_llm: LLM | None = None


def build_backend(name: str) -> Backend:
    if name == "api":
        return AnthropicBackend()
    if name == "cli":
        return ClaudeCLIBackend()
    if name == "fake":
        return FakeBackend()
    raise ValueError(f"unknown LLM_BACKEND {name!r}; use api, cli or fake")


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = LLM(build_backend(get_settings().llm_backend))
    return _llm
