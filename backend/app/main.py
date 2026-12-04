import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePosixPath

import pymupdf
import pytesseract
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import admin, db, quiz as quiz_service
from .config import get_settings
from .rag import (
    RETRIEVAL_CANDIDATES,
    chunk_embedding_text,
    chunk_text,
    embed_passages,
    embed_query,
    format_embedding,
    hybrid_search,
    load_tokenizer,
)
from .schemas import (
    EventIn,
    ChildOverviewOut,
    BadgeOut,
    CurrentUserOut,
    DailyReportOut,
    DashboardChildOut,
    MemberCreate,
    MemberCreated,
    MAX_EXTRACTED_CHARS,
    MAX_PDF_PAGES,
    MAX_UPLOAD_BYTES,
    NoteProcessingConsentIn,
    NoteProcessingConsentOut,
    QuizAnswerIn,
    QuizAttemptDetailOut,
    QuizOut,
    NoteSearchIn,
    NoteSearchOut,
    NoteUploadOut,
    SessionEndIn,
    SessionEndOut,
    SessionOut,
    SessionStartIn,
    SessionAlertOut,
    SiteRuleIn,
    SiteRuleOut,
    StudySettingsIn,
    StudySettingsOut,
    check_upload,
    clean_text,
    normalize_domain,
)
from .security import AuthUser, ip_rate_limit, require_role, user_rate_limit

settings = get_settings()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ilan")
is_prod = settings.environment == "production"
MAX_SITE_RULES = 100
MAX_SESSION_NOTE_CHUNKS = 1000
MAX_OCR_PAGES = 20
MAX_OCR_PIXELS = 16_000_000
OCR_TIMEOUT_SECONDS = 10
NOTE_PROCESSING_POLICY_VERSION = "anthropic-quiz-processing-v2"
AUTHENTICITY_SIGNAL_POLICY_VERSION = "quiz-answer-signals-v1"


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await db.close()


