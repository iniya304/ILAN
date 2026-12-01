"""Input validation. Reject unknown fields, cap sizes, restrict types. Pydantic types
(UUID, Literal, int ranges) also make PostgREST filter values injection-safe."""
import json
import os
import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: str) -> str:
    return _CONTROL.sub("", value).strip()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TabPayload(StrictModel):
    url: str = Field(max_length=2048, pattern=r"^https?://")
    title: str = Field(default="", max_length=300)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v: str) -> str:
        return clean_text(v)


class EventIn(StrictModel):
    session_id: UUID
    type: Literal["tab_change", "violation", "heartbeat", "paste", "quiz_answer_meta"]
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
            self.payload = TabPayload.model_validate(self.payload).model_dump()
        return self


class SessionOut(BaseModel):
    id: UUID
    planned_minutes: int
    started_at: datetime
    syllabus_text: str | None = None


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
    created_at: datetime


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
