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

    # Application agent: hard caps per run. The daily budget still applies on top.
    agent_max_steps: int = 6
    agent_max_cost_usd: float = 0.05
    max_tokens_agent_step: int = 300
    cors_origins: str = "http://localhost:4200,http://localhost:8080"

    # MCP connector for Claude apps. Disabled unless set. The token is part of the URL
    # (/mcp/<token>/), so use a long random value: python -c "import secrets; print(secrets.token_urlsafe(32))"
    mcp_token: str = ""

    # Protects the REST API (and the web UI that uses it). Required whenever the app is
    # reachable from the internet (tunnel or hosting). Empty = open, for local use only.
    api_token: str = ""

    # Built Angular app to serve from the API (single-container deploys). Unset = API only.
    static_dir: str = ""

    # Public base URL of this app (for OAuth redirects). Empty = taken from the request.
    public_url: str = ""
    # Key for encrypting stored integration tokens. Empty = derived from API_TOKEN / MCP_TOKEN.
    secret_key: str = ""

    # Tsenta (apply service) MCP endpoint, connected with OAuth from the web app.
    tsenta_mcp_url: str = "https://api.autojobs.me/api/v1/mcp"


@lru_cache
def get_settings() -> Settings:
    return Settings()
