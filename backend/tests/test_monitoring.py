import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import db
from app.main import app
from app.schemas import EventIn, SiteRuleIn
from app.security import AuthUser, get_current_user

CHILD_ID = "a1000000-0000-0000-0000-00000000000a"
PARENT_ID = "a0000000-0000-0000-0000-00000000000a"
SESSION_ID = "b1000000-0000-0000-0000-00000000000a"


@pytest.fixture
def monitoring_api(monkeypatch):
    child_user = AuthUser(id=CHILD_ID, role="child")
    parent_user = AuthUser(id=PARENT_ID, role="parent")
    store = {
        "user": child_user,
        "rules": [],
        "events": [],
        "alerts": [],
        "violation_count": 0,
    }

    async def select_one(table, params):
        if table == "sessions":
            if params.get("select") == "violation_count":
                return {"violation_count": store["violation_count"]}
            return {
                "id": SESSION_ID,
                "planned_minutes": 45,
                "started_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "status": "active",
            }
        if table == "family_links":
            if (
                store["user"].id == PARENT_ID
                and params["parent_id"] == f"eq.{store['user'].id}"
                and params["member_id"] == f"eq.{CHILD_ID}"
            ):
                return {"member_id": CHILD_ID}
            return None
        if table == "site_rules":
            return next(
                (rule for rule in store["rules"] if rule["domain"] == params["domain"][3:]),
                None,
            )
        raise AssertionError(f"Unexpected table: {table}")

    async def select_many(table, _params):
        if table == "site_rules":
            return list(store["rules"])
        if table == "session_alerts":
            return list(store["alerts"])
        raise AssertionError(f"Unexpected table: {table}")

    async def insert(table, row):
        if table == "events":
            store["events"].append(row)
            store["violation_count"] += 1
            return row
        if table == "site_rules":
            created = {**row, "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat()}
            store["rules"].append(created)
            return created
        raise AssertionError(f"Unexpected table: {table}")

    async def delete(table, params):
        assert table == "site_rules"
        domain = params["domain"][3:]
        before = len(store["rules"])
        store["rules"] = [rule for rule in store["rules"] if rule["domain"] != domain]
        return [{"domain": domain}] if len(store["rules"]) < before else []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "insert", insert)
    monkeypatch.setattr(db, "delete", delete)
    app.dependency_overrides[get_current_user] = lambda: store["user"]
    client = TestClient(app, raise_server_exceptions=False)
    yield client, store, child_user, parent_user
    app.dependency_overrides.clear()


def test_site_rules_normalize_domain_names():
    assert SiteRuleIn(domain=" WWW.Example.COM. ").domain == "www.example.com"
    with pytest.raises(ValidationError):
        SiteRuleIn(domain="*.example.com")


def test_parent_manages_child_blocklist(monitoring_api):
    client, store, child_user, parent_user = monitoring_api
    store["user"] = parent_user

    added = client.post(f"/children/{CHILD_ID}/site-rules", json={"domain": "Example.COM"})

    assert added.status_code == 201
    assert added.json()["domain"] == "example.com"
    store["user"] = child_user
    assert client.get("/site-rules").json()[0]["domain"] == "example.com"

    store["user"] = parent_user
    removed = client.delete(f"/children/{CHILD_ID}/site-rules/example.com")

    assert removed.status_code == 204
    assert store["rules"] == []


def test_parent_cannot_manage_unlinked_child(monitoring_api):
    client, store, _, parent_user = monitoring_api
    store["user"] = AuthUser(id=str(uuid.uuid4()), role=parent_user.role)

    response = client.post(f"/children/{CHILD_ID}/site-rules", json={"domain": "example.com"})

    assert response.status_code == 404
    assert store["rules"] == []


def test_parent_can_read_child_alerts_but_child_cannot(monitoring_api):
    client, store, child_user, parent_user = monitoring_api
    store["alerts"] = [
        {
            "id": str(uuid.uuid4()),
            "session_id": SESSION_ID,
            "alert_type": "missed_heartbeat",
            "detail": {"threshold_seconds": 120},
            "created_at": datetime.now(timezone.utc).isoformat(),
            "resolved_at": None,
        }
    ]
    store["user"] = parent_user

    response = client.get(f"/children/{CHILD_ID}/alerts")

    assert response.status_code == 200
    assert response.json()[0]["alert_type"] == "missed_heartbeat"
    store["user"] = child_user
    assert client.get(f"/children/{CHILD_ID}/alerts").status_code == 403


def test_violation_event_requires_configured_block_rule(monitoring_api):
    client, store, _, _ = monitoring_api

    response = client.post(
        "/events",
        json={"session_id": SESSION_ID, "type": "violation", "payload": {"domain": "example.com"}},
    )

    assert response.status_code == 422
    assert store["events"] == []


def test_third_configured_block_attempt_creates_parent_alert(monitoring_api):
    client, store, _, _ = monitoring_api
    store["rules"] = [{"id": str(uuid.uuid4()), "domain": "example.com"}]
    store["violation_count"] = 2

    response = client.post(
        "/events",
        json={"session_id": SESSION_ID, "type": "violation", "payload": {"domain": "sub.example.com"}},
    )

    assert response.status_code == 202
    assert response.json()["violation_count"] == 3
    assert response.json()["parent_alert_created"] is True
    assert store["events"][0]["payload"]["domain"] == "sub.example.com"


def test_violation_event_requires_valid_domain():
    with pytest.raises(ValidationError):
        EventIn(
            session_id=SESSION_ID,
            type="violation",
            payload={"domain": "javascript:alert(1)"},
        )
