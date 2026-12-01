import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.security import AuthUser, get_current_user

PARENT = AuthUser(id="a0000000-0000-0000-0000-00000000000a", role="parent")
CHILD = AuthUser(id="a1000000-0000-0000-0000-00000000000a", role="child")
VIEWER = AuthUser(id="a2000000-0000-0000-0000-00000000000a", role="sibling_viewer")
CHILD_ID = CHILD.id


@pytest.fixture
def client():
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.fixture
def backend(monkeypatch):
    store = {
        "linked": True,
        "setting": None,
        "upserts": [],
    }

    async def select_one(table, params):
        if table == "family_links":
            assert params["parent_id"] == f"eq.{PARENT.id}"
            assert params["member_id"] == f"eq.{CHILD_ID}"
            assert params["member_role"] == "eq.child"
            return {"member_id": CHILD_ID} if store["linked"] else None
        if table == "study_settings":
            return store["setting"]
        raise AssertionError(f"Unexpected table: {table}")

    async def upsert(table, row):
        store["upserts"].append((table, row))
        store["setting"] = {
            **row,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        return store["setting"]

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "upsert", upsert)
    return store


def login_as(user):
    app.dependency_overrides[get_current_user] = lambda: user


def test_parent_creates_child_study_settings(client, backend):
    login_as(PARENT)

    response = client.put(
        f"/children/{CHILD_ID}/study-settings",
        json={"duration_minutes": 60},
    )

    assert response.status_code == 200
    assert response.json()["child_id"] == CHILD_ID
    assert response.json()["duration_minutes"] == 60
    assert backend["upserts"][0][0] == "study_settings"
    assert backend["upserts"][0][1]["updated_by"] == PARENT.id


def test_parent_updates_existing_child_study_settings(client, backend):
    login_as(PARENT)
    backend["setting"] = {
        "child_id": CHILD_ID,
        "duration_minutes": 45,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    response = client.put(
        f"/children/{CHILD_ID}/study-settings",
        json={"duration_minutes": 90},
    )

    assert response.status_code == 200
    assert response.json()["duration_minutes"] == 90
    assert backend["upserts"][0][1]["updated_by"] == PARENT.id


def test_parent_cannot_set_an_unlinked_child_duration(client, backend):
    login_as(PARENT)
    backend["linked"] = False

    response = client.put(
        f"/children/{CHILD_ID}/study-settings",
        json={"duration_minutes": 60},
    )

    assert response.status_code == 404
    assert backend["upserts"] == []


@pytest.mark.parametrize("user", [CHILD, VIEWER])
def test_only_parent_can_set_study_duration(client, backend, user):
    login_as(user)

    response = client.put(
        f"/children/{CHILD_ID}/study-settings",
        json={"duration_minutes": 60},
    )

    assert response.status_code == 403
    assert backend["upserts"] == []


@pytest.mark.parametrize("duration", [4, 481])
def test_study_duration_bounds_are_validated(client, backend, duration):
    login_as(PARENT)

    response = client.put(
        f"/children/{CHILD_ID}/study-settings",
        json={"duration_minutes": duration},
    )

    assert response.status_code == 422
    assert backend["upserts"] == []


def test_study_settings_upsert_uses_atomic_postgrest_merge(monkeypatch):
    seen = {}

    def handle(request):
        seen["prefer"] = request.headers["Prefer"]
        seen["body"] = request.read().decode()
        return httpx.Response(
            201,
            json=[
                {
                    "child_id": CHILD_ID,
                    "duration_minutes": 60,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ],
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(db, "client", client)

    async def call_upsert():
        try:
            return await db.upsert(
                "study_settings",
                {"child_id": CHILD_ID, "duration_minutes": 60, "updated_by": PARENT.id},
            )
        finally:
            await client.aclose()

    result = asyncio.run(call_upsert())

    assert seen["prefer"] == "resolution=merge-duplicates,return=representation"
    assert '"duration_minutes":60' in seen["body"]
    assert result["duration_minutes"] == 60
