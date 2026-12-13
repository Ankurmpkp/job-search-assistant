"""Tsenta as the apply service: OAuth connect, then call its MCP tools from the app.

Tsenta exposes a remote MCP server (Streamable HTTP) behind standard OAuth 2.1:
discovery -> dynamic client registration -> authorization code with PKCE -> refresh tokens.
The user connects once from the web app; tokens are stored encrypted in the database.

Applications created here still wait for the user's approval on Tsenta before anything is
sent. This module never approves; it returns Tsenta's approval link.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Integration

NAME = "tsenta"
STATE_TTL = 600  # seconds a connect link stays valid
CLIENT_NAME = "Job Search Assistant"


class TsentaError(RuntimeError):
    pass


class NotConnected(TsentaError):
    pass


# ---- encrypted storage ----------------------------------------------------

def _fernet() -> Fernet:
    s = get_settings()
    seed = s.secret_key or s.api_token or s.mcp_token or "local-dev-only"
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()))


def _load(db: Session) -> dict:
    row = db.get(Integration, NAME)
    if row is None or not row.secret:
        return {}
    try:
        return json.loads(_fernet().decrypt(row.secret.encode()))
    except (InvalidToken, ValueError):
        return {}  # key changed: treat as not connected


def _save(db: Session, data: dict) -> None:
    row = db.get(Integration, NAME) or Integration(name=NAME)
    row.secret = _fernet().encrypt(json.dumps(data).encode()).decode()
    db.merge(row)
    db.commit()


def status(db: Session) -> dict:
    d = _load(db)
    return {"connected": bool(d.get("refresh_token") or d.get("access_token")), "connected_at": d.get("connected_at")}


def disconnect(db: Session) -> None:
    d = _load(db)
    meta = d.get("meta") or {}
    if d.get("refresh_token") and meta.get("revocation_endpoint"):
        try:
            httpx.post(meta["revocation_endpoint"], data={"token": d["refresh_token"], "client_id": d.get("client_id", "")},
                       timeout=10)
        except httpx.HTTPError:
            pass
    _save(db, {})


# ---- OAuth ------------------------------------------------------------------

def _http() -> httpx.Client:
    return httpx.Client(timeout=15, headers={"Accept": "application/json"})


def discover(http: httpx.Client | None = None) -> dict:
    """Protected-resource metadata -> authorization server metadata."""
    http = http or _http()
    mcp_url = get_settings().tsenta_mcp_url
    u = urlparse(mcp_url)
    prm_url = f"{u.scheme}://{u.netloc}/.well-known/oauth-protected-resource{u.path}"
    r = http.get(prm_url)
    if r.status_code == 404:
        r = http.get(f"{u.scheme}://{u.netloc}/.well-known/oauth-protected-resource")
    r.raise_for_status()
    prm = r.json()
    issuer = (prm.get("authorization_servers") or [f"{u.scheme}://{u.netloc}"])[0].rstrip("/")
    meta = http.get(f"{issuer}/.well-known/oauth-authorization-server").raise_for_status().json()
    meta["resource"] = prm.get("resource") or mcp_url
    meta["scopes"] = prm.get("scopes_supported") or []
    return meta


def start_connect(db: Session, redirect_uri: str, http: httpx.Client | None = None) -> str:
    """Register this app with Tsenta if needed and return the URL to send the user to."""
    http = http or _http()
    d = _load(db)
    meta = discover(http)
    if d.get("client_id") and d.get("redirect_uri") == redirect_uri and d.get("issuer") == meta.get("issuer"):
        client_id = d["client_id"]
    else:
        reg = http.post(meta["registration_endpoint"], json={
            "client_name": CLIENT_NAME, "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        })
        if reg.status_code >= 400:
            raise TsentaError(f"Tsenta refused client registration (HTTP {reg.status_code})")
        client_id = reg.json()["client_id"]

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    pending = {k: v for k, v in (d.get("pending") or {}).items() if now - v["t"] < STATE_TTL}
    pending[state] = {"verifier": verifier, "t": now}
    d.update(client_id=client_id, redirect_uri=redirect_uri, issuer=meta.get("issuer"), meta=meta, pending=pending)
    _save(db, d)

    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256", "resource": meta["resource"]}
    if meta["scopes"]:
        params["scope"] = " ".join(meta["scopes"])
    return f"{meta['authorization_endpoint']}?{urlencode(params)}"


def _store_tokens(d: dict, tok: dict) -> None:
    d["access_token"] = tok["access_token"]
    if tok.get("refresh_token"):
        d["refresh_token"] = tok["refresh_token"]
    d["expires_at"] = time.time() + int(tok.get("expires_in") or 3600)


def finish_connect(db: Session, code: str, state: str, http: httpx.Client | None = None) -> None:
    http = http or _http()
    d = _load(db)
    p = (d.get("pending") or {}).pop(state, None)
    if p is None or time.time() - p["t"] > STATE_TTL:
        raise TsentaError("this connect link expired or was already used; start again")
    meta = d["meta"]
    r = http.post(meta["token_endpoint"], data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": d["redirect_uri"],
        "client_id": d["client_id"], "code_verifier": p["verifier"], "resource": meta["resource"],
    })
    if r.status_code >= 400:
        raise TsentaError(f"Tsenta did not accept the authorization (HTTP {r.status_code})")
    _store_tokens(d, r.json())
    d["connected_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _save(db, d)


def _access_token(db: Session, force_refresh: bool = False, http: httpx.Client | None = None) -> str:
    d = _load(db)
    if not d.get("access_token"):
        raise NotConnected("Tsenta is not connected; connect it on the Settings page")
    if force_refresh or time.time() > d.get("expires_at", 0) - 60:
        if not d.get("refresh_token"):
            raise NotConnected("Tsenta session expired; connect it again on the Settings page")
        http = http or _http()
        meta = d["meta"]
        r = http.post(meta["token_endpoint"], data={"grant_type": "refresh_token", "refresh_token": d["refresh_token"],
                                                     "client_id": d["client_id"], "resource": meta["resource"]})
        if r.status_code >= 400:
            raise NotConnected("Tsenta session expired; connect it again on the Settings page")
        _store_tokens(d, r.json())
        _save(db, d)
    return d["access_token"]


# ---- tool calls ---------------------------------------------------------------

def _unwrap(result) -> Any:
    if getattr(result, "is_error", False):
        text = " ".join(getattr(c, "text", "") for c in result.content)
        raise TsentaError(text.strip() or "Tsenta returned an error")
    data = result.structured_content
    if data is None:
        text = "".join(getattr(c, "text", "") for c in result.content)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return text
    if isinstance(data, dict) and "result" in data and set(data) <= {"result", "tool"}:
        return data["result"]
    return data


async def _call_async(url: str, token: str, tool: str, args: dict) -> Any:
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            return _unwrap(await c.call_tool(tool, args))


def _run(coro):
    """asyncio.run, or in a worker thread when already inside an event loop (e.g. an MCP tool)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, coro).result()


