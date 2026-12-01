from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.security import AuthUser, get_current_user

CHILD = AuthUser(id="a1000000-0000-0000-0000-00000000000a", role="child")
PARENT = AuthUser(id="a0000000-0000-0000-0000-00000000000a", role="parent")
SESSION_ID = "b1000000-0000-0000-0000-00000000000a"
NEW_SESSION_ID = "b1000000-0000-0000-0000-00000000000b"


@pytest.fixture
def client():
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.fixture
def backend(monkeypatch):
    store = {
        "active": None,
        "setting": {"duration_minutes": 45},
        "inserts": [],
        "updates": [],
        "sessions": [],
    }

    async def select_one(table, params):
        if table == "sessions":
            return store["active"]
        if table == "study_settings":
            return store["setting"]
        raise AssertionError(f"Unexpected table: {table}")

    async def select_many(table, params):
        assert table == "sessions"
        cutoff = datetime.fromisoformat(params["started_at"][len("gte.") :])
        return [
            session
            for session in store["sessions"]
            if datetime.fromisoformat(session["started_at"]) >= cutoff
        ]

    async def insert(table, row):
        store["inserts"].append((table, row))
        if table == "sessions":
            store["active"] = {
                **row,
                "id": NEW_SESSION_ID,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
            store["sessions"].append(store["active"])
            return store["active"]
        return row

    async def update(table, params, row):
        store["updates"].append((table, params, row))
        if table == "sessions" and store["active"]:
            store["active"] = {**store["active"], **row}
            store["sessions"] = [
                store["active"] if session["id"] == store["active"]["id"] else session
                for session in store["sessions"]
            ]
            if not any(session["id"] == store["active"]["id"] for session in store["sessions"]):
                store["sessions"].append(store["active"])
            return [store["active"]]
        return []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "insert", insert)
    monkeypatch.setattr(db, "update", update)
    return store


def login_as(user):
    app.dependency_overrides[get_current_user] = lambda: user


def active_session(minutes_ago=5):
    started_at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return {
        "id": SESSION_ID,
        "planned_minutes": 45,
        "started_at": started_at.isoformat(),
        "syllabus_text": "Algebra",
        "status": "active",
    }


def test_start_resumes_existing_active_session(client, backend):
    login_as(CHILD)
    backend["active"] = active_session()

    response = client.post("/sessions/start", json={"syllabus_text": "Algebra"})

    assert response.status_code == 200
    assert response.json()["id"] == SESSION_ID
    assert not [entry for entry in backend["inserts"] if entry[0] == "sessions"]


def test_start_completes_expired_session_before_creating_another(client, backend):
    login_as(CHILD)
    backend["active"] = active_session(minutes_ago=1500)

    response = client.post("/sessions/start", json={"syllabus_text": "Algebra"})

    assert response.status_code == 200
    assert response.json()["id"] == NEW_SESSION_ID
    assert backend["updates"][0][2]["status"] == "completed"
    assert [row["action"] for table, row in backend["inserts"] if table == "audit_log"] == [
        "session_completed",
        "session_started",
    ]


def test_new_session_uses_only_remaining_24_hour_budget(client, backend):
    login_as(CHILD)
    now = datetime.now(timezone.utc)
    backend["sessions"] = [
        {
            "id": SESSION_ID,
            "started_at": (now - timedelta(minutes=30)).isoformat(),
            "ended_at": (now - timedelta(minutes=10)).isoformat(),
            "planned_minutes": 45,
            "status": "abandoned",
        }
    ]

    response = client.post("/sessions/start", json={"syllabus_text": "Algebra"})

    assert response.status_code == 200
    assert response.json()["planned_minutes"] == 25
    assert backend["inserts"][0][1]["planned_minutes"] == 25


