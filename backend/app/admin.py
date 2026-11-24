"""Supabase Auth admin calls (create / delete users). Service-role only: never call from
client code. Errors are logged by status and error code only, never by body or email."""
import logging
import uuid

import httpx
from fastapi import HTTPException

from . import db

log = logging.getLogger("ilan.admin")


def _error_code(r: httpx.Response) -> str:
    try:
        code = r.json().get("error_code")
        return code if isinstance(code, str) else "unknown"
    except ValueError:
        return "unknown"


async def create_auth_user(email: str, password: str, role: str, display_name: str) -> str:
    """Create a confirmed user whose role is set in app_metadata (server-only)."""
    try:
        r = await db.client.post(
            f"{db.base_url()}/auth/v1/admin/users",
            headers=db.service_headers(),
            json={
                "email": email,
                "password": password,
                "email_confirm": True,
                "app_metadata": {"role": role},
                "user_metadata": {"display_name": display_name},
            },
        )
    except httpx.HTTPError:
        log.error("auth admin unreachable")
        raise HTTPException(status_code=503, detail="Service unavailable")
    if r.status_code in (200, 201):
        return str(uuid.UUID(r.json()["id"]))
    log.error("auth admin create failed status=%s code=%s", r.status_code, _error_code(r))
    if r.status_code == 422:  # e.g. email already registered
        raise HTTPException(status_code=409, detail="That account could not be created")
    raise HTTPException(status_code=502, detail="Upstream error")


async def delete_auth_user(user_id: str) -> None:
    """Best-effort rollback. Cascades remove the profile and its links."""
    user_id = str(uuid.UUID(user_id))
    try:
        r = await db.client.delete(f"{db.base_url()}/auth/v1/admin/users/{user_id}", headers=db.service_headers())
        if r.status_code >= 400:
            log.error("auth admin delete failed status=%s code=%s", r.status_code, _error_code(r))
    except httpx.HTTPError:
        log.error("auth admin unreachable during delete")
