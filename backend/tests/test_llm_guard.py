import pytest

from app.llm import BudgetExceeded
from app.llm.pricing import cost
from app.models import LLMCall


def _call(llm, db, tier="cheap", prompt="hello", **kw):
    return llm.complete(db, feature="t", tier=tier, system="sys", prompt=prompt, max_tokens=100, **kw)


def test_pricing_math():
    # 1M input + 1M output on Haiku 5.5 = $0.60
    assert cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert cost("claude-sonnet-5-5", 0, 0, cache_read=1_000_000) == pytest.approx(0.10)


def test_routing_by_tier(llm, db, fake):
    _call(llm, db, tier="cheap", prompt="a")
    _call(llm, db, tier="smart", prompt="b")
    assert [c.model for c in fake.calls] == ["claude-haiku-5-5", "claude-sonnet-5-5"]


def test_result_cache_skips_backend(llm, db, fake):
    a = _call(llm, db, prompt="same")
    b = _call(llm, db, prompt="same")
    assert len(fake.calls) == 1
    assert not a.cache_hit and b.cache_hit and b.cost_usd == 0
    rows = db.query(LLMCall).all()
    assert [r.result_cache_hit for r in rows] == [False, True]


def test_soft_limit_downgrades_smart_work(llm, db, fake, settings):
    db.add(LLMCall(feature="x", tier="smart", model="claude-sonnet-5-5", backend="fake", cost_usd=settings.daily_budget_usd * 0.85))
    db.commit()
    out = _call(llm, db, tier="smart", prompt="write")
    assert out.downgraded
    assert fake.calls[-1].model == "claude-haiku-5-5"


def test_hard_cap_blocks(llm, db, fake, settings):
    db.add(LLMCall(feature="x", tier="smart", model="claude-sonnet-5-5", backend="fake", cost_usd=settings.daily_budget_usd))
    db.commit()
    with pytest.raises(BudgetExceeded):
        _call(llm, db, prompt="anything")
    assert fake.calls == []


def test_cache_hit_still_served_when_over_budget(llm, db, fake, settings):
    _call(llm, db, prompt="cached")
    db.add(LLMCall(feature="x", tier="smart", model="m", backend="fake", cost_usd=settings.daily_budget_usd))
    db.commit()
    assert _call(llm, db, prompt="cached").cache_hit
