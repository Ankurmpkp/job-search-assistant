from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./jobassist.db"

    # Which LLM backend serves requests:
    #   api  - Anthropic API key (ANTHROPIC_API_KEY)
    #   cli  - the local `claude` CLI, signed in with a Claude plan
    #   fake - deterministic offline responses (tests, demos)
    llm_backend: str = "fake"

    # Model per tier. "cheap" does routine work, "smart" writes.
    cheap_model: str = "claude-haiku-5-5"
    smart_model: str = "claude-sonnet-5-5"
    smart_effort: str = "low"

    # Daily spend guard, in USD.
    daily_budget_usd: float = 0.25
    # Above this share of the budget, "smart" work is downgraded to the cheap model.
    soft_limit_ratio: float = 0.8

    # Output caps per task (tokens).
    max_tokens_extract: int = 700
    max_tokens_classify: int = 60
    max_tokens_tailor: int = 1200
    max_tokens_cover_letter: int = 700
    max_tokens_chat: int = 500

    chat_history_turns: int = 6
    cors_origins: str = "http://localhost:4200,http://localhost:8080"


@lru_cache
def get_settings() -> Settings:
    return Settings()
