"""Input validation. Reject unknown fields, cap sizes, restrict types. Pydantic types
(UUID, Literal, int ranges) also make PostgREST filter values injection-safe."""
import json
import os
import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


class SyllabusIn(StrictModel):
    session_id: UUID
    topics: str = Field(min_length=1, max_length=2000)

    @field_validator("topics")
    @classmethod
    def _clean(cls, v: str) -> str:
        return clean_text(v)


# ---- File uploads (call this from the notes-upload endpoint) -------------------------
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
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