def call(db: Session, tool: str, args: dict | None = None) -> Any:
    """Call one Tsenta tool. Refreshes the token once on an auth failure."""
    url = get_settings().tsenta_mcp_url
    token = _access_token(db)
    try:
        return _run(_call_async(url, token, tool, args or {}))
    except TsentaError:
        raise
    except Exception as e:  # noqa: BLE001 - transport errors come wrapped in several types
        if "401" in str(e) or "nauthorized" in str(e):
            token = _access_token(db, force_refresh=True)
            return _run(_call_async(url, token, tool, args or {}))
        raise TsentaError(f"could not reach Tsenta: {e}") from e


# ---- apply flow -----------------------------------------------------------------

def _find(obj: Any, *keys: str) -> Any:
    """First value for any of `keys`, searching nested dicts and lists."""
    if isinstance(obj, dict):
        for k in keys:
            if obj.get(k) not in (None, ""):
                return obj[k]
        for v in obj.values():
            hit = _find(v, *keys)
            if hit not in (None, ""):
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _find(v, *keys)
            if hit not in (None, ""):
                return hit
    return None


@dataclass
class ApplyResult:
    application_id: str | None
    approval_url: str | None
    status: str
    message: str
    profile_name: str


def pick_profile(profiles: list[dict], resume_variant: str | None) -> dict:
    if not profiles:
        raise TsentaError("no resume profiles in Tsenta; add one there first")
    want = (resume_variant or "").lower()
    for p in profiles:
        if want and want in (p.get("name") or "").lower():
            return p
    return next((p for p in profiles if p.get("isDefault")), profiles[0])


def apply(db: Session, *, job_url: str, pdf: bytes, resume_variant: str | None, cover_letter: str | None) -> ApplyResult:
    profiles = call(db, "list-resume-profiles")
    prof = pick_profile(profiles if isinstance(profiles, list) else [], resume_variant)
    full = call(db, "get-resume-profile", {"resumeProfileId": prof["id"]})
    profile = full.get("data") if isinstance(full, dict) and isinstance(full.get("data"), dict) else full
    if not isinstance(profile, dict):
        raise TsentaError("could not read the Tsenta resume profile")

    up = call(db, "upload-custom-resume", {"fileBase64": base64.b64encode(pdf).decode()})
    upload_id = _find(up, "uploadId")
    if not upload_id:
        raise TsentaError("Tsenta did not return an upload id for the PDF")
    call(db, "check-custom-resume", {"uploadId": upload_id})

    args: dict[str, Any] = {"url": job_url, "uploadId": upload_id, "profile": profile}
    if cover_letter:
        args["coverLetter"] = {"text": cover_letter}
    res = call(db, "apply-with-custom-resume", args)
    first = (_find(res, "results") or [res])[0] if isinstance(_find(res, "results"), list) else res
    if isinstance(first, dict) and first.get("success") is False:
        raise TsentaError(str(first.get("error") or first.get("message") or "Tsenta could not create the application"))
    return ApplyResult(
        application_id=_find(first, "applicationId") or (first.get("id") if isinstance(first, dict) else None),
        approval_url=_find(first, "approvalUrl") or _find(res, "approvalUrl"),
        status=str(_find(first, "statusLabel", "status") or "waiting for your approval"),
        message=str(_find(res, "summary") or ""),
        profile_name=prof.get("name", ""),
    )


def application_status(db: Session, application_id: str) -> dict:
    d = call(db, "get-application-status", {"applicationId": application_id})
    return {
        "status": _find(d, "status") or "",
        "label": _find(d, "statusLabel") or "",
        "needs_action": bool(_find(d, "needsAction")),
        "terminal": bool(_find(d, "isTerminal")),
        "message": _find(d, "statusMessage") or "",
        "approval_url": _find(d, "approvalUrl"),
    }


SENT_STATUSES = {"COMPLETED", "SUBMITTED", "APPLIED", "SENT"}


def is_sent(st: dict) -> bool:
    label = (st.get("label") or "").lower()
    return str(st.get("status", "")).upper() in SENT_STATUSES or "submitted" in label or label.startswith("applied")


def is_failed(st: dict) -> bool:
    return st.get("terminal") and not is_sent(st)
