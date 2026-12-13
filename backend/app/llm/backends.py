"""Interchangeable model backends.

All three take the same request and return the same result, so the rest of the
app (budget guard, caching, logging) does not care where tokens come from.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from app.llm.pricing import estimate_tokens


class LLMError(RuntimeError):
    pass


@dataclass
class LLMRequest:
    feature: str
    tier: str
    model: str
    system: str  # stable text, sent as a cached prefix
    prompt: str  # per-request text
    max_tokens: int
    schema: dict | None = None
    history: list[dict] = field(default_factory=list)
    effort: str | None = None


@dataclass
class LLMResult:
    text: str
    data: Any
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class Backend(Protocol):
    name: str

    def complete(self, req: LLMRequest) -> LLMResult: ...


def _parse(text: str, schema: dict | None) -> Any:
    if schema is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"model returned invalid JSON: {e}") from e


class AnthropicBackend:
    """Claude API via the official SDK, billed to an API key."""

    name = "api"

    def __init__(self, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client

    def complete(self, req: LLMRequest) -> LLMResult:
        params: dict[str, Any] = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            # The system prompt never changes between requests of a feature, so it is
            # marked as a cache breakpoint. Repeat reads bill at a fraction of input price.
            "system": [{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [*req.history, {"role": "user", "content": req.prompt}],
        }
        output_config: dict[str, Any] = {}
        if req.effort:
            output_config["effort"] = req.effort
        if req.schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.schema}
        if output_config:
            params["output_config"] = output_config

        if "haiku" in req.model:
            # Routine extraction and classification need no reasoning tokens.
            params["thinking"] = {"type": "disabled"}
            response = self.client.messages.create(**params)
        else:
            # On a policy decline the API retries on a fallback model inside the same call.
            response = self.client.beta.messages.create(
                **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
            )

        if response.stop_reason == "refusal":
            raise LLMError("the model declined this request")
        if response.stop_reason == "max_tokens" and req.schema is not None:
            raise LLMError("output hit the token cap before the JSON was complete")

        text = "".join(b.text for b in response.content if b.type == "text")
        u = response.usage
        return LLMResult(
            text=text,
            data=_parse(text, req.schema),
            model=response.model,
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )


class ClaudeCLIBackend:
    """The local `claude` CLI in print mode, signed in with a Claude plan.

    Usage draws from the plan's limits instead of an API key. Only works where the
    CLI is installed and logged in (your own machine), not inside the Docker image.
    """

    name = "cli"
    ALIASES = {"claude-haiku-5-5": "haiku", "claude-sonnet-5-5": "sonnet", "claude-opus-5-5": "opus"}

    def __init__(self, binary: str = "claude", timeout: int = 180):
        self.binary = shutil.which(binary) or binary
        self.timeout = timeout

    def complete(self, req: LLMRequest) -> LLMResult:
        prompt = req.prompt
        if req.history:
            past = "\n".join(f"{m['role'].upper()}: {m['content']}" for m in req.history)
            prompt = f"Conversation so far:\n{past}\n\nUSER: {req.prompt}"
        cmd = [
            self.binary, "-p", prompt,
            "--output-format", "json",
            "--model", self.ALIASES.get(req.model, req.model),
            "--system-prompt", req.system,
            "--tools", "",
            "--no-session-persistence",
        ]
        if req.schema is not None:
            cmd += ["--json-schema", json.dumps(req.schema)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LLMError(f"claude CLI failed: {e}") from e
        if proc.returncode != 0:
            raise LLMError(f"claude CLI exited {proc.returncode}: {proc.stderr.strip()[:300]}")
        out = json.loads(proc.stdout)
        if out.get("is_error"):
            raise LLMError(f"claude CLI error: {out.get('result')}")

        text = out.get("result") or ""
        data = out.get("structured_output")
        if req.schema is not None and data is None:
            data = _parse(text, req.schema)
        u = out.get("usage") or {}
        return LLMResult(
            text=text if req.schema is None else json.dumps(data),
            data=data,
            model=req.model,
            input_tokens=u.get("input_tokens", 0),
            output_tokens=u.get("output_tokens", 0),
            cache_read_tokens=u.get("cache_read_input_tokens", 0),
            cache_write_tokens=u.get("cache_creation_input_tokens", 0),
        )


def _from_schema(schema: dict) -> Any:
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: _from_schema(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return []
    if t == "boolean":
        return True
    if t in ("integer", "number"):
        return 0
    return ""


class FakeBackend:
    """Offline backend for tests and demos.

    Returns schema-shaped placeholders unless a responder is registered for the
    feature. Token counts are estimated from text length, and a repeated system
    prompt is reported as a cache read, so the dashboard behaves like the real thing.
    """

    name = "fake"

    def __init__(self):
        self.responders: dict[str, Callable[[LLMRequest], Any]] = {}
        self.calls: list[LLMRequest] = []
        self._seen_systems: set[str] = set()

    def complete(self, req: LLMRequest) -> LLMResult:
        self.calls.append(req)
        responder = self.responders.get(req.feature)
        if responder is not None:
            out = responder(req)
        elif req.schema is not None:
            out = _from_schema(req.schema)
        else:
            out = "This is an offline demo reply. Set LLM_BACKEND=api to get real answers."
        text = out if isinstance(out, str) else json.dumps(out)

        sys_tokens = estimate_tokens(req.system)
        cached = req.system in self._seen_systems and sys_tokens >= 512
        self._seen_systems.add(req.system)
        hist = sum(estimate_tokens(m["content"]) for m in req.history)
        return LLMResult(
            text=text,
            data=out if req.schema is not None else None,
            model=req.model,
            input_tokens=estimate_tokens(req.prompt) + hist + (0 if cached else sys_tokens),
            cache_read_tokens=sys_tokens if cached else 0,
            output_tokens=min(estimate_tokens(text), req.max_tokens),
        )
