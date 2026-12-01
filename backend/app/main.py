import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

import pymupdf
import pytesseract
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import admin, db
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
    CurrentUserOut,
    DashboardChildOut,
    MemberCreate,
    MemberCreated,
    MAX_EXTRACTED_CHARS,
    MAX_PDF_PAGES,
    MAX_UPLOAD_BYTES,
    NoteProcessingConsentIn,
    NoteProcessingConsentOut,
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
NOTE_PROCESSING_POLICY_VERSION = "anthropic-note-processing-v1"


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


async def _note_processing_consent_state(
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
        "note_processing_consents",
        {
            "child_id": f"eq.{child_id}",
            "select": "actor_id,actor_role,consented,policy_version,updated_at",
            "limit": "1000",
        },
    )
    current_records = {
        row["actor_id"]: row
        for row in records
        if row["policy_version"] == NOTE_PROCESSING_POLICY_VERSION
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
        "policy_version": NOTE_PROCESSING_POLICY_VERSION,
        "actor_consented": actor_consented,
        "child_consented": child_consented,
        "child_consented_at": child_consented_at,
        "parent_consented": parent_consented,
        "parent_consented_at": parent_consented_at,
        "enabled": child_consented and parent_consented,
    }


async def _set_note_processing_consent(
    child_id: uuid.UUID,
    user: AuthUser,
    consented: bool,
) -> dict:
    await db.upsert(
        "note_processing_consents",
        {
            "child_id": str(child_id),
            "actor_id": user.id,
            "actor_role": user.role,
            "consented": consented,
            "policy_version": NOTE_PROCESSING_POLICY_VERSION,
        },
    )
    return await _note_processing_consent_state(child_id, user.id, user.role)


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
    }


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
            "select": "id,planned_minutes,started_at,status",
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