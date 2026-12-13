"""Tsenta integration: OAuth connect with PKCE, token refresh, the apply flow and status sync (all mocked)."""

import base64
import hashlib
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.services import agent, tsenta

AS = "https://api.autojobs.me"


def _oauth_mock(seen):
    def handler(req: httpx.Request):
        p = req.url.path
        if p == "/.well-known/oauth-protected-resource/api/v1/mcp":
            return httpx.Response(200, json={"resource": f"{AS}/api/v1/mcp", "authorization_servers": [AS]})
        if p == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"issuer": AS, "authorization_endpoint": f"{AS}/oauth/authorize",
                                             "token_endpoint": f"{AS}/oauth/token", "registration_endpoint": f"{AS}/oauth/register",
                                             "revocation_endpoint": f"{AS}/oauth/revoke"})
        if p == "/oauth/register":
            seen["register"] = json.loads(req.content)
            return httpx.Response(201, json={"client_id": "client-123"})
        if p == "/oauth/token":
            form = parse_qs(req.content.decode())
            seen.setdefault("token", []).append(form)
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_connect_flow_uses_pkce_and_stores_tokens_encrypted(db):
    seen = {}
    http = _oauth_mock(seen)
    url = tsenta.start_connect(db, "https://app.example/api/tsenta/callback", http=http)
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith(f"{AS}/oauth/authorize?")
    assert q["client_id"] == "client-123" and q["code_challenge_method"] == "S256" and q["resource"] == f"{AS}/api/v1/mcp"
    assert seen["register"]["token_endpoint_auth_method"] == "none"

    tsenta.finish_connect(db, "the-code", q["state"], http=http)
    form = seen["token"][0]
    verifier = form["code_verifier"][0]
    expect = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert expect == q["code_challenge"]
    assert tsenta.status(db)["connected"]

    from app.models import Integration
    row = db.get(Integration, "tsenta")
    assert "at-1" not in row.secret and "rt-1" not in row.secret  # encrypted at rest

    with pytest.raises(tsenta.TsentaError, match="expired or was already used"):
        tsenta.finish_connect(db, "the-code", q["state"], http=http)

    # Expired access token -> refresh grant.
    d = tsenta._load(db)
    d["expires_at"] = 0
    tsenta._save(db, d)
    assert tsenta._access_token(db, http=http) == "at-2"
    assert seen["token"][-1]["grant_type"] == ["refresh_token"]


def test_not_connected(db):
    with pytest.raises(tsenta.NotConnected):
        tsenta.call(db, "list-resume-profiles")


def test_unwrap_shapes():
    ok = SimpleNamespace(is_error=False, structured_content=None,
                         content=[SimpleNamespace(text='{"tool":"x","result":[{"id":"a"}]}')])
    assert tsenta._unwrap(ok) == [{"id": "a"}]
    err = SimpleNamespace(is_error=True, structured_content=None, content=[SimpleNamespace(text="out of applications")])
    with pytest.raises(tsenta.TsentaError, match="out of applications"):
        tsenta._unwrap(err)


def test_apply_flow_calls_tools_in_order(db, monkeypatch):
    calls = []

    def fake_call(_db, tool, args=None):
        calls.append((tool, args or {}))
        return {
            "list-resume-profiles": [{"id": "p1", "name": "Backend", "isDefault": True}, {"id": "p2", "name": "Fullstack"}],
            "get-resume-profile": {"id": "p2", "data": {"personalInfo": {"firstName": "A"}}},
            "upload-custom-resume": {"uploadId": "u-9", "byteSize": 10},
            "check-custom-resume": {"ok": True},
            "apply-with-custom-resume": {"results": [{"success": True, "applicationId": "app-77",
                                                      "approvalUrl": "https://tsenta.example/approve/app-77",
                                                      "statusLabel": "Waiting for your approval"}], "summary": "1 queued"},
        }[tool]

    monkeypatch.setattr(tsenta, "call", fake_call)
    r = tsenta.apply(db, job_url="https://jobs.lever.co/x/1", pdf=b"%PDF-1.4 x", resume_variant="fullstack", cover_letter="Hi")
    assert [c[0] for c in calls] == ["list-resume-profiles", "get-resume-profile", "upload-custom-resume",
                                    "check-custom-resume", "apply-with-custom-resume"]
    assert calls[1][1] == {"resumeProfileId": "p2"}
    final = calls[-1][1]
    assert final["uploadId"] == "u-9" and final["profile"] == {"personalInfo": {"firstName": "A"}}
    assert final["coverLetter"] == {"text": "Hi"} and final["url"] == "https://jobs.lever.co/x/1"
    assert (r.application_id, r.approval_url, r.profile_name) == ("app-77", "https://tsenta.example/approve/app-77", "Fullstack")


