import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import db
from app.main import AUTHENTICITY_SIGNAL_POLICY_VERSION, app
from app.schemas import QuizAnswerIn
from app.security import AuthUser, get_current_user


def test_answer_signals_allow_only_bounded_aggregate_metrics():
    valid = {
        "input_duration_ms": 12000,
        "keypress_count": 48,
        "correction_count": 2,
        "paste_count": 1,
    }
    request = QuizAnswerIn(answer="A written answer", answer_signals=valid)
    assert request.answer_signals is not None
    assert request.answer_signals.model_dump() == valid

    for invalid in (
        {**valid, "raw_keystrokes": "typed answer"},
        {**valid, "correction_count": 49},
        {**valid, "input_duration_ms": 3_600_001},
    ):
        with pytest.raises(ValidationError):
            QuizAnswerIn(answer="A written answer", answer_signals=invalid)


def test_answer_signal_consent_requires_linked_parent_and_child(monkeypatch):
    child_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    user = {"current": AuthUser(id=child_id, role="child")}
    records = {}
    links = {(parent_id, child_id)}

    async def select_one(table, params):
        assert table == "family_links"
        relation = (
            params["parent_id"].removeprefix("eq."),
            params["member_id"].removeprefix("eq."),
        )
        return {"member_id": relation[1]} if relation in links else None

    async def select_many(table, params):
        if table == "family_links":
            member_id = params["member_id"].removeprefix("eq.")
            return [{"parent_id": parent} for parent, member in links if member == member_id]
        assert table == "authenticity_signal_consents"
        child = params["child_id"].removeprefix("eq.")
        return [row for row in records.values() if row["child_id"] == child]

    async def upsert(table, row):
        assert table == "authenticity_signal_consents"
        saved = {**row, "updated_at": datetime.now(timezone.utc).isoformat()}
        records[(row["child_id"], row["actor_id"])] = saved
        return saved

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "upsert", upsert)
    app.dependency_overrides[get_current_user] = lambda: user["current"]
    client = TestClient(app, raise_server_exceptions=False)
    try:
        initial = client.get("/me/authenticity-consent")
        assert initial.status_code == 200
        assert initial.json()["enabled"] is False
        for actor_id, actor_role in ((child_id, "child"), (parent_id, "parent")):
            records[(child_id, actor_id)] = {
                "child_id": child_id,
                "actor_id": actor_id,
                "actor_role": actor_role,
                "consented": True,
                "policy_version": "outdated-policy",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        stale = client.get("/me/authenticity-consent")
        assert stale.status_code == 200
        assert stale.json()["enabled"] is False

        user["current"] = AuthUser(id=parent_id, role="parent")
        parent = client.post(
            f"/children/{child_id}/authenticity-consent",
            json={"consented": True},
        )
        assert parent.status_code == 200
        assert parent.json()["parent_consented"] is True
        assert parent.json()["child_consented"] is False
        assert parent.json()["enabled"] is False

        user["current"] = AuthUser(id=child_id, role="child")
        child = client.post("/me/authenticity-consent", json={"consented": True})
        assert child.status_code == 200
        assert child.json()["enabled"] is True
        assert child.json()["policy_version"] == AUTHENTICITY_SIGNAL_POLICY_VERSION

        revoked = client.post("/me/authenticity-consent", json={"consented": False})
        assert revoked.status_code == 200
        assert revoked.json()["enabled"] is False
    finally:
        app.dependency_overrides.clear()


def test_parent_cannot_consent_for_unlinked_child(monkeypatch):
    parent_id = str(uuid.uuid4())
    unlinked_child_id = str(uuid.uuid4())
    user = AuthUser(id=parent_id, role="parent")
    saved = []

    async def select_one(table, _params):
        assert table == "family_links"
        return None

    async def upsert(_table, row):
        saved.append(row)
        return row

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "upsert", upsert)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        response = TestClient(app, raise_server_exceptions=False).post(
            f"/children/{unlinked_child_id}/authenticity-consent",
            json={"consented": True},
        )
        assert response.status_code == 404
        assert not saved
    finally:
        app.dependency_overrides.clear()


def test_sibling_viewer_cannot_manage_answer_signal_consent():
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=str(uuid.uuid4()),
        role="sibling_viewer",
    )
    try:
        response = TestClient(app, raise_server_exceptions=False).get(
            f"/children/{uuid.uuid4()}/authenticity-consent"
        )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_sibling_viewer_does_not_receive_authenticity_signals(monkeypatch):
    child_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    sibling_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    attempt = {
        "id": attempt_id,
        "session_id": str(uuid.uuid4()),
        "score": 80,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "rubric": {"questions": []},
        "authenticity": {"status": "evidence_only", "answer_signals": [{"paste_count": 1}]},
    }

    async def select_one(table, params):
        if table == "family_links":
            member_id = params["member_id"].removeprefix("eq.")
            if member_id == sibling_id:
                return {"parent_id": parent_id}
            if member_id == child_id:
                return {"member_id": child_id}
            return None
        assert table == "quiz_attempts"
        return attempt

    monkeypatch.setattr(db, "select_one", select_one)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=sibling_id,
        role="sibling_viewer",
    )
    try:
        response = TestClient(app, raise_server_exceptions=False).get(
            f"/children/{child_id}/quiz-attempts/{attempt_id}"
        )
        assert response.status_code == 200
        assert response.json()["authenticity"] is None
    finally:
        app.dependency_overrides.clear()
