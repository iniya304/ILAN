"""Input validation. Reject unknown fields, cap sizes, restrict types. Pydantic types
(UUID, Literal, int ranges) also make PostgREST filter values injection-safe."""
import json
import os
import re
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def clean_text(value: str) -> str:
    return _CONTROL.sub("", value).strip()


def normalize_domain(value: str) -> str:
    domain = value.strip().rstrip(".").lower()
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("invalid domain") from exc
    labels = domain.split(".")
    if (
        len(domain) > 253
        or len(labels) < 2
        or any(len(label) > 63 or not _DOMAIN_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("invalid domain")
    return domain


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TabPayload(StrictModel):
    url: str = Field(max_length=2048, pattern=r"^https?://")
    title: str = Field(default="", max_length=300)
    relevance_score: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    relevance_model: Literal["Xenova/all-MiniLM-L6-v2"] | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v: str) -> str:
        return clean_text(v)

    @model_validator(mode="after")
    def _paired_relevance_fields(self):
        if (self.relevance_score is None) != (self.relevance_model is None):
            raise ValueError("relevance score and model must be supplied together")
        return self


class HeartbeatPayload(StrictModel):
    client_time: str | None = Field(
        default=None,
        max_length=24,
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$",
    )


class EventIn(StrictModel):
    session_id: UUID
    type: Literal["tab_change", "violation", "heartbeat"]
    payload: dict = Field(default_factory=dict)

    @field_validator("payload")
    @classmethod
    def _small_payload(cls, v: dict) -> dict:
        if len(json.dumps(v)) > 4096:
            raise ValueError("payload too large")
        return v

    @model_validator(mode="after")
    def _typed_payload(self):
        if self.type == "tab_change":
            self.payload = TabPayload.model_validate(self.payload).model_dump(exclude_none=True)
        elif self.type == "violation":
            self.payload = ViolationPayload.model_validate(self.payload).model_dump()
        else:
            self.payload = HeartbeatPayload.model_validate(self.payload).model_dump(exclude_none=True)
        return self


class ViolationPayload(StrictModel):
    domain: str = Field(min_length=1, max_length=253)

    @field_validator("domain")
    @classmethod
    def _normalize_domain(cls, value: str) -> str:
        return normalize_domain(value)


class SessionOut(BaseModel):
    id: UUID
    planned_minutes: int
    started_at: datetime
    syllabus_text: str | None = None
    violation_count: int = 0


class SessionStartIn(StrictModel):
    syllabus_text: str = Field(min_length=1, max_length=2000)

    @field_validator("syllabus_text")
    @classmethod
    def _clean_syllabus(cls, value: str) -> str:
        value = clean_text(value)
        if not value:
            raise ValueError("syllabus_text is empty")
        return value


class SessionEndIn(StrictModel):
    session_id: UUID


class SessionEndOut(BaseModel):
    id: UUID
    status: Literal["completed", "abandoned"]
    ended_at: datetime


class StudySettingsIn(StrictModel):
    duration_minutes: int = Field(ge=5, le=480)


class StudySettingsOut(BaseModel):
    child_id: UUID
    duration_minutes: int
    updated_at: datetime


class NoteUploadOut(BaseModel):
    id: UUID
    filename: str
    extracted_chars: int
    chunk_count: int
    created_at: datetime


class NoteSearchIn(StrictModel):
    query: str = Field(min_length=1, max_length=300)

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        value = clean_text(value)
        if not value:
            raise ValueError("query is empty")
        return value


class RetrievedNoteChunkOut(BaseModel):
    note_id: UUID
    chunk_index: int
    heading: str | None
    content: str


class NoteSearchOut(BaseModel):
    chunks: list[RetrievedNoteChunkOut]


class NoteProcessingConsentIn(StrictModel):
    consented: bool


class NoteProcessingConsentOut(BaseModel):
    policy_version: str
    actor_consented: bool
    child_consented: bool
    child_consented_at: datetime | None
    parent_consented: bool
    parent_consented_at: datetime | None
    enabled: bool


class AnswerSignalsIn(StrictModel):
    input_duration_ms: int = Field(ge=0, le=3_600_000)
    keypress_count: int = Field(ge=0, le=10_000)
    correction_count: int = Field(ge=0, le=4_000)
    paste_count: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _corrections_are_keypresses(self):
        if self.correction_count > self.keypress_count:
            raise ValueError("correction_count cannot exceed keypress_count")
        return self


class AnswerSignalsOut(AnswerSignalsIn):
    answer_length: int = Field(ge=0, le=4000)


class QuizAnswerIn(StrictModel):
    answer: str = Field(min_length=1, max_length=4000)
    answer_signals: AnswerSignalsIn | None = None

    @field_validator("answer")
    @classmethod
    def _clean_answer(cls, value: str) -> str:
        value = clean_text(value)
        if not value:
            raise ValueError("answer is empty")
        return value


class QuizQuestionOut(BaseModel):
    id: UUID
    position: int
    question_type: Literal["multiple_choice", "descriptive", "follow_up"]
    question_text: str
    choices: list[str]
    answer_text: str | None
    grading: dict | None
    score: float | None
    rubric: list[str] | None = None
    answer_signals: AnswerSignalsOut | None = None
    answered_at: datetime | None


class QuizOut(BaseModel):
    id: UUID
    session_id: UUID
    status: Literal["in_progress", "completed"]
    questions: list[QuizQuestionOut]
    score: float | None
    created_at: datetime
    completed_at: datetime | None


class SiteRuleIn(StrictModel):
    domain: str = Field(min_length=1, max_length=253)

    @field_validator("domain")
    @classmethod
    def _normalize_domain(cls, value: str) -> str:
        return normalize_domain(value)


class SiteRuleOut(BaseModel):
    id: UUID
    domain: str
    created_at: datetime


class SessionAlertOut(BaseModel):
    id: UUID
    session_id: UUID | None
    alert_type: Literal["violation_threshold", "missed_heartbeat"]
    detail: dict
    created_at: datetime
    resolved_at: datetime | None


class CurrentUserOut(BaseModel):
    id: UUID
    role: Literal["parent", "sibling_viewer", "child"]


class DashboardChildOut(BaseModel):
    id: UUID
    display_name: str | None
    duration_minutes: int | None


class DashboardSessionOut(BaseModel):
    id: UUID
    started_at: datetime
    planned_minutes: int
    status: Literal["active", "completed", "abandoned"]
    ended_at: datetime | None
    violation_count: int
    syllabus_text: str | None = None


class DashboardQuizOut(BaseModel):
    id: UUID
    session_id: UUID | None
    score: float | None
    created_at: datetime


class BadgeOut(BaseModel):
    id: UUID
    badge_code: Literal[
        "first_completed_session",
        "three_day_streak",
        "seven_day_streak",
    ]
    awarded_at: datetime


class DailyReportOut(BaseModel):
    child_id: UUID
    report_date: date
    timezone: Literal["UTC"]
    report: dict
    generated_at: datetime


class QuizAttemptDetailOut(DashboardQuizOut):
    rubric: dict | None
    authenticity: dict | None = None


class DashboardEventOut(BaseModel):
    session_id: UUID
    type: Literal["tab_change", "violation", "heartbeat", "paste", "quiz_answer_meta"]
    payload: dict
    created_at: datetime


class ChildOverviewOut(BaseModel):
    child: DashboardChildOut
    active_session: DashboardSessionOut | None
    session_history: list[DashboardSessionOut]
    quiz_history: list[DashboardQuizOut]
    recent_events: list[DashboardEventOut]
    alerts: list[SessionAlertOut]
    site_rules: list[SiteRuleOut]
    badges: list[BadgeOut] = Field(default_factory=list)


class SyllabusIn(StrictModel):
    session_id: UUID
    topics: str = Field(min_length=1, max_length=2000)

    @field_validator("topics")
    @classmethod
    def _clean(cls, v: str) -> str:
        return clean_text(v)


class MemberCreate(StrictModel):
    """A parent creates a child or sibling-viewer account. The role is chosen by the parent
    through this endpoint only; it is never accepted from the person being created."""

    member_role: Literal["child", "sibling_viewer"]
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=60)

    @field_validator("display_name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        v = clean_text(v)
        if not v:
            raise ValueError("display_name is empty")
        return v


class MemberCreated(BaseModel):
    id: UUID
    member_role: str
    email: str
    display_name: str
    temporary_password: str  # shown once; never stored or logged


# ---- File uploads (call this from the notes-upload endpoint) -------------------------
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_EXTRACTED_CHARS = 250_000
MAX_PDF_PAGES = 300
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md"}


def safe_filename(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", os.path.basename(name))[:100]
    if os.path.splitext(base)[1].lower() not in ALLOWED_EXTENSIONS:
        raise ValueError("unsupported file type")
    return base


def check_upload(filename: str, head: bytes, size: int) -> str:
    """Returns a safe filename or raises ValueError. `head` = first bytes of the file."""
    if size > MAX_UPLOAD_BYTES:
        raise ValueError("file too large")
    name = safe_filename(filename)
    if name.lower().endswith(".pdf") and not head.startswith(b"%PDF-"):
        raise ValueError("file content does not match its type")
    return name
