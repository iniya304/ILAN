import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.security import AuthUser, get_current_user

PARENT_ID = "a0000000-0000-0000-0000-00000000000a"
VIEWER_ID = "a2000000-0000-0000-0000-00000000000a"
CHILD_ID = "a1000000-0000-0000-0000-00000000000a"
OTHER_CHILD_ID = "a1000000-0000-0000-0000-00000000000b"
SESSION_ID = "b1000000-0000-0000-0000-00000000000a"


@pytest.fixture
def dashboard_api(monkeypatch):
    child_link = {"parent_id": PARENT_ID, "member_id": CHILD_ID, "member_role": "child"}
    viewer_link = {"parent_id": PARENT_ID, "member_id": VIEWER_ID, "member_role": "sibling_viewer"}
    now = datetime.now(timezone.utc).isoformat()
    session = {
        "id": SESSION_ID,
        "started_at": now,
        "planned_minutes": 45,
        "status": "active",
        "ended_at": None,
        "violation_count": 1,
        "syllabus_text": "Algebra",
    }
    history = [
        {
            "id": "b1000000-0000-0000-0000-00000000000b",
            "started_at": now,
            "planned_minutes": 30,
            "status": "abandoned",
            "ended_at": now,
            "violation_count": 0,
            "syllabus_text": "Geometry",
        }
    ]
    store = {
        "user": AuthUser(id=PARENT_ID, role="parent"),
        "links": [child_link, viewer_link],
        "profiles": [
            {"id": CHILD_ID, "display_name": "Student"},
            {"id": OTHER_CHILD_ID, "display_name": "Another family"},
        ],
        "settings": [{"child_id": CHILD_ID, "duration_minutes": 45}],
        "sessions": [session],
        "history": history,
        "quiz_history": [
            {
                "id": "c1000000-0000-0000-0000-00000000000a",
                "session_id": SESSION_ID,
                "score": 80.0,
                "created_at": now,
            }
        ],
        "events": [
            {
                "session_id": SESSION_ID,
                "type": "violation",
                "payload": {"domain": "example.com"},
                "created_at": now,
            }
        ],
        "alerts": [
            {
                "id": str(uuid.uuid4()),
                "session_id": SESSION_ID,
                "alert_type": "missed_heartbeat",
                "detail": {"threshold_seconds": 120},
                "created_at": now,
                "resolved_at": None,
            }
        ],
        "badges": [],
        "rules": [{"id": str(uuid.uuid4()), "domain": "example.com", "created_at": now}],
    }

    async def select_one(table, params):
        if table == "family_links":
            return next(
                (
                    link
                    for link in store["links"]
                    if all(
                        params.get(key) == f"eq.{link.get(field)}"
                        for key, field in (
                            ("parent_id", "parent_id"),
                            ("member_id", "member_id"),
                            ("member_role", "member_role"),
                        )
                        if key in params
                    )
                ),
                None,
            )
        if table == "profiles":
            return next((row for row in store["profiles"] if params["id"] == f"eq.{row['id']}"), None)
        if table == "study_settings":
            return next(
                (row for row in store["settings"] if params["child_id"] == f"eq.{row['child_id']}"),
                None,
            )
        if table == "sessions":
            return next(
                (
                    row
                    for row in store["sessions"]
                    if params.get("child_id") == f"eq.{CHILD_ID}" and params.get("status") == "eq.active"
                ),
                None,
            )
        raise AssertionError(f"Unexpected table: {table}")

    async def select_many(table, params):
        if table == "family_links":
            return [
                link for link in store["links"]
                if params.get("parent_id") == f"eq.{link['parent_id']}"
                and params.get("member_role") == f"eq.{link['member_role']}"
            ]
        if table == "profiles":
            return [row for row in store["profiles"] if row["id"] in params["id"][4:-1].split(",")]
        if table == "study_settings":
            return [row for row in store["settings"] if row["child_id"] in params["child_id"][4:-1].split(",")]
        if table == "events":
            return list(store["events"])
        if table == "session_alerts":
            return list(store["alerts"])
        if table == "badges":
            return list(store["badges"])
        if table == "site_rules":
            return list(store["rules"])
        if table == "sessions":
            assert params["status"] == "in.(completed,abandoned)"
            assert params["order"] == "started_at.desc"
            assert params["limit"] == "10"
            return list(store["history"])
        if table == "quiz_attempts":
            assert params["order"] == "created_at.desc"
            assert params["limit"] == "20"
            return list(store["quiz_history"])
        raise AssertionError(f"Unexpected table: {table}")

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    app.dependency_overrides[get_current_user] = lambda: store["user"]
    client = TestClient(app, raise_server_exceptions=False)
    yield client, store
    app.dependency_overrides.clear()


def test_parent_lists_only_linked_children(dashboard_api):
    client, _ = dashboard_api

    response = client.get("/children")

    assert response.status_code == 200
    assert response.json() == [
        {"id": CHILD_ID, "display_name": "Student", "duration_minutes": 45}
    ]


def test_sibling_viewer_lists_only_family_children(dashboard_api):
    client, store = dashboard_api
    store["user"] = AuthUser(id=VIEWER_ID, role="sibling_viewer")

    response = client.get("/children")

    assert response.status_code == 200
    assert [child["id"] for child in response.json()] == [CHILD_ID]


def test_sibling_viewer_can_read_family_overview(dashboard_api):
    client, store = dashboard_api
    store["user"] = AuthUser(id=VIEWER_ID, role="sibling_viewer")

    response = client.get(f"/children/{CHILD_ID}/overview")

    assert response.status_code == 200
    overview = response.json()
    assert overview["child"]["display_name"] == "Student"
    assert overview["active_session"]["syllabus_text"] == "Algebra"
    assert overview["session_history"][0]["syllabus_text"] == "Geometry"
    assert overview["quiz_history"][0]["score"] == 80
    assert overview["recent_events"][0]["type"] == "violation"
    assert overview["alerts"][0]["alert_type"] == "missed_heartbeat"
    assert overview["site_rules"][0]["domain"] == "example.com"


def test_sibling_viewer_cannot_read_unlinked_child(dashboard_api):
    client, store = dashboard_api
    store["user"] = AuthUser(id=VIEWER_ID, role="sibling_viewer")

    response = client.get(f"/children/{OTHER_CHILD_ID}/overview")

    assert response.status_code == 404


def test_parent_cannot_read_unlinked_child(dashboard_api):
    client, _ = dashboard_api

    response = client.get(f"/children/{OTHER_CHILD_ID}/overview")

    assert response.status_code == 404


def test_child_cannot_access_parent_dashboard(dashboard_api):
    client, store = dashboard_api
    store["user"] = AuthUser(id=CHILD_ID, role="child")

    assert client.get("/children").status_code == 403
    assert client.get(f"/children/{CHILD_ID}/overview").status_code == 403
