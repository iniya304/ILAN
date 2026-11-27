import logging
import secrets
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import admin, db
from .config import get_settings
from .schemas import EventIn, MemberCreate, MemberCreated, SessionOut
from .security import AuthUser, ip_rate_limit, require_role, user_rate_limit

settings = get_settings()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ilan")
is_prod = settings.environment == "production"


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
    allow_methods=["GET", "POST"],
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


@app.post("/sessions/start", response_model=SessionOut, dependencies=[Depends(ip_rate_limit)])
async def start_session(
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("10/minute")),
):
    """Server owns the timer: planned minutes come from the parent's setting, not the client."""
    setting = await db.select_one("study_settings", {"child_id": f"eq.{user.id}", "select": "duration_minutes"})
    if not setting:
        raise HTTPException(status_code=409, detail="No study duration set")
    if await db.select_one("sessions", {"child_id": f"eq.{user.id}", "status": "eq.active", "select": "id"}):
        raise HTTPException(status_code=409, detail="A session is already active")
    row = await db.insert(
        "sessions",
        {"child_id": user.id, "planned_minutes": setting["duration_minutes"], "status": "active"},
    )
    await db.insert("audit_log", {"actor_id": user.id, "child_id": user.id, "action": "session_started"})
    return row


@app.post("/events", status_code=202, dependencies=[Depends(ip_rate_limit)])
async def ingest_event(
    body: EventIn,
    user: AuthUser = Depends(require_role("child")),
    _: None = Depends(user_rate_limit("120/minute")),
):
    # Ownership check: a child can only write to their own active session.
    session = await db.select_one(
        "sessions",
        {"id": f"eq.{body.session_id}", "child_id": f"eq.{user.id}", "status": "eq.active", "select": "id"},
    )
    if not session:
        raise HTTPException(status_code=404, detail="Not found")  # same answer for "not yours" and "missing"
    await db.insert(
        "events",
        {"child_id": user.id, "session_id": str(body.session_id), "type": body.type, "payload": body.payload},
    )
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