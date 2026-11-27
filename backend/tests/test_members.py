import asyncio
import logging

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import admin, db
from app.main import app
from app.security import AuthUser, get_current_user

PARENT = AuthUser(id="a0000000-0000-0000-0000-00000000000a", role="parent")
CHILD = AuthUser(id="a1000000-0000-0000-0000-00000000000a", role="child")
VIEWER = AuthUser(id="a2000000-0000-0000-0000-00000000000a", role="sibling_viewer")
NEW_ID = "a1000000-0000-0000-0000-0000000000ff"
BODY = {"member_role": "child", "email": "Kid@Example.com", "display_name": "Kid"}


@pytest.fixture
def client():
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def login_as(user):
    app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture
def backend(monkeypatch):
    log = {"inserts": [], "updates": [], "created": [], "deleted": [], "existing": [], "fail_insert_on": None,
           "order": [], "update_returns_empty": False}

    async def select_many(table, params):
        return log["existing"]

    async def insert(table, row):
        if table == log["fail_insert_on"]:
            raise HTTPException(status_code=502, detail="Upstream error")
        log["order"].append(("insert", table))
        log["inserts"].append((table, row))
        return row

    async def update(table, params, row):
        log["order"].append(("update", table))
        log["updates"].append((table, params, row))
        return [] if log["update_returns_empty"] else [row]

    async def create_auth_user(email, password, role, name):
        log["created"].append((email, password, role, name))
        return NEW_ID

    async def delete_auth_user(user_id):
        log["deleted"].append(user_id)

    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "insert", insert)
    monkeypatch.setattr(db, "update", update)
    monkeypatch.setattr(admin, "create_auth_user", create_auth_user)
    monkeypatch.setattr(admin, "delete_auth_user", delete_auth_user)
    return log


def test_parent_creates_child(client, backend):
    login_as(PARENT)
    r = client.post("/members", json=BODY)
    assert r.status_code == 201
    data = r.json()
    assert data["id"] == NEW_ID and data["email"] == "kid@example.com" and len(data["temporary_password"]) >= 12
    email, password, role, name = backend["created"][0]
    assert role == "child" and password == data["temporary_password"]
    tables = [t for t, _ in backend["inserts"]]
    assert tables == ["family_links", "audit_log"]
    link = backend["inserts"][0][1]
    assert link == {"parent_id": PARENT.id, "member_id": NEW_ID, "member_role": "child"}
    assert backend["updates"][0][2] == {"role": "child", "display_name": "Kid"}
    # the profile role must be fixed BEFORE the link is created (the link's foreign key checks it)
    assert backend["order"].index(("update", "profiles")) < backend["order"].index(("insert", "family_links"))
    assert r.headers["cache-control"] == "no-store"  # the one-time password must not be cached


def test_viewer_account_has_no_child_audit_id(client, backend):
    login_as(PARENT)
    assert client.post("/members", json={**BODY, "member_role": "sibling_viewer"}).status_code == 201
    audit = [row for t, row in backend["inserts"] if t == "audit_log"][0]
    assert audit["child_id"] is None and backend["created"][0][2] == "sibling_viewer"


@pytest.mark.parametrize("user", [CHILD, VIEWER])
def test_only_parents_can_create(client, backend, user):
    login_as(user)
    assert client.post("/members", json=BODY).status_code == 403
    assert backend["created"] == []


def test_requires_login(client, backend):
    assert client.post("/members", json=BODY).status_code == 401
    assert backend["created"] == []


def test_member_limit(client, backend):
    login_as(PARENT)
    backend["existing"] = [{"member_id": str(i)} for i in range(10)]
    assert client.post("/members", json=BODY).status_code == 409
    assert backend["created"] == []


def test_rolls_back_when_link_fails(client, backend):
    login_as(PARENT)
    backend["fail_insert_on"] = "family_links"
    assert client.post("/members", json=BODY).status_code == 502
    assert backend["deleted"] == [NEW_ID]


def test_rolls_back_when_profile_role_cannot_be_set(client, backend):
    login_as(PARENT)
    backend["update_returns_empty"] = True
    assert client.post("/members", json=BODY).status_code == 502
    assert backend["deleted"] == [NEW_ID]
    assert [t for _, t in backend["order"] if t == "family_links"] == []  # no link was attempted


def test_rolls_back_when_audit_fails(client, backend):
    login_as(PARENT)
    backend["fail_insert_on"] = "audit_log"
    assert client.post("/members", json=BODY).status_code == 502
    assert backend["deleted"] == [NEW_ID]


@pytest.mark.parametrize(
    "bad",
    [
        {**BODY, "member_role": "parent"},          # cannot mint parents
        {**BODY, "member_role": "admin"},
        {**BODY, "email": "not-an-email"},
        {**BODY, "display_name": ""},
        {**BODY, "display_name": "x" * 61},
        {**BODY, "app_metadata": {"role": "parent"}},  # mass-assignment attempt
        {**BODY, "password": "chosen-by-client"},
    ],
)
def test_bad_input_rejected_without_echo(client, backend, bad):
    login_as(PARENT)
    r = client.post("/members", json=bad)
    assert r.status_code == 422 and set(r.json()) == {"error", "fields"}
    assert "admin" not in r.text and "chosen-by-client" not in r.text
    assert backend["created"] == []


def test_password_never_logged(client, backend, caplog):
    login_as(PARENT)
    with caplog.at_level(logging.DEBUG):
        r = client.post("/members", json=BODY)
    assert r.json()["temporary_password"] not in caplog.text
    assert "kid@example.com" not in caplog.text.lower()


# ---- admin.py against a fake Supabase ----------------------------------------------------
def _with_transport(monkeypatch, handler):
    monkeypatch.setattr(db, "client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_admin_create_sends_role_in_app_metadata_and_secret_key_only_in_apikey(monkeypatch):
    seen = {}

    def handler(request):
        seen["headers"], seen["json"] = request.headers, __import__("json").loads(request.content)
        return httpx.Response(200, json={"id": NEW_ID})

    monkeypatch.setattr(db.settings, "supabase_service_role_key", SecretStr("sb_secret_abc"))
    _with_transport(monkeypatch, handler)
    uid = asyncio.run(admin.create_auth_user("a@b.com", "pw-1234567890", "child", "Kid"))
    assert uid == NEW_ID
    assert seen["json"]["app_metadata"] == {"role": "child"} and seen["json"]["email_confirm"] is True
    assert "authorization" not in seen["headers"]  # new-style secret keys go in apikey only


@pytest.mark.parametrize("status,expected", [(422, 409), (500, 502), (403, 502)])
def test_admin_create_error_mapping(monkeypatch, status, expected):
    _with_transport(monkeypatch, lambda r: httpx.Response(status, json={"error_code": "email_exists", "msg": "secret detail"}))
    with pytest.raises(HTTPException) as e:
        asyncio.run(admin.create_auth_user("a@b.com", "pw-1234567890", "child", "Kid"))
    assert e.value.status_code == expected and "secret detail" not in str(e.value.detail)


def test_admin_delete_validates_id_and_swallows_failures(monkeypatch):
    _with_transport(monkeypatch, lambda r: httpx.Response(500))
    asyncio.run(admin.delete_auth_user(NEW_ID))  # logs, does not raise
    with pytest.raises(ValueError):
        asyncio.run(admin.delete_auth_user("../../etc/passwd"))