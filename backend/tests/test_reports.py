from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.security import AuthUser, get_current_user

PARENT_ID = "a0000000-0000-0000-0000-00000000000a"
CHILD_ID = "a1000000-0000-0000-0000-00000000000a"
OTHER_CHILD_ID = "a1000000-0000-0000-0000-00000000000b"


def _report(child_id, report_date):
    return {
        "child_id": child_id,
        "report_date": report_date,
        "timezone": "UTC",
        "report": {
            "report_date": report_date,
            "timezone": "UTC",
            "session_count": 1,
            "planned_minutes": 45,
            "actual_minutes": 43.5,
            "violation_count": 0,
            "quiz_count": 1,
            "average_quiz_score": 80.0,
            "presence_percentage": None,
            "badges": [],
        },
        "generated_at": "2026-12-02T00:15:00Z",
    }


def test_parent_can_generate_linked_child_daily_report(monkeypatch):
    report_date = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    stored = {"value": None}
    calls = []

    async def select_one(table, params):
        if table == "family_links":
            return {"member_id": CHILD_ID} if params["parent_id"] == f"eq.{PARENT_ID}" else None
        if table == "daily_reports":
            return stored["value"]
        raise AssertionError(f"Unexpected table: {table}")

    async def rpc(function, arguments):
        calls.append((function, arguments))
        stored["value"] = {
            **_report(arguments["p_child_id"], arguments["p_report_date"]),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        return []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=PARENT_ID, role="parent")
    try:
        response = TestClient(app).get(
            f"/children/{CHILD_ID}/daily-reports/{report_date}"
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["report"]["actual_minutes"] == 43.5
    assert calls == [
        (
            "generate_daily_report",
            {"p_child_id": CHILD_ID, "p_report_date": report_date},
        )
    ]


def test_parent_cannot_generate_an_unlinked_child_report(monkeypatch):
    calls = []

    async def select_one(table, _params):
        if table == "family_links":
            return None
        raise AssertionError(f"Unexpected table: {table}")

    async def rpc(function, arguments):
        calls.append((function, arguments))
        return []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=PARENT_ID, role="parent")
    try:
        response = TestClient(app).get(
            f"/children/{OTHER_CHILD_ID}/daily-reports/{(datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()}"
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
    assert calls == []


def test_child_can_read_only_own_daily_report(monkeypatch):
    stored = {"value": None}

    async def select_one(table, _params):
        if table == "daily_reports":
            return stored["value"]
        raise AssertionError(f"Unexpected table: {table}")

    async def rpc(_function, arguments):
        stored["value"] = {
            **_report(arguments["p_child_id"], arguments["p_report_date"]),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        return []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=CHILD_ID, role="child")
    try:
        report_date = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        response = TestClient(app).get(f"/me/daily-reports/{report_date}")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["child_id"] == CHILD_ID


def test_existing_daily_report_is_returned_without_recomputing_after_event_purge(monkeypatch):
    report_date = (datetime.now(timezone.utc).date() - timedelta(days=30)).isoformat()
    existing = _report(CHILD_ID, report_date)
    calls = []

    async def select_one(table, _params):
        if table == "daily_reports":
            return existing
        raise AssertionError(f"Unexpected table: {table}")

    async def rpc(function, arguments):
        calls.append((function, arguments))
        raise AssertionError("A stored report must remain a snapshot")

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=CHILD_ID, role="child")
    try:
        response = TestClient(app).get(f"/me/daily-reports/{report_date}")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["report"] == existing["report"]
    assert calls == []


def test_current_day_report_is_refreshed_from_live_data(monkeypatch):
    report_date = datetime.now(timezone.utc).date().isoformat()
    stored = {"value": _report(CHILD_ID, report_date)}
    calls = []

    async def select_one(table, _params):
        if table == "daily_reports":
            return stored["value"]
        raise AssertionError(f"Unexpected table: {table}")

    async def rpc(function, arguments):
        calls.append((function, arguments))
        stored["value"] = {
            **_report(arguments["p_child_id"], arguments["p_report_date"]),
            "report": {
                **_report(arguments["p_child_id"], arguments["p_report_date"])["report"],
                "session_count": 2,
            },
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        return []

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=CHILD_ID, role="child")
    try:
        response = TestClient(app).get(f"/me/daily-reports/{report_date}")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["report"]["session_count"] == 2
    assert calls == [
        (
            "generate_daily_report",
            {"p_child_id": CHILD_ID, "p_report_date": report_date},
        )
    ]


def test_old_daily_report_cannot_be_fabricated_after_event_retention(monkeypatch):
    old_date = (datetime.now(timezone.utc).date() - timedelta(days=60)).isoformat()

    async def select_one(table, _params):
        if table == "daily_reports":
            return None
        raise AssertionError(f"Unexpected table: {table}")

    async def unexpected_rpc(*_args, **_kwargs):
        raise AssertionError("Events older than retention cannot be reconstructed")

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "rpc", unexpected_rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=CHILD_ID, role="child")
    try:
        response = TestClient(app).get(f"/me/daily-reports/{old_date}")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404


def test_daily_report_rejects_future_dates_before_database_access(monkeypatch):
    async def unexpected(*_args, **_kwargs):
        raise AssertionError("Future date should be rejected before database access")

    monkeypatch.setattr(db, "select_one", unexpected)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=CHILD_ID, role="child")
    try:
        response = TestClient(app).get("/me/daily-reports/2099-01-01")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
