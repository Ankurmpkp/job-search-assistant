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
