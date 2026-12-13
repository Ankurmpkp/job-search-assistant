"""USD per million tokens. Source: Anthropic pricing page, December 2026.

Cache writes use the 5-minute TTL rate (1.25x input). Haiku 5.5 prices apply to
prompts up to 100K tokens; this app never sends prompts near that size.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
}

# Unknown models are priced like the most expensive known one, so the guard errs safe.
FALLBACK = PRICES["claude-opus-5-5"]


def price_for(model: str) -> Price:
    return PRICES.get(model, FALLBACK)


def cost(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    p = price_for(model)
    return (
        input_tokens * p.input
        + output_tokens * p.output
        + cache_read * p.cache_read
        + cache_write * p.cache_write
    ) / 1_000_000


def uncached_cost(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    """Cost of the same request if nothing had been cached."""
    return cost(model, input_tokens + cache_read + cache_write, output_tokens)


def estimate_tokens(text: str) -> int:
    # Rough upper-side estimate (~3.5 chars per token) for the pre-flight budget check.
    return int(len(text) / 3.5) + 1