app = FastAPI(
    title="ILAN API",
    lifespan=lifespan,
    docs_url=None if is_prod else "/docs",  # no API docs in production
    redoc_url=None,
    openapi_url=None if is_prod else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,  # dashboard origin only; the extension's service worker is not subject to CORS
    allow_origins=settings.allowed_origins,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# ---- Error handling: generic messages out, details in server logs only ----------------
@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    fields = [".".join(str(p) for p in e["loc"] if p != "body") for e in exc.errors()]
    return JSONResponse(status_code=422, content={"error": "invalid_request", "fields": fields})


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    request_id = uuid.uuid4().hex[:12]
    log.exception("unhandled error request_id=%s path=%s", request_id, request.url.path)
    return JSONResponse(status_code=500, content={"error": "internal_error", "request_id": request_id})


# ---- Routes ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/me", response_model=CurrentUserOut, dependencies=[Depends(ip_rate_limit)])
async def current_user(
    user: AuthUser = Depends(require_role("parent", "sibling_viewer", "child")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    return {"id": user.id, "role": user.role}


async def _require_parent_child(parent_id: str, child_id: uuid.UUID) -> None:
    link = await db.select_one(
        "family_links",
        {
            "parent_id": f"eq.{parent_id}",
            "member_id": f"eq.{child_id}",
            "member_role": "eq.child",
            "select": "member_id",
        },
    )
    if not link:
        raise HTTPException(status_code=404, detail="Not found")


async def _require_family_child(user: AuthUser, child_id: uuid.UUID) -> None:
    if user.role == "parent":
        await _require_parent_child(user.id, child_id)
        return
    if user.role != "sibling_viewer":
        raise HTTPException(status_code=403, detail="Forbidden")
    viewer_link = await db.select_one(
        "family_links",
        {
            "member_id": f"eq.{user.id}",
            "member_role": "eq.sibling_viewer",
            "select": "parent_id",
        },
    )
    if not viewer_link:
        raise HTTPException(status_code=404, detail="Not found")
    child_link = await db.select_one(
        "family_links",
        {
            "parent_id": f"eq.{viewer_link['parent_id']}",
            "member_id": f"eq.{child_id}",
            "member_role": "eq.child",
            "select": "member_id",
        },
    )
    if not child_link:
        raise HTTPException(status_code=404, detail="Not found")


async def _consent_state(
    table_name: str,
    policy_version: str,
    child_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
) -> dict:
    parent_links = await db.select_many(
        "family_links",
        {
            "member_id": f"eq.{child_id}",
            "member_role": "eq.child",
            "select": "parent_id",
            "limit": "1000",
        },
    )
    parent_ids = {row["parent_id"] for row in parent_links}
    records = await db.select_many(
        table_name,
        {
            "child_id": f"eq.{child_id}",
            "select": "actor_id,actor_role,consented,policy_version,updated_at",
            "limit": "1000",
        },
    )
    current_records = {
        row["actor_id"]: row
        for row in records
        if row["policy_version"] == policy_version
    }
    child_record = current_records.get(str(child_id))
    parent_records = [
        row
        for parent_id, row in current_records.items()
        if parent_id in parent_ids and row["actor_role"] == "parent" and row["consented"]
    ]
    parent_consented_at = max(
        (row["updated_at"] for row in parent_records),
        key=_session_datetime,
        default=None,
    )
    child_consented = bool(
        child_record
        and child_record["actor_role"] == "child"
        and child_record["consented"]
    )
    child_consented_at = child_record["updated_at"] if child_consented else None
    actor_record = current_records.get(actor_id)
    actor_consented = bool(
        actor_record
        and actor_record["actor_role"] == actor_role
        and actor_record["consented"]
    )
    parent_consented = bool(parent_records)
    return {
        "policy_version": policy_version,
        "actor_consented": actor_consented,
        "child_consented": child_consented,
        "child_consented_at": child_consented_at,
        "parent_consented": parent_consented,
        "parent_consented_at": parent_consented_at,
        "enabled": child_consented and parent_consented,
    }


async def _note_processing_consent_state(
    child_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
) -> dict:
    return await _consent_state(
        "note_processing_consents",
        NOTE_PROCESSING_POLICY_VERSION,
        child_id,
        actor_id,
        actor_role,
    )


async def _authenticity_signal_consent_state(
    child_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
) -> dict:
    return await _consent_state(
        "authenticity_signal_consents",
        AUTHENTICITY_SIGNAL_POLICY_VERSION,
        child_id,
        actor_id,
        actor_role,
    )


async def _set_consent(
    table_name: str,
    policy_version: str,
    child_id: uuid.UUID,
    user: AuthUser,
    consented: bool,
) -> dict:
    await db.upsert(
        table_name,
        {
            "child_id": str(child_id),
            "actor_id": user.id,
            "actor_role": user.role,
            "consented": consented,
            "policy_version": policy_version,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return await _consent_state(table_name, policy_version, child_id, user.id, user.role)


async def _set_note_processing_consent(
    child_id: uuid.UUID,
    user: AuthUser,
    consented: bool,
) -> dict:
    return await _set_consent(
        "note_processing_consents",
        NOTE_PROCESSING_POLICY_VERSION,
        child_id,
        user,
        consented,
    )


async def _set_authenticity_signal_consent(
    child_id: uuid.UUID,
    user: AuthUser,
    consented: bool,
) -> dict:
    return await _set_consent(
        "authenticity_signal_consents",
        AUTHENTICITY_SIGNAL_POLICY_VERSION,
        child_id,
        user,
        consented,
    )


async def _require_note_processing_consent(child_id: str) -> None:
    state = await _note_processing_consent_state(
        uuid.UUID(child_id),
        child_id,
        "child",
    )
    if not state["enabled"]:
        raise HTTPException(
            status_code=403,
            detail="Current child and parent consent is required",
        )


async def _require_authenticity_signal_consent(child_id: str) -> None:
    state = await _authenticity_signal_consent_state(
        uuid.UUID(child_id),
        child_id,
        "child",
    )
    if not state["enabled"]:
        raise HTTPException(
            status_code=403,
            detail="Current child and parent consent is required for answer signals",
        )


def _require_anthropic_configuration() -> None:
    if (
        settings.anthropic_api_key is None
        or not settings.anthropic_api_key.get_secret_value()
    ):
        raise HTTPException(status_code=503, detail="Quiz service is not configured")


async def _run_quiz_model(operation, *args):
    try:
        return await run_in_threadpool(operation, *args)
    except RuntimeError as exc:
        log.error("quiz model operation failed operation=%s", operation.__name__)
        raise HTTPException(status_code=502, detail="Quiz service unavailable") from exc


async def _quiz_response(quiz_record: dict, child_id: str) -> dict:
    quiz_id = quiz_record["id"]
    questions = await db.select_many(
        "quiz_questions",
        {
            "quiz_id": f"eq.{quiz_id}",
            "child_id": f"eq.{child_id}",
            "select": (
                "id,position,question_type,question_text,choices,rubric,answer_text,"
                "grading,score,answer_signals,answered_at"
            ),
            "order": "position.asc",
            "limit": "10",
        },
    )
    attempt = None
    if quiz_record["status"] == "completed":
        attempt = await db.select_one(
            "quiz_attempts",
            {
                "quiz_id": f"eq.{quiz_id}",
                "child_id": f"eq.{child_id}",
                "select": "score",
            },
        )
    return {
        "id": quiz_id,
        "session_id": quiz_record["session_id"],
        "status": quiz_record["status"],
        "questions": [
            {
                "id": question["id"],
                "position": question["position"],
                "question_type": question["question_type"],
                "question_text": question["question_text"],
                "choices": question["choices"],
                "answer_text": question["answer_text"],
                "grading": question["grading"],
                "score": question["score"],
                "rubric": question["rubric"] if question["answer_text"] is not None else None,
                "answer_signals": question.get("answer_signals"),
                "answered_at": question["answered_at"],
            }
            for question in questions
        ],
        "score": attempt["score"] if attempt else None,
        "created_at": quiz_record["created_at"],
        "completed_at": quiz_record["completed_at"],
    }


@app.get("/children", response_model=list[DashboardChildOut], dependencies=[Depends(ip_rate_limit)])
async def list_dashboard_children(
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    if user.role == "parent":
        parent_id = user.id
    else:
        viewer_link = await db.select_one(
            "family_links",
            {
                "member_id": f"eq.{user.id}",
                "member_role": "eq.sibling_viewer",
                "select": "parent_id",
            },
        )
        if not viewer_link:
            return []
        parent_id = viewer_link["parent_id"]

    links = await db.select_many(
        "family_links",
        {
            "parent_id": f"eq.{parent_id}",
            "member_role": "eq.child",
            "select": "member_id",
            "limit": str(MAX_MEMBERS),
        },
    )
    child_ids = [str(link["member_id"]) for link in links]
    if not child_ids:
        return []

    profiles = await db.select_many(
        "profiles",
        {
            "id": f"in.({','.join(child_ids)})",
            "select": "id,display_name",
            "order": "display_name.asc",
            "limit": str(MAX_MEMBERS),
        },
    )
    settings_rows = await db.select_many(
        "study_settings",
        {
            "child_id": f"in.({','.join(child_ids)})",
            "select": "child_id,duration_minutes",
            "limit": str(MAX_MEMBERS),
        },
    )
    durations = {row["child_id"]: row["duration_minutes"] for row in settings_rows}
    return [
        {
            "id": profile["id"],
            "display_name": profile["display_name"],
            "duration_minutes": durations.get(profile["id"]),
        }
        for profile in profiles
    ]


@app.get(
    "/children/{child_id}/note-processing-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_parent_note_processing_consent(
    child_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_parent_child(user.id, child_id)
    return await _note_processing_consent_state(child_id, user.id, user.role)


@app.post(
    "/children/{child_id}/note-processing-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def set_parent_note_processing_consent(
    child_id: uuid.UUID,
    body: NoteProcessingConsentIn,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    await _require_parent_child(user.id, child_id)
    return await _set_note_processing_consent(child_id, user, body.consented)


@app.get(
    "/me/note-processing-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_note_processing_consent(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    child_id = uuid.UUID(user.id)
    return await _note_processing_consent_state(child_id, user.id, user.role)


@app.post(
    "/me/note-processing-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def set_child_note_processing_consent(
    body: NoteProcessingConsentIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    child_id = uuid.UUID(user.id)
    return await _set_note_processing_consent(child_id, user, body.consented)


@app.get(
    "/children/{child_id}/authenticity-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_parent_authenticity_signal_consent(
    child_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_parent_child(user.id, child_id)
    return await _authenticity_signal_consent_state(child_id, user.id, user.role)


@app.post(
    "/children/{child_id}/authenticity-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def set_parent_authenticity_signal_consent(
    child_id: uuid.UUID,
    body: NoteProcessingConsentIn,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    await _require_parent_child(user.id, child_id)
    return await _set_authenticity_signal_consent(child_id, user, body.consented)


@app.get(
    "/me/authenticity-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_authenticity_signal_consent(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    child_id = uuid.UUID(user.id)
    return await _authenticity_signal_consent_state(child_id, user.id, user.role)


@app.post(
    "/me/authenticity-consent",
    response_model=NoteProcessingConsentOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def set_child_authenticity_signal_consent(
    body: NoteProcessingConsentIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    child_id = uuid.UUID(user.id)
    return await _set_authenticity_signal_consent(child_id, user, body.consented)


@app.get(
    "/children/{child_id}/overview",
    response_model=ChildOverviewOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_overview(
    child_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    await _require_family_child(user, child_id)
    profile = await db.select_one(
        "profiles",
        {"id": f"eq.{child_id}", "select": "id,display_name"},
    )
    if not profile:
        raise HTTPException(status_code=404, detail="Not found")

    setting = await db.select_one(
        "study_settings",
        {"child_id": f"eq.{child_id}", "select": "duration_minutes"},
    )
    session = await db.select_one(
        "sessions",
        {
            "child_id": f"eq.{child_id}",
            "status": "eq.active",
            "select": "id,started_at,planned_minutes,status,ended_at,violation_count,syllabus_text",
        },
    )
    session_history = await db.select_many(
        "sessions",
        {
            "child_id": f"eq.{child_id}",
            "status": "in.(completed,abandoned)",
            "select": "id,started_at,planned_minutes,status,ended_at,violation_count,syllabus_text",
            "order": "started_at.desc",
            "limit": "10",
        },
    )
    quiz_history = await db.select_many(
        "quiz_attempts",
        {
            "child_id": f"eq.{child_id}",
            "select": "id,session_id,score,created_at",
            "order": "created_at.desc",
            "limit": "20",
        },
    )
    events = await db.select_many(
        "events",
        {
            "child_id": f"eq.{child_id}",
            "select": "session_id,type,payload,created_at",
            "order": "created_at.desc",
            "limit": "20",
        },
    )
    alerts = await db.select_many(
        "session_alerts",
        {
            "child_id": f"eq.{child_id}",
            "select": "id,session_id,alert_type,detail,created_at,resolved_at",
            "order": "created_at.desc",
            "limit": "20",
        },
    )
    rules = await db.select_many(
        "site_rules",
        {
            "child_id": f"eq.{child_id}",
            "select": "id,domain,created_at",
            "order": "domain.asc",
            "limit": str(MAX_SITE_RULES),
        },
    )
    return {
        "child": {
            "id": profile["id"],
            "display_name": profile["display_name"],
            "duration_minutes": setting["duration_minutes"] if setting else None,
        },
        "active_session": session,
        "session_history": session_history,
        "quiz_history": quiz_history,
        "recent_events": events,
        "alerts": alerts,
        "site_rules": rules,
        "badges": await db.select_many(
            "badges",
            {
                "child_id": f"eq.{child_id}",
                "select": "id,badge_code,awarded_at",
                "order": "awarded_at.desc",
                "limit": "100",
            },
        ),
    }


async def _daily_report_for_child(child_id: uuid.UUID, report_date: date) -> dict:
    today_utc = datetime.now(timezone.utc).date()
    if report_date > today_utc:
        raise HTTPException(status_code=422, detail="Report date cannot be in the future")

    existing = await db.select_one(
        "daily_reports",
        {
            "child_id": f"eq.{child_id}",
            "report_date": f"eq.{report_date.isoformat()}",
            "select": "child_id,report_date,timezone,report,generated_at",
        },
    )
    if existing and report_date < today_utc:
        return existing
    if report_date < today_utc - timedelta(days=59):
        raise HTTPException(status_code=404, detail="Not found")

    await db.rpc(
        "generate_daily_report",
        {"p_child_id": str(child_id), "p_report_date": report_date.isoformat()},
    )
    report = await db.select_one(
        "daily_reports",
        {
            "child_id": f"eq.{child_id}",
            "report_date": f"eq.{report_date.isoformat()}",
            "select": "child_id,report_date,timezone,report,generated_at",
        },
    )
    if not report:
        raise HTTPException(status_code=502, detail="Daily report could not be loaded")
    return report


@app.get(
    "/children/{child_id}/daily-reports/{report_date}",
    response_model=DailyReportOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_daily_report(
    child_id: uuid.UUID,
    report_date: date,
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_family_child(user, child_id)
    return await _daily_report_for_child(child_id, report_date)


@app.get(
    "/me/daily-reports/{report_date}",
    response_model=DailyReportOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_own_daily_report(
    report_date: date,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    return await _daily_report_for_child(uuid.UUID(user.id), report_date)


@app.get(
    "/me/badges",
    response_model=list[BadgeOut],
    dependencies=[Depends(ip_rate_limit)],
)
async def get_own_badges(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    return await db.select_many(
        "badges",
        {
            "child_id": f"eq.{user.id}",
            "select": "id,badge_code,awarded_at",
            "order": "awarded_at.desc",
            "limit": "100",
        },
    )


@app.get(
    "/children/{child_id}/quiz-attempts/{attempt_id}",
    response_model=QuizAttemptDetailOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_quiz_attempt_detail(
    child_id: uuid.UUID,
    attempt_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_family_child(user, child_id)
    attempt = await db.select_one(
        "quiz_attempts",
        {
            "id": f"eq.{attempt_id}",
            "child_id": f"eq.{child_id}",
            "select": "id,session_id,score,created_at,rubric,authenticity",
        },
    )
    if not attempt:
        raise HTTPException(status_code=404, detail="Not found")
    if user.role != "parent":
        attempt["authenticity"] = None
    return attempt


@app.put(
    "/children/{child_id}/study-settings",
    response_model=StudySettingsOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def set_study_settings(
    child_id: uuid.UUID,
    body: StudySettingsIn,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("20/minute")),
):
    await _require_parent_child(user.id, child_id)
    setting = {
        "child_id": str(child_id),
        "duration_minutes": body.duration_minutes,
        "updated_by": user.id,
    }
    return await db.upsert("study_settings", setting)


@app.get("/site-rules", response_model=list[SiteRuleOut], dependencies=[Depends(ip_rate_limit)])
async def get_site_rules(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    return await db.select_many(
        "site_rules",
        {
            "child_id": f"eq.{user.id}",
            "select": "id,domain,created_at",
            "order": "domain.asc",
            "limit": str(MAX_SITE_RULES),
        },
    )


@app.get(
    "/children/{child_id}/site-rules",
    response_model=list[SiteRuleOut],
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_site_rules(
    child_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    await _require_family_child(user, child_id)
    return await db.select_many(
        "site_rules",
        {
            "child_id": f"eq.{child_id}",
            "select": "id,domain,created_at",
            "order": "domain.asc",
            "limit": str(MAX_SITE_RULES),
        },
    )


@app.post(
    "/children/{child_id}/site-rules",
    response_model=SiteRuleOut,
    status_code=201,
    dependencies=[Depends(ip_rate_limit)],
)
async def add_child_site_rule(
    child_id: uuid.UUID,
    body: SiteRuleIn,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_parent_child(user.id, child_id)
    rules = await db.select_many(
        "site_rules",
        {"child_id": f"eq.{child_id}", "select": "id", "limit": str(MAX_SITE_RULES)},
    )
    if len(rules) >= MAX_SITE_RULES:
        raise HTTPException(status_code=409, detail="Site rule limit reached")
    if await db.select_one(
        "site_rules",
        {"child_id": f"eq.{child_id}", "domain": f"eq.{body.domain}", "select": "id"},
    ):
        raise HTTPException(status_code=409, detail="Site rule already exists")
    return await db.insert(
        "site_rules",
        {"child_id": str(child_id), "domain": body.domain},
    )


@app.delete(
    "/children/{child_id}/site-rules/{domain}",
    status_code=204,
    dependencies=[Depends(ip_rate_limit)],
)
async def remove_child_site_rule(
    child_id: uuid.UUID,
    domain: str,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _require_parent_child(user.id, child_id)
    try:
        normalized_domain = normalize_domain(domain)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid domain") from exc
    removed = await db.delete(
        "site_rules",
        {"child_id": f"eq.{child_id}", "domain": f"eq.{normalized_domain}"},
    )
    if not removed:
        raise HTTPException(status_code=404, detail="Not found")


@app.get(
    "/children/{child_id}/alerts",
    response_model=list[SessionAlertOut],
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_alerts(
    child_id: uuid.UUID,
    user: AuthUser = Depends(require_role("parent", "sibling_viewer")),
    _: None = Depends(user_rate_limit("60/minute")),
):
    await _require_family_child(user, child_id)
    return await db.select_many(
        "session_alerts",
        {
            "child_id": f"eq.{child_id}",
            "select": "id,session_id,alert_type,detail,created_at,resolved_at",
            "order": "created_at.desc",
            "limit": "100",
        },
    )


def _session_datetime(value: str | datetime) -> datetime:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        log.error("invalid session timestamp")
        raise HTTPException(status_code=502, detail="Upstream error") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _session_expired(session: dict, now: datetime) -> bool:
    try:
        started_at = _session_datetime(session["started_at"])
        planned_minutes = int(session["planned_minutes"])
    except (KeyError, TypeError, ValueError) as exc:
        log.error("invalid session timer data")
        raise HTTPException(status_code=502, detail="Upstream error") from exc
    return started_at + timedelta(minutes=planned_minutes) <= now


def _used_study_time(sessions: list[dict], window_start: datetime, now: datetime) -> timedelta:
    used = timedelta()
    for session in sessions:
        try:
            started_at = _session_datetime(session["started_at"])
            planned_minutes = int(session["planned_minutes"])
            ended_at = _session_datetime(session["ended_at"]) if session.get("ended_at") else now
        except (KeyError, TypeError, ValueError) as exc:
            log.error("invalid session usage data")
            raise HTTPException(status_code=502, detail="Upstream error") from exc
        interval_start = max(started_at, window_start)
        interval_end = min(ended_at, now, started_at + timedelta(minutes=planned_minutes))
        if interval_end > interval_start:
            used += interval_end - interval_start
    return used


async def _active_session_for_child(child_id: str, session_id: uuid.UUID) -> dict:
    session = await db.select_one(
        "sessions",
        {
            "id": f"eq.{session_id}",
            "child_id": f"eq.{child_id}",
            "select": "id,planned_minutes,started_at,status,syllabus_text",
        },
    )
    if not session:
        raise HTTPException(status_code=404, detail="Not found")
    if session["status"] != "active":
        raise HTTPException(status_code=409, detail="Session is no longer active")
    now = datetime.now(timezone.utc)
    if _session_expired(session, now):
        await _complete_expired_session(child_id, str(session_id), now)
        raise HTTPException(status_code=409, detail="Study duration has elapsed")
    return session


async def _quiz_session_for_child(child_id: str, session_id: uuid.UUID) -> dict:
    session = await db.select_one(
        "sessions",
        {
            "id": f"eq.{session_id}",
            "child_id": f"eq.{child_id}",
            "select": "id,planned_minutes,started_at,status,syllabus_text",
        },
    )
    if not session:
        raise HTTPException(status_code=404, detail="Not found")
    if session["status"] == "active" and _session_expired(session, datetime.now(timezone.utc)):
        now = datetime.now(timezone.utc)
        await _complete_expired_session(child_id, str(session_id), now)
        session["status"] = "completed"
    if session["status"] not in {"active", "completed", "abandoned"}:
        raise HTTPException(status_code=409, detail="Session is not available for a quiz")
    return session


@app.get(
    "/me/quiz-session",
    response_model=SessionOut | None,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_child_quiz_session(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    session = await db.select_one(
        "sessions",
        {
            "child_id": f"eq.{user.id}",
            "status": "in.(active,completed,abandoned)",
            "select": "id,planned_minutes,started_at,syllabus_text,violation_count,status",
            "order": "started_at.desc",
            "limit": "1",
        },
    )
    if not session:
        return None
    if session.get("status") == "active" and _session_expired(session, datetime.now(timezone.utc)):
        now = datetime.now(timezone.utc)
        await _complete_expired_session(user.id, session["id"], now)
        session["status"] = "completed"
    return session


def _extract_note_text(filename: str, content: bytes) -> str:
    if PurePosixPath(filename).suffix.lower() != ".pdf":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=422, detail="Text files must use UTF-8 encoding") from exc
        text = clean_text(text)
    else:
        try:
            document = pymupdf.open(stream=content, filetype="pdf")
        except pymupdf.FileDataError as exc:
            raise HTTPException(status_code=422, detail="Invalid PDF file") from exc
        with document:
            if document.needs_pass:
                raise HTTPException(status_code=422, detail="Password-protected PDFs are not supported")
            if document.page_count > MAX_PDF_PAGES:
                raise HTTPException(status_code=413, detail="PDF exceeds the page limit")
            parts: list[str] = []
            total_chars = 0
            ocr_pages = 0
            for page in document:
                part = page.get_text()
                if not part.strip() and page.get_images():
                    ocr_pages += 1
                    if ocr_pages > MAX_OCR_PAGES:
                        raise HTTPException(
                            status_code=413,
                            detail="Scanned PDF exceeds the OCR page limit",
                        )
                    part = _ocr_pdf_page(page)
                total_chars += len(part)
                if total_chars > MAX_EXTRACTED_CHARS:
                    raise HTTPException(status_code=413, detail="Extracted text exceeds the size limit")
                parts.append(part)
            text = clean_text("\n".join(parts))

    if not text:
        raise HTTPException(
            status_code=422,
            detail="No readable text found",
        )
    if len(text) > MAX_EXTRACTED_CHARS:
        raise HTTPException(status_code=413, detail="Extracted text exceeds the size limit")
    return text


def _ocr_pdf_page(page: pymupdf.Page) -> str:
    from PIL import Image

    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        raise HTTPException(status_code=422, detail="Invalid scanned PDF page")
    scale = min(200 / 72, (MAX_OCR_PIXELS / page_area) ** 0.5)
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale),
        colorspace=pymupdf.csRGB,
        alpha=False,
    )
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    try:
        return pytesseract.image_to_string(
            image,
            lang="eng",
            timeout=OCR_TIMEOUT_SECONDS,
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise HTTPException(status_code=503, detail="OCR service is unavailable") from exc
    except pytesseract.TesseractError as exc:
        log.error("Tesseract failed to read a scanned PDF page")
        raise HTTPException(status_code=422, detail="Unable to read scanned PDF page") from exc
    except RuntimeError as exc:
        log.error("Tesseract timed out while reading a scanned PDF page")
        raise HTTPException(status_code=503, detail="OCR timed out") from exc


async def _complete_expired_session(child_id: str, session_id: str, ended_at: datetime) -> None:
    rows = await db.update(
        "sessions",
        {"id": f"eq.{session_id}", "child_id": f"eq.{child_id}", "status": "eq.active"},
        {"status": "completed", "ended_at": ended_at.isoformat()},
    )
    if rows:
        await db.insert(
            "audit_log",
            {
                "actor_id": child_id,
                "child_id": child_id,
                "action": "session_completed",
                "detail": {"session_id": session_id, "reason": "duration_elapsed"},
            },
        )


@app.post("/sessions/start", response_model=SessionOut, dependencies=[Depends(ip_rate_limit)])
async def start_session(
    body: SessionStartIn | None = None,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    """Server owns the timer: planned minutes come from the parent's setting, not the client."""
    now = datetime.now(timezone.utc)
    active = await db.select_one(
        "sessions",
        {
            "child_id": f"eq.{user.id}",
            "status": "eq.active",
            "select": "id,planned_minutes,started_at,syllabus_text,violation_count",
        },
    )
    if active:
        if not _session_expired(active, now):
            if body and not active.get("syllabus_text"):
                rows = await db.update(
                    "sessions",
                    {"id": f"eq.{active['id']}", "child_id": f"eq.{user.id}", "status": "eq.active"},
                    {"syllabus_text": body.syllabus_text},
                )
                if not rows:
                    raise HTTPException(status_code=409, detail="Session is no longer active")
                active["syllabus_text"] = body.syllabus_text
            elif body and active["syllabus_text"] != body.syllabus_text:
                raise HTTPException(status_code=409, detail="An active session already has a different syllabus")
            return active
        await _complete_expired_session(user.id, active["id"], now)

    if body is None:
        raise HTTPException(status_code=422, detail="A syllabus is required to start a session")
    setting = await db.select_one("study_settings", {"child_id": f"eq.{user.id}", "select": "duration_minutes"})
    if not setting:
        raise HTTPException(status_code=409, detail="No study duration set")
    window_start = now - timedelta(hours=24)
    recent_sessions = await db.select_many(
        "sessions",
        {
            "child_id": f"eq.{user.id}",
            "started_at": f"gte.{window_start.isoformat()}",
            "select": "started_at,ended_at,planned_minutes",
            "limit": "1000",
        },
    )
    if len(recent_sessions) == 1000:
        raise HTTPException(status_code=409, detail="Too many sessions in the last 24 hours")
    used = _used_study_time(recent_sessions, window_start, now)
    remaining_minutes = int((setting["duration_minutes"] * 60 - used.total_seconds()) // 60)
    if remaining_minutes < 5:
        raise HTTPException(status_code=409, detail="Study time for the last 24 hours has been used")

    row = await db.insert(
        "sessions",
        {
            "child_id": user.id,
            "planned_minutes": remaining_minutes,
            "status": "active",
            "syllabus_text": body.syllabus_text,
        },
    )
    await db.insert("audit_log", {"actor_id": user.id, "child_id": user.id, "action": "session_started"})
    return row


@app.post(
    "/sessions/notes",
    response_model=NoteUploadOut,
    status_code=201,
    dependencies=[Depends(ip_rate_limit)],
)
async def upload_note(
    session_id: uuid.UUID = Form(),
    file: UploadFile = File(),
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("5/minute")),
):
    session = await _active_session_for_child(user.id, session_id)
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="file too large")
    try:
        filename = check_upload(file.filename or "", content[:8], len(content))
    except ValueError as exc:
        status_code = 413 if str(exc) == "file too large" else 422
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    text = await run_in_threadpool(_extract_note_text, filename, content)
    tokenizer = await run_in_threadpool(load_tokenizer)
    chunks = await run_in_threadpool(chunk_text, text, tokenizer)
    embeddings = await run_in_threadpool(
        embed_passages,
        [chunk_embedding_text(chunk) for chunk in chunks],
    )
    suffix = PurePosixPath(filename).suffix.lower()
    content_type = {
        ".pdf": "application/pdf",
        ".txt": "text/plain",
        ".md": "text/markdown",
    }[suffix]
    storage_path = f"{user.id}/{uuid.uuid4().hex}_{filename}"
    await db.upload_storage_object("notes", storage_path, content, content_type)

    try:
        note = await db.insert(
            "notes",
            {
                "child_id": user.id,
                "session_id": str(session["id"]),
                "filename": filename,
                "storage_path": storage_path,
                "extracted_text": text,
            },
        )
    except Exception as exc:
        try:
            await db.delete_storage_object("notes", storage_path)
        except HTTPException as cleanup_error:
            log.error(
                "note metadata failed and storage cleanup failed status=%s",
                cleanup_error.status_code,
            )
            raise HTTPException(
                status_code=502,
                detail="Note upload could not be saved or cleaned up",
            ) from exc
        raise
    try:
        await db.insert_many(
            "note_chunks",
            [
                {
                    "note_id": note["id"],
                    "child_id": user.id,
                    "chunk_index": chunk.index,
                    "content": chunk.content,
                    "heading": chunk.heading,
                    "token_count": chunk.token_count,
                    "embedding": format_embedding(embedding),
                }
                for chunk, embedding in zip(chunks, embeddings, strict=True)
            ],
        )
    except Exception as exc:
        cleanup_failed = False
        try:
            await db.delete(
                "notes",
                {"id": f"eq.{note['id']}", "child_id": f"eq.{user.id}"},
            )
        except Exception:
            cleanup_failed = True
            log.exception("note metadata cleanup failed after chunk indexing error")
        try:
            await db.delete_storage_object("notes", storage_path)
        except Exception:
            cleanup_failed = True
            log.exception("note storage cleanup failed after chunk indexing error")
        if cleanup_failed:
            raise HTTPException(
                status_code=502,
                detail="Note indexing failed and cleanup was incomplete",
            ) from exc
        raise
    return {
        "id": note["id"],
        "filename": filename,
        "extracted_chars": len(text),
        "chunk_count": len(chunks),
        "created_at": note["created_at"],
    }


@app.post(
    "/sessions/{session_id}/notes/search",
    response_model=NoteSearchOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def search_session_notes(
    session_id: uuid.UUID,
    body: NoteSearchIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("20/minute")),
):
    await _active_session_for_child(user.id, session_id)
    corpus = await db.rpc(
        "get_session_note_chunk_corpus",
        {
            "p_child_id": user.id,
            "p_session_id": str(session_id),
            "p_limit": MAX_SESSION_NOTE_CHUNKS,
        },
    )
    if corpus and corpus[0]["total_count"] > MAX_SESSION_NOTE_CHUNKS:
        raise HTTPException(status_code=409, detail="Too many note chunks for one search")
    if not corpus:
        return {"chunks": []}

    query_embedding = await run_in_threadpool(embed_query, body.query)
    dense_chunks = await db.rpc(
        "search_note_chunks",
        {
            "p_child_id": user.id,
            "p_session_id": str(session_id),
            "p_embedding": format_embedding(query_embedding),
            "p_limit": RETRIEVAL_CANDIDATES,
        },
    )
    results = await run_in_threadpool(hybrid_search, body.query, dense_chunks, corpus)
    return {"chunks": results}


async def _quiz_source_chunks(child_id: str, session_id: uuid.UUID, syllabus: str) -> list[dict]:
    corpus = await db.rpc(
        "get_session_note_chunk_corpus",
        {
            "p_child_id": child_id,
            "p_session_id": str(session_id),
            "p_limit": MAX_SESSION_NOTE_CHUNKS,
        },
    )
    if corpus and corpus[0]["total_count"] > MAX_SESSION_NOTE_CHUNKS:
        raise HTTPException(status_code=409, detail="Too many note chunks for one quiz")
    if not corpus:
        raise HTTPException(status_code=409, detail="Upload notes before starting a quiz")

    query = syllabus[:300]
    query_embedding = await run_in_threadpool(embed_query, query)
    dense_chunks = await db.rpc(
        "search_note_chunks",
        {
            "p_child_id": child_id,
            "p_session_id": str(session_id),
            "p_embedding": format_embedding(query_embedding),
            "p_limit": RETRIEVAL_CANDIDATES,
        },
    )
    return await run_in_threadpool(hybrid_search, query, dense_chunks, corpus)


async def _store_question(
    quiz_id: str,
    child_id: str,
    position: int,
    question_type: str,
    question_text: str,
    choices: list[str],
    answer_key: str | None,
    rubric: list[str],
    citations: list[dict],
    chunks: list[dict],
    follow_up_to: str | None = None,
) -> dict:
    source_by_key = {
        (str(chunk["note_id"]), int(chunk["chunk_index"])): chunk
        for chunk in chunks
    }
    source_rows = []
    for citation in citations:
        source = source_by_key.get(
            (citation["note_id"], int(citation["chunk_index"]))
        )
        if source is None:
            raise HTTPException(status_code=502, detail="Quiz citation is unavailable")
        source_rows.append(
            {
                "child_id": child_id,
                "note_id": citation["note_id"],
                "chunk_index": citation["chunk_index"],
                "source_quote": citation["quote"],
            }
        )
    row = await db.insert(
        "quiz_questions",
        {
            "quiz_id": quiz_id,
            "child_id": child_id,
            "position": position,
            "question_type": question_type,
            "question_text": question_text,
            "choices": choices,
            "answer_key": answer_key,
            "rubric": rubric,
            "citations_snapshot": citations,
            "follow_up_to": follow_up_to,
        },
    )
    for source_row in source_rows:
        source_row["question_id"] = row["id"]
    try:
        await db.insert_many("question_chunks", source_rows)
    except Exception as exc:
        try:
            await db.delete(
                "quiz_questions",
                {"id": f"eq.{row['id']}", "child_id": f"eq.{child_id}"},
            )
        except Exception as cleanup_error:
            log.exception("question citation cleanup failed after persistence error")
            raise HTTPException(
                status_code=502,
                detail="Question citations could not be saved or cleaned up",
            ) from cleanup_error
        raise
    return row


@app.get(
    "/sessions/{session_id}/quiz",
    response_model=QuizOut | None,
    dependencies=[Depends(ip_rate_limit)],
)
async def get_session_quiz(
    session_id: uuid.UUID,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    await _quiz_session_for_child(user.id, session_id)
    await _require_note_processing_consent(user.id)
    quiz_record = await db.select_one(
        "quizzes",
        {
            "session_id": f"eq.{session_id}",
            "child_id": f"eq.{user.id}",
            "select": "id,session_id,status,created_at,completed_at",
        },
    )
    if not quiz_record:
        return None
    return await _quiz_response(quiz_record, user.id)


@app.post(
    "/sessions/{session_id}/quiz",
    response_model=QuizOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def create_session_quiz(
    session_id: uuid.UUID,
    response: Response,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("2/hour")),
):
    session = await _quiz_session_for_child(user.id, session_id)
    await _require_note_processing_consent(user.id)
    existing_quiz = await db.select_one(
        "quizzes",
        {
            "session_id": f"eq.{session_id}",
            "child_id": f"eq.{user.id}",
            "select": "id,session_id,status,created_at,completed_at",
        },
    )
    if existing_quiz:
        return await _quiz_response(existing_quiz, user.id)
    _require_anthropic_configuration()
    syllabus = session.get("syllabus_text")
    if not syllabus:
        raise HTTPException(status_code=409, detail="Session syllabus is required")
    chunks = await _quiz_source_chunks(user.id, session_id, syllabus)
    if not chunks:
        raise HTTPException(status_code=409, detail="No relevant note passages were found")

    await _require_note_processing_consent(user.id)
    generated = await _run_quiz_model(
        quiz_service.generate_questions,
        syllabus,
        chunks,
    )
    await _require_note_processing_consent(user.id)
    supported_indices = await _run_quiz_model(
        quiz_service.verify_questions,
        generated.questions,
        chunks,
    )
    verified_questions = [
        question for index, question in enumerate(generated.questions)
        if index in supported_indices
    ]
    kinds = [question.kind for question in verified_questions]
    if kinds.count("multiple_choice") < 2 or not kinds.count("descriptive"):
        raise HTTPException(
            status_code=502,
            detail="Grounded quiz generation did not produce both question types",
        )

    quiz_record = await db.insert(
        "quizzes",
        {
            "child_id": user.id,
            "session_id": str(session_id),
            "status": "in_progress",
        },
    )
    try:
        for position, question in enumerate(verified_questions):
            await _store_question(
                quiz_record["id"],
                user.id,
                position,
                question.kind,
                question.question_text,
                question.choices,
                question.answer_key,
                question.rubric,
                [item.model_dump(mode="json") for item in question.citations],
                chunks,
            )
    except Exception as exc:
        try:
            await db.delete(
                "quizzes",
                {"id": f"eq.{quiz_record['id']}", "child_id": f"eq.{user.id}"},
            )
        except Exception as cleanup_error:
            log.exception("quiz cleanup failed after question persistence error")
            raise HTTPException(
                status_code=502,
                detail="Quiz could not be saved or cleaned up",
            ) from cleanup_error
        raise

    saved = await db.select_one(
        "quizzes",
        {
            "id": f"eq.{quiz_record['id']}",
            "child_id": f"eq.{user.id}",
            "select": "id,session_id,status,created_at,completed_at",
        },
    )
    if not saved:
        raise HTTPException(status_code=502, detail="Quiz could not be loaded")
    response.status_code = 201
    return await _quiz_response(saved, user.id)


async def _ensure_quiz_follow_up(quiz_record: dict, child_id: str) -> None:
    quiz_id = quiz_record["id"]
    questions = await db.select_many(
        "quiz_questions",
        {
            "quiz_id": f"eq.{quiz_id}",
            "child_id": f"eq.{child_id}",
            "select": (
                "id,position,question_type,question_text,rubric,answer_text,"
                "citations_snapshot,follow_up_to"
            ),
            "order": "position.asc",
            "limit": "10",
        },
    )
    if any(question["question_type"] == "follow_up" for question in questions):
        return
    initial_questions = [question for question in questions if question["position"] < 4]
    if not initial_questions or any(question["answer_text"] is None for question in initial_questions):
        return
    answered_descriptive = [
        question for question in initial_questions
        if question["question_type"] == "descriptive" and question["answer_text"]
    ]
    if not answered_descriptive:
        raise HTTPException(status_code=409, detail="Quiz has no descriptive answer for follow-up")
    selected = secrets.choice(answered_descriptive)
    source_rows = await db.select_many(
        "question_chunks",
        {
            "question_id": f"eq.{selected['id']}",
            "child_id": f"eq.{child_id}",
            "select": "note_id,chunk_index",
            "limit": "3",
        },
    )
    source_chunks = []
    for source in source_rows:
        chunk = await db.select_one(
            "note_chunks",
            {
                "note_id": f"eq.{source['note_id']}",
                "chunk_index": f"eq.{source['chunk_index']}",
                "child_id": f"eq.{child_id}",
                "select": "note_id,chunk_index,heading,content",
            },
        )
        if chunk:
            source_chunks.append(chunk)
    if not source_chunks:
        raise HTTPException(status_code=409, detail="Source notes are no longer available")

    await _require_note_processing_consent(child_id)
    _require_anthropic_configuration()
    follow_up = await _run_quiz_model(
        quiz_service.generate_follow_up,
        selected["question_text"],
        selected["answer_text"],
        source_chunks,
    )
    generated_follow_up = quiz_service.GeneratedQuestion(
        kind="descriptive",
        question_text=follow_up.question_text,
        rubric=follow_up.rubric,
        citations=follow_up.citations,
    )
    await _require_note_processing_consent(child_id)
    supported = await _run_quiz_model(
        quiz_service.verify_questions,
        [generated_follow_up],
        source_chunks,
    )
    if supported != {0}:
        raise HTTPException(status_code=502, detail="Follow-up question was not supported by notes")
    await _store_question(
        quiz_id,
        child_id,
        4,
        "follow_up",
        follow_up.question_text,
        [],
        None,
        follow_up.rubric,
        [item.model_dump(mode="json") for item in follow_up.citations],
        source_chunks,
        follow_up_to=selected["id"],
    )


async def _complete_quiz_if_ready(quiz_record: dict, child_id: str) -> None:
    quiz_id = quiz_record["id"]
    questions = await db.select_many(
        "quiz_questions",
        {
            "quiz_id": f"eq.{quiz_id}",
            "child_id": f"eq.{child_id}",
            "select": (
                "id,question_type,question_text,rubric,citations_snapshot,answer_text,"
                "grading,score,answer_signals,position,answered_at"
            ),
            "order": "position.asc",
            "limit": "10",
        },
    )
    if (
        not questions
        or not any(question["question_type"] == "follow_up" for question in questions)
        or any(question["answer_text"] is None for question in questions)
    ):
        return
    attempt = await db.select_one(
        "quiz_attempts",
        {
            "quiz_id": f"eq.{quiz_id}",
            "child_id": f"eq.{child_id}",
            "select": "id",
        },
    )
    if not attempt:
        scores = [float(question["score"]) for question in questions]
        score = round(sum(scores) / len(scores), 2)
        snapshot = {
            "questions": [
                {
                    "question_type": question["question_type"],
                    "question_text": question["question_text"],
                    "rubric": question["rubric"],
                    "citations": question["citations_snapshot"],
                    "answer_text": question["answer_text"],
                    "grading": question["grading"],
                    "score": question["score"],
                }
                for question in questions
            ]
        }
        answer_signals = [
            {
                "question_position": question["position"],
                "question_type": question["question_type"],
                **question["answer_signals"],
            }
            for question in questions
            if question.get("answer_signals")
        ]
        await db.insert(
            "quiz_attempts",
            {
                "quiz_id": quiz_id,
                "child_id": child_id,
                "session_id": quiz_record["session_id"],
                "score": score,
                "rubric": snapshot,
                "authenticity": (
                    {"status": "evidence_only", "answer_signals": answer_signals}
                    if answer_signals
                    else None
                ),
            },
        )
    rows = await db.update(
        "quizzes",
        {"id": f"eq.{quiz_id}", "child_id": f"eq.{child_id}"},
        {"status": "completed", "completed_at": datetime.now(timezone.utc).isoformat()},
    )
    if not rows:
        raise HTTPException(status_code=409, detail="Quiz is no longer available")


@app.post(
    "/quizzes/{quiz_id}/questions/{question_id}/answer",
    response_model=QuizOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def answer_quiz_question(
    quiz_id: uuid.UUID,
    question_id: uuid.UUID,
    body: QuizAnswerIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("30/minute")),
):
    quiz_record = await db.select_one(
        "quizzes",
        {
            "id": f"eq.{quiz_id}",
            "child_id": f"eq.{user.id}",
            "select": "id,session_id,status,created_at,completed_at",
        },
    )
    if not quiz_record:
        raise HTTPException(status_code=404, detail="Not found")
    if quiz_record["status"] != "in_progress":
        raise HTTPException(status_code=409, detail="Quiz is already complete")
    await _quiz_session_for_child(user.id, uuid.UUID(quiz_record["session_id"]))
    await _require_note_processing_consent(user.id)

    question = await db.select_one(
        "quiz_questions",
        {
            "id": f"eq.{question_id}",
            "quiz_id": f"eq.{quiz_id}",
            "child_id": f"eq.{user.id}",
            "select": (
                "id,question_type,question_text,choices,answer_key,rubric,"
                "answer_text,grading,score,answer_signals"
            ),
        },
    )
    if not question:
        raise HTTPException(status_code=404, detail="Not found")

    answer = body.answer
    answer_signals = None
    if body.answer_signals is not None:
        if question["question_type"] == "multiple_choice":
            raise HTTPException(
                status_code=422,
                detail="Answer signals are only accepted for written answers",
            )
        await _require_authenticity_signal_consent(user.id)
        answer_signals = body.answer_signals.model_dump()
        answer_signals["answer_length"] = len(answer)

    if question["answer_text"] is not None:
        if question["answer_text"] != answer:
            raise HTTPException(status_code=409, detail="Question already answered")
    else:
        if question["question_type"] == "multiple_choice":
            if answer not in question["choices"]:
                raise HTTPException(status_code=422, detail="Select one of the listed choices")
            correct = answer == question["answer_key"]
            grading = {"correct": correct}
            score = 100.0 if correct else 0.0
        else:
            _require_anthropic_configuration()
            await _require_note_processing_consent(user.id)
            grade = await _run_quiz_model(
                quiz_service.grade_answer,
                question["rubric"],
                answer,
            )
            grading = grade
            score = grade["score"]
        rows = await db.update(
            "quiz_questions",
            {
                "id": f"eq.{question_id}",
                "quiz_id": f"eq.{quiz_id}",
                "child_id": f"eq.{user.id}",
                "answer_text": "is.null",
            },
            {
                "answer_text": answer,
                "answer_signals": answer_signals,
                "grading": grading,
                "score": score,
                "answered_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        if not rows:
            raise HTTPException(status_code=409, detail="Question was answered concurrently")

    await _ensure_quiz_follow_up(quiz_record, user.id)
    await _complete_quiz_if_ready(quiz_record, user.id)
    refreshed = await db.select_one(
        "quizzes",
        {
            "id": f"eq.{quiz_id}",
            "child_id": f"eq.{user.id}",
            "select": "id,session_id,status,created_at,completed_at",
        },
    )
    if not refreshed:
        raise HTTPException(status_code=502, detail="Quiz could not be loaded")
    return await _quiz_response(refreshed, user.id)


@app.post(
    "/sessions/end",
    response_model=SessionEndOut,
    dependencies=[Depends(ip_rate_limit)],
)
async def end_session(
    body: SessionEndIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    session = await db.select_one(
        "sessions",
        {
            "id": f"eq.{body.session_id}",
            "child_id": f"eq.{user.id}",
            "select": "id,planned_minutes,started_at,status,ended_at",
        },
    )
    if not session:
        raise HTTPException(status_code=404, detail="Not found")
    if session["status"] in {"completed", "abandoned"}:
        return {"id": body.session_id, "status": session["status"], "ended_at": session["ended_at"]}
    if session["status"] != "active":
        raise HTTPException(status_code=404, detail="Not found")

    ended_at = datetime.now(timezone.utc)
    status = "completed" if _session_expired(session, ended_at) else "abandoned"
    rows = await db.update(
        "sessions",
        {
            "id": f"eq.{body.session_id}",
            "child_id": f"eq.{user.id}",
            "status": "eq.active",
        },
        {"status": status, "ended_at": ended_at.isoformat()},
    )
    if not rows:
        current = await db.select_one(
            "sessions",
            {
                "id": f"eq.{body.session_id}",
                "child_id": f"eq.{user.id}",
                "select": "status,ended_at",
            },
        )
        if current and current["status"] in {"completed", "abandoned"}:
            return {"id": body.session_id, "status": current["status"], "ended_at": current["ended_at"]}
        raise HTTPException(status_code=404, detail="Not found")
    await db.insert(
        "audit_log",
        {
            "actor_id": user.id,
            "child_id": user.id,
            "action": "session_" + status,
            "detail": {"session_id": str(body.session_id), "reason": "child_ended"},
        },
    )
    return {"id": body.session_id, "status": status, "ended_at": ended_at}


@app.post("/events", status_code=202, dependencies=[Depends(ip_rate_limit)])
async def ingest_event(
    body: EventIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("120/minute")),
):
    await _active_session_for_child(user.id, body.session_id)
    if body.type == "violation":
        rules = await db.select_many(
            "site_rules",
            {"child_id": f"eq.{user.id}", "select": "domain", "limit": str(MAX_SITE_RULES)},
        )
        domain = body.payload["domain"]
        if not any(domain == rule["domain"] or domain.endswith(f".{rule['domain']}") for rule in rules):
            raise HTTPException(status_code=422, detail="Violation does not match a configured block rule")
    await db.insert(
        "events",
        {"child_id": user.id, "session_id": str(body.session_id), "type": body.type, "payload": body.payload},
    )
    if body.type == "violation":
        session = await db.select_one(
            "sessions",
            {"id": f"eq.{body.session_id}", "child_id": f"eq.{user.id}", "select": "violation_count"},
        )
        if not session:
            raise HTTPException(status_code=502, detail="Upstream error")
        return {
            "ok": True,
            "violation_count": session["violation_count"],
            "parent_alert_created": session["violation_count"] == 3,
        }
    return {"ok": True}


MAX_MEMBERS = 10


@app.post("/members", response_model=MemberCreated, status_code=201, dependencies=[Depends(ip_rate_limit)])
async def create_member(
    body: MemberCreate,
    user: AuthUser = Depends(require_role("parent")),
    _: None = Depends(user_rate_limit("5/minute")),
):
    """A parent creates a child or sibling-viewer account. The server picks the role and
    generates the password; the password is returned once and never stored or logged."""
    existing = await db.select_many(
        "family_links", {"parent_id": f"eq.{user.id}", "select": "member_id", "limit": str(MAX_MEMBERS)}
    )
    if len(existing) >= MAX_MEMBERS:
        raise HTTPException(status_code=409, detail="Member limit reached")

    password = secrets.token_urlsafe(12)
    email = body.email.lower()
    member_id = await admin.create_auth_user(email, password, body.member_role, body.display_name)
    try:
        # The signup trigger can run before Supabase writes app_metadata, so the profile may start
        # with the default role. Set it explicitly (the server decides) and confirm it took effect.
        rows = await db.update(
            "profiles", {"id": f"eq.{member_id}"}, {"role": body.member_role, "display_name": body.display_name}
        )
        if not rows or rows[0].get("role") != body.member_role:
            log.error("profile role could not be set for a new member")
            raise HTTPException(status_code=502, detail="Upstream error")
        await db.insert("family_links", {"parent_id": user.id, "member_id": member_id, "member_role": body.member_role})
        await db.insert(
            "audit_log",
            {
                "actor_id": user.id,
                "child_id": member_id if body.member_role == "child" else None,
                "action": "member_created",
                "detail": {"member_id": member_id, "member_role": body.member_role},
            },
        )
    except Exception:
        await admin.delete_auth_user(member_id)  # roll back: never leave a half-created account
        raise
    return MemberCreated(
        id=member_id,
        member_role=body.member_role,
        email=email,
        display_name=body.display_name,
        temporary_password=password,
    )