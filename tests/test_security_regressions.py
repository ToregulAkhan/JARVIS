import requests


def test_write_auth_fails_closed(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.auth import require_write_key
    from app.config import settings
    from fastapi import Depends
    app = FastAPI(dependencies=[Depends(require_write_key)])
    @app.post("/write")
    def write():
        return {"ok": True}
    client = TestClient(app)
    monkeypatch.setattr(settings, "APP_ENV", "local")
    assert client.post("/write").status_code == 200
    monkeypatch.setattr(settings, "APP_ENV", "production")
    assert client.post("/write").status_code == 401
    assert client.post("/write", headers={"X-API-Key": "test-local-key"}).status_code == 200
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "JARVIS_API_KEY", "")
    assert client.post("/write").status_code == 503


def test_both_servers_expose_api():
    from app.main import app as main
    from app.web_server import app as web
    for app in (main, web):
        assert "/api/trades" in app.openapi()["paths"]


def test_twelvedata_errors_never_log_key(monkeypatch, caplog):
    from app import twelvedata_data as td
    monkeypatch.setattr(td.settings, "TWELVEDATA_API_KEY", "private-test-secret")
    monkeypatch.setattr(td, "_last_request_time", {})
    def fail(*args, **kwargs):
        raise requests.HTTPError("https://api.twelvedata.com/?apikey=private-test-secret&x=1")
    monkeypatch.setattr(td.requests, "get", fail)
    assert td.get_twelvedata_ohlc("XAUUSD", "1h") is None
    assert "private-test-secret" not in caplog.text
    assert "[REDACTED]" in caplog.text