def test_new_session_is_rejected_when_24_hour_budget_is_used(client, backend):
    login_as(CHILD)
    now = datetime.now(timezone.utc)
    backend["sessions"] = [
        {
            "id": SESSION_ID,
            "started_at": (now - timedelta(minutes=46)).isoformat(),
            "ended_at": (now - timedelta(minutes=1)).isoformat(),
            "planned_minutes": 45,
            "status": "abandoned",
        }
    ]

    response = client.post("/sessions/start", json={"syllabus_text": "Algebra"})

    assert response.status_code == 409
    assert response.json()["detail"] == "Study time for the last 24 hours has been used"
    assert not [entry for entry in backend["inserts"] if entry[0] == "sessions"]


def test_start_requires_nonempty_syllabus_for_new_session(client, backend):
    login_as(CHILD)

    response = client.post("/sessions/start", json={"syllabus_text": "  "})

    assert response.status_code == 422
    assert not [entry for entry in backend["inserts"] if entry[0] == "sessions"]


def test_start_rejects_different_syllabus_when_resuming(client, backend):
    login_as(CHILD)
    backend["active"] = active_session()

    response = client.post("/sessions/start", json={"syllabus_text": "Geometry"})

    assert response.status_code == 409
    assert backend["active"]["syllabus_text"] == "Algebra"


def test_start_backfills_syllabus_for_existing_active_session(client, backend):
    login_as(CHILD)
    backend["active"] = active_session()
    backend["active"].pop("syllabus_text")

    response = client.post("/sessions/start", json={"syllabus_text": "Algebra"})

    assert response.status_code == 200
    assert response.json()["syllabus_text"] == "Algebra"
    assert backend["active"]["syllabus_text"] == "Algebra"


def test_expired_session_rejects_events_and_is_completed(client, backend):
    login_as(CHILD)
    backend["active"] = active_session(minutes_ago=60)

    response = client.post(
        "/events",
        json={"session_id": SESSION_ID, "type": "heartbeat"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Study duration has elapsed"
    assert backend["active"]["status"] == "completed"
    assert not [entry for entry in backend["inserts"] if entry[0] == "events"]


@pytest.mark.parametrize(
    ("minutes_ago", "expected_status"),
    [(5, "abandoned"), (60, "completed")],
)
def test_end_session_closes_with_server_determined_status(
    client, backend, minutes_ago, expected_status
):
    login_as(CHILD)
    backend["active"] = active_session(minutes_ago=minutes_ago)

    response = client.post("/sessions/end", json={"session_id": SESSION_ID})

    assert response.status_code == 200
    assert response.json()["status"] == expected_status
    assert response.json()["ended_at"]
    assert backend["active"]["status"] == expected_status
    assert backend["inserts"][-1][1]["action"] == f"session_{expected_status}"


def test_end_session_is_idempotent(client, backend):
    login_as(CHILD)
    backend["active"] = active_session(minutes_ago=5)

    first = client.post("/sessions/end", json={"session_id": SESSION_ID})
    second = client.post("/sessions/end", json={"session_id": SESSION_ID})

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(backend["updates"]) == 1
    assert len([row for table, row in backend["inserts"] if table == "audit_log"]) == 1


def test_ended_session_rejects_late_events(client, backend):
    login_as(CHILD)
    backend["active"] = active_session()
    backend["active"]["status"] = "abandoned"
    backend["active"]["ended_at"] = datetime.now(timezone.utc).isoformat()

    response = client.post(
        "/events",
        json={"session_id": SESSION_ID, "type": "heartbeat"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Session is no longer active"
    assert not [entry for entry in backend["inserts"] if entry[0] == "events"]


def test_only_child_can_end_session(client, backend):
    login_as(PARENT)

    response = client.post("/sessions/end", json={"session_id": SESSION_ID})

    assert response.status_code == 403
    assert backend["updates"] == []


def test_end_session_does_not_close_another_child_session(client, backend):
    login_as(CHILD)
    backend["active"] = None

    response = client.post("/sessions/end", json={"session_id": SESSION_ID})

    assert response.status_code == 404
    assert backend["updates"] == []