def test_agent_auto_apply_then_sync_moves_to_applied(client, sample, fake, db, monkeypatch):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    monkeypatch.setattr(tsenta, "status", lambda _db: {"connected": True})
    monkeypatch.setattr(agent.triage, "score_job", lambda _db, job: {
        "fits": [{"resume": "backend", "score": 88, "verdict": "strong", "matched": [], "gaps": [], "nice_matched": [],
                  "years_note": ""}], "recommended_resume": "backend", "frontend_share": 0.0})
    sent = {}

    def fake_apply(_db, **kw):
        sent.update(kw)
        return tsenta.ApplyResult("app-1", "https://tsenta.example/approve/app-1", "Waiting for your approval", "", "Backend")

    monkeypatch.setattr(tsenta, "apply", fake_apply)
    fake.responders["tailor"] = lambda req: {"bullets": [], "skills_to_emphasize": [], "missing_requirements": []}
    steps = iter([{"action": "tailor_bullets", "resume": "backend"}, {"action": "add_to_tracker"},
                  {"action": "apply_via_tsenta", "resume": "backend"}, {"action": "finish", "verdict": "apply", "summary": "Sent."}])
    fake.responders["agent_step"] = lambda req: {"thought": "", "resume": "", "verdict": "", "summary": "", **next(steps)}

    text = "Senior Backend Engineer\nGlobex\n\n" + sample["job_backend"]
    run = client.post("/api/agent/run", json={"text": text, "auto_apply": True}).json()
    assert run["status"] == "done", run
    assert run["steps"][2]["observation"].startswith("refused: no job link")  # pasted text has no URL to apply to

    # With a link on the job, the same run applies.
    from app.models import Application, Job
    job = db.get(Job, run["job_id"])
    job.url = "https://jobs.lever.co/globex/1"
    db.commit()
    steps2 = iter([{"action": "tailor_bullets", "resume": "backend"}, {"action": "apply_via_tsenta", "resume": "backend"},
                   {"action": "finish", "verdict": "apply", "summary": "Sent."}])
    fake.responders["agent_step"] = lambda req: {"thought": "", "resume": "", "verdict": "", "summary": "", **next(steps2)}
    run2 = client.post("/api/agent/run", json={"job_id": job.id, "auto_apply": True}).json()
    assert run2["steps"][1]["observation"].startswith("ok: Tsenta application created"), run2["steps"]
    assert run2["approval_url"] == "https://tsenta.example/approve/app-1"
    assert sent["job_url"] == "https://jobs.lever.co/globex/1" and sent["pdf"][:5] == b"%PDF-"

    assert client.get("/api/applications?source=agent").json()[0]["id"] == run2["application_id"]
    assert client.get("/api/applications?source=manual").json() == []

    # Sync 1: Tsenta submitted it; its tracker row is not there yet.
    monkeypatch.setattr(tsenta, "application_status", lambda _db, _id: {
        "status": "COMPLETED", "label": "Submitted", "needs_action": False, "terminal": True, "message": "", "approval_url": None})
    board = []
    tool_calls = []

    def fake_call(_db, tool, args=None):
        tool_calls.append((tool, args))
        if tool == "list-tracked-applications":
            return {"rows": board}
        if tool == "update-tracked-application":
            return {"id": args["trackedApplicationId"], "status": args["status"]}
        raise AssertionError(tool)

    monkeypatch.setattr(tsenta, "call", fake_call)
    r = client.post("/api/tsenta/sync").json()
    assert r["checked"] == 1 and r["results"][0]["moved_to_applied"]
    db.expire_all()
    app = db.get(Application, run2["application_id"])
    assert app.stage == "applied" and app.external["final"] and "tracked_id" not in app.external

    # Sync 2: the row appears on Tsenta's board as INTERVIEWING -> we link it and move forward (applied -> interview).
    board.append({"id": "tr-5", "applicationId": "app-1", "status": "INTERVIEWING", "companyName": "Globex"})
    r = client.post("/api/tsenta/sync").json()
    db.expire_all()
    app = db.get(Application, run2["application_id"])
    assert app.external["tracked_id"] == "tr-5" and app.stage == "interview", r

    # Push: user marks it rejected here -> Tsenta tracker row updated.
    client.patch(f"/api/applications/{app.id}", json={"stage": "rejected", "note": "no"})
    assert tool_calls[-1] == ("update-tracked-application", {"trackedApplicationId": "tr-5", "status": "REJECTED"})
    # Rejected rows are no longer synced.
    assert client.post("/api/tsenta/sync").json()["checked"] == 0


def test_auto_apply_refused_without_connection(client, sample, fake):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    fake.responders["agent_step"] = lambda req: {"thought": "", "resume": "", "verdict": "", "summary": "",
                                                 "action": "apply_via_tsenta"}
    run = client.post("/api/agent/run", json={"text": sample["job_backend"], "auto_apply": True}).json()
    assert run["steps"][0]["observation"] == "refused: auto-apply is off for this run"


def test_callback_is_open_but_state_checked(client):
    r = client.get("/api/tsenta/callback?code=x&state=bogus", follow_redirects=False)
    assert r.status_code in (302, 307) and "tsenta=error" in r.headers["location"]


def test_follow_moves_only_forward_through_allowed_stages(db):
    from app.services import tracker, tsenta_sync
    a = tracker.create(db, company="X", role="Y", stage="saved")
    assert tsenta_sync.follow(db, a, "offer", "t") and a.stage == "offer"
    assert [e.to_stage for e in a.events][-3:] == ["applied", "interview", "offer"]
    assert not tsenta_sync.follow(db, a, "applied", "t") and a.stage == "offer"


def test_push_failure_never_blocks_the_change(client, db, monkeypatch):
    from app.services import tracker
    row = tracker.create(db, company="Acme", role="SWE", stage="applied", source="agent")
    a = {"id": row.id}
    row.external = {"service": "tsenta", "application_id": "z", "final": True, "tracked_id": "tr-1"}
    db.commit()

    def boom(_db, tool, args=None):
        raise tsenta.TsentaError("Tsenta is down")

    monkeypatch.setattr(tsenta, "call", boom)
    r = client.patch(f"/api/applications/{a['id']}", json={"stage": "interview"})
    assert r.status_code == 200 and r.json()["stage"] == "interview"
    assert "Tsenta is down" in r.json()["external"]["sync_error"]
