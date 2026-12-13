import importlib

from fastapi.testclient import TestClient


def test_api_token_required_when_set(monkeypatch):
    from app import config, main
    monkeypatch.setenv("API_TOKEN", "s3cret-token")
    config.get_settings.cache_clear()
    m = importlib.reload(main)
    try:
        with TestClient(m.app) as c:
            assert c.get("/api/health").status_code == 200
            assert c.get("/api/applications").status_code == 401
            assert c.get("/api/applications", headers={"Authorization": "Bearer nope"}).status_code == 401
            assert c.get("/api/applications", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    finally:
        monkeypatch.delenv("API_TOKEN")
        config.get_settings.cache_clear()
        importlib.reload(main)


def test_single_container_does_not_shadow_connector_or_discovery(monkeypatch, tmp_path):
    from app import config, main
    (tmp_path / "index.html").write_text("<html>app</html>")
    tok = "t" * 30
    monkeypatch.setenv("STATIC_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_TOKEN", tok)
    config.get_settings.cache_clear()
    m = importlib.reload(main)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    hdrs = {"accept": "application/json, text/event-stream"}
    try:
        with TestClient(m.app) as c:
            assert c.get("/tracker").text == "<html>app</html>"
            for p in ("/.well-known/oauth-protected-resource", f"/.well-known/oauth-protected-resource/mcp/{tok}",
                      "/.well-known/oauth-authorization-server", "/mcp/wrong/"):
                assert c.get(p).status_code == 404, p
            for url in (f"/mcp/{tok}/", f"/mcp/{tok}"):
                r = c.post(url, json=init, headers=hdrs)
                assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "job-search-assistant", url
    finally:
        for k in ("STATIC_DIR", "MCP_TOKEN"):
            monkeypatch.delenv(k)
        config.get_settings.cache_clear()
        importlib.reload(main)
