import os
os.environ.update(SUPABASE_URL="https://example.supabase.co", SUPABASE_ANON_KEY="anon",
                  SUPABASE_SERVICE_ROLE_KEY="service-secret", ENVIRONMENT="production",
                  ALLOWED_ORIGINS='["http://localhost:3000"]')
import sys; sys.path.insert(0, ".")
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from app.main import app
from app.schemas import EventIn, SyllabusIn, check_upload

c = TestClient(app, raise_server_exceptions=False)

def test_health_and_headers():
    r = c.get("/health")
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"

def test_study_settings_put_is_allowed_by_dashboard_cors():
    r = c.options(
        "/children/a1000000-0000-0000-0000-00000000000a/study-settings",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert r.status_code == 200 and "PUT" in r.headers["access-control-allow-methods"]

def test_docs_hidden_in_production():
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404

def test_requires_auth():
    assert c.post("/events", json={}).status_code == 401
    assert c.post("/sessions/start").status_code == 401
    assert c.post("/events", headers={"Authorization": "Bearer " + "x" * 5000}, json={}).status_code == 401

def test_unhandled_error_is_generic():
    @app.get("/boom")
    async def boom(): raise RuntimeError("db password is hunter2")
    r = c.get("/boom")
    assert r.status_code == 500 and "hunter2" not in r.text and set(r.json()) == {"error", "request_id"}

def test_rate_limit():
    codes = [c.post("/events", json={}).status_code for _ in range(110)]
    assert 429 in codes and codes[0] == 401

def test_schema_validation():
    sid = "123e4567-e89b-12d3-a456-426614174000"
    EventIn(session_id=sid, type="heartbeat")
    EventIn(
        session_id=sid,
        type="heartbeat",
        payload={"client_time": "2026-12-02T09:27:25.153Z"},
    )
    EventIn(session_id=sid, type="tab_change", payload={"url": "https://a.com", "title": "x\x00y"})
    relevance_event = EventIn(
        session_id=sid,
        type="tab_change",
        payload={
            "url": "https://a.com",
            "title": "Physics lesson",
            "relevance_score": 0.42,
            "relevance_model": "Xenova/all-MiniLM-L6-v2",
        },
    )
    assert relevance_event.payload["relevance_score"] == 0.42
    assert "relevance_score" not in EventIn(
        session_id=sid,
        type="tab_change",
        payload={"url": "https://a.com"},
    ).payload
    for bad in [dict(session_id=sid, type="evil"), dict(session_id="not-a-uuid", type="heartbeat"),
                dict(session_id=sid, type="heartbeat", extra=1),
                dict(session_id=sid, type="heartbeat", payload={"a": "x" * 5000}),
                dict(session_id=sid, type="heartbeat", payload={"raw_text": "private"}),
                dict(session_id=sid, type="heartbeat", payload={"client_time": "not a timestamp"}),
                dict(session_id=sid, type="paste", payload={"paste_count": 1}),
                dict(session_id=sid, type="quiz_answer_meta", payload={"raw_keystrokes": "secret"}),
                dict(session_id=sid, type="tab_change", payload={"url": "javascript:alert(1)"}),
                dict(session_id=sid, type="tab_change", payload={"url": "https://a.com", "relevance_score": 0.2}),
                dict(session_id=sid, type="tab_change", payload={
                    "url": "https://a.com",
                    "relevance_score": 1.1,
                    "relevance_model": "Xenova/all-MiniLM-L6-v2",
                })]:
        with pytest.raises(ValidationError): EventIn(**bad)
    with pytest.raises(ValidationError): SyllabusIn(session_id=sid, topics="")

def test_uploads():
    assert check_upload("../../etc/pass wd.pdf", b"%PDF-1.7", 100).startswith("pass")
    for args in [("a.exe", b"MZ", 10), ("a.pdf", b"<html>", 10), ("a.pdf", b"%PDF-", 11 * 1024 * 1024)]:
        with pytest.raises(ValueError): check_upload(*args)

def test_service_headers_new_and_legacy_keys(monkeypatch):
    from pydantic import SecretStr
    from app import db
    monkeypatch.setattr(db.settings, "supabase_service_role_key", SecretStr("sb_secret_abc"))
    assert db.service_headers() == {"apikey": "sb_secret_abc"}
    monkeypatch.setattr(db.settings, "supabase_service_role_key", SecretStr("eyJlegacy"))
    assert set(db.service_headers()) == {"apikey", "Authorization"}
