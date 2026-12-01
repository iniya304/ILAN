import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import NOTE_PROCESSING_POLICY_VERSION, app
from app.security import AuthUser, get_current_user


@pytest.fixture
def consent_api(monkeypatch):
    child_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    state = {
        "child_id": child_id,
        "parent_id": parent_id,
        "user": AuthUser(id=child_id, role="child"),
        "records": {},
        "links": {(parent_id, child_id)},
    }

    async def select_one(table, params):
        assert table == "family_links"
        relationship = (
            params["parent_id"].removeprefix("eq."),
            params["member_id"].removeprefix("eq."),
        )
        return {"member_id": relationship[1]} if relationship in state["links"] else None

    async def select_many(table, params):
        if table == "family_links":
            child = params["member_id"].removeprefix("eq.")
            return [
                {"parent_id": parent}
                for parent, member in state["links"]
                if member == child
            ]
        assert table == "note_processing_consents"
        child = params["child_id"].removeprefix("eq.")
        return [
            row for row in state["records"].values()
            if row["child_id"] == child
        ]

    async def upsert(table, row):
        assert table == "note_processing_consents"
        saved = {
            **row,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        state["records"][(row["child_id"], row["actor_id"])] = saved
        return saved

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "upsert", upsert)
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    client = TestClient(app, raise_server_exceptions=False)
    yield client, state
    app.dependency_overrides.clear()


def test_note_processing_requires_both_parent_and_child_consent(consent_api):
    client, state = consent_api
    state["user"] = AuthUser(id=state["parent_id"], role="parent")
    response = client.post(
        f"/children/{state['child_id']}/note-processing-consent",
        json={"consented": True},
    )
    assert response.status_code == 200
    assert response.json()["parent_consented"] is True
    assert response.json()["child_consented"] is False
    assert response.json()["enabled"] is False

    state["user"] = AuthUser(id=state["child_id"], role="child")
    response = client.post("/me/note-processing-consent", json={"consented": True})

    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert response.json()["policy_version"] == NOTE_PROCESSING_POLICY_VERSION


def test_child_can_revoke_consent_and_disable_processing(consent_api):
    client, state = consent_api
    state["user"] = AuthUser(id=state["parent_id"], role="parent")
    client.post(
        f"/children/{state['child_id']}/note-processing-consent",
        json={"consented": True},
    )
    state["user"] = AuthUser(id=state["child_id"], role="child")
    client.post("/me/note-processing-consent", json={"consented": True})

    response = client.post("/me/note-processing-consent", json={"consented": False})

    assert response.status_code == 200
    assert response.json()["parent_consented"] is True
    assert response.json()["child_consented"] is False
    assert response.json()["enabled"] is False


def test_stale_policy_consent_does_not_enable_processing(consent_api):
    client, state = consent_api
    for actor_id, actor_role in (
        (state["child_id"], "child"),
        (state["parent_id"], "parent"),
    ):
        state["records"][(state["child_id"], actor_id)] = {
            "child_id": state["child_id"],
            "actor_id": actor_id,
            "actor_role": actor_role,
            "consented": True,
            "policy_version": "outdated-policy",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    response = client.get("/me/note-processing-consent")

    assert response.status_code == 200
    assert response.json()["child_consented"] is False
    assert response.json()["parent_consented"] is False
    assert response.json()["enabled"] is False


def test_parent_cannot_manage_unlinked_child_consent(consent_api):
    client, state = consent_api
    state["user"] = AuthUser(id=state["parent_id"], role="parent")
    unlinked_child_id = str(uuid.uuid4())

    response = client.post(
        f"/children/{unlinked_child_id}/note-processing-consent",
        json={"consented": True},
    )

    assert response.status_code == 404
    assert not state["records"]


def test_sibling_viewer_cannot_read_or_change_consent(consent_api):
    client, state = consent_api
    state["user"] = AuthUser(id=str(uuid.uuid4()), role="sibling_viewer")

    response = client.get(
        f"/children/{state['child_id']}/note-processing-consent"
    )

    assert response.status_code == 403
