"""Thin PostgREST client. Uses the service-role key, so every caller MUST authorize first.
Errors are logged without bodies and re-raised as generic messages (no DB details leak)."""
import logging
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from .config import get_settings

settings = get_settings()
log = logging.getLogger("ilan.db")
client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=10.0))

def base_url() -> str:
    return settings.supabase_url.rstrip("/")


def service_headers() -> dict[str, str]:
    key = settings.supabase_service_role_key.get_secret_value()
    # New-style secret keys (sb_secret_...) are not JWTs: send them in the apikey header only.
    # Legacy service_role keys are JWTs and are sent in both headers.
    if key.startswith("sb_secret_"):
        return {"apikey": key}
    return {"apikey": key, "Authorization": f"Bearer {key}"}


async def _call(
    method: str,
    table: str,
    *,
    params: dict | None = None,
    json: dict | list[dict] | None = None,
    prefer: str = "return=representation",
):
    try:
        r = await client.request(
            method,
            f"{base_url()}/rest/v1/{table}",
            params=params,
            json=json,
            headers={**service_headers(), "Prefer": prefer},
        )
    except httpx.HTTPError:
        log.error("database unreachable table=%s", table)
        raise HTTPException(status_code=503, detail="Service unavailable")
    if r.status_code >= 400:
        log.error("database error table=%s status=%s", table, r.status_code)  # never log the body
        raise HTTPException(status_code=502, detail="Upstream error")
    return r.json()


async def rpc(function: str, arguments: dict) -> Any:
    try:
        r = await client.post(
            f"{base_url()}/rest/v1/rpc/{quote(function, safe='')}",
            json=arguments,
            headers=service_headers(),
        )
    except httpx.HTTPError:
        log.error("database unreachable function=%s", function)
        raise HTTPException(status_code=503, detail="Service unavailable")
    if r.status_code >= 400:
        log.error("database function error function=%s status=%s", function, r.status_code)
        raise HTTPException(status_code=502, detail="Upstream error")
    return r.json()


async def select_one(table: str, params: dict) -> dict | None:
    rows = await _call("GET", table, params={**params, "limit": "1"})
    return rows[0] if rows else None


async def select_many(table: str, params: dict) -> list[dict]:
    return await _call("GET", table, params=params)


async def update(table: str, params: dict, row: dict) -> list[dict]:
    return await _call("PATCH", table, params=params, json=row)


async def delete(table: str, params: dict) -> list[dict]:
    return await _call("DELETE", table, params=params)


async def insert(table: str, row: dict) -> dict:
    return (await _call("POST", table, json=row))[0]


async def insert_many(table: str, rows: list[dict], batch_size: int = 100) -> None:
    for offset in range(0, len(rows), batch_size):
        await _call("POST", table, json=rows[offset : offset + batch_size])


async def upsert(table: str, row: dict) -> dict:
    return (
        await _call(
            "POST",
            table,
            json=row,
            prefer="resolution=merge-duplicates,return=representation",
        )
    )[0]


def _storage_object_url(bucket: str, path: str) -> str:
    encoded_path = "/".join(quote(part, safe="") for part in path.split("/"))
    return f"{base_url()}/storage/v1/object/{quote(bucket, safe='')}/{encoded_path}"


async def upload_storage_object(bucket: str, path: str, content: bytes, content_type: str) -> None:
    try:
        response = await client.post(
            _storage_object_url(bucket, path),
            content=content,
            headers={**service_headers(), "Content-Type": content_type, "x-upsert": "false"},
        )
    except httpx.HTTPError as exc:
        log.error("storage upload unreachable bucket=%s", bucket)
        raise HTTPException(status_code=503, detail="Service unavailable") from exc
    if response.status_code >= 400:
        log.error("storage upload error bucket=%s status=%s", bucket, response.status_code)
        raise HTTPException(status_code=502, detail="Upstream error")


async def delete_storage_object(bucket: str, path: str) -> None:
    try:
        response = await client.delete(
            _storage_object_url(bucket, path),
            headers=service_headers(),
        )
    except httpx.HTTPError as exc:
        log.error("storage delete unreachable bucket=%s", bucket)
        raise HTTPException(status_code=503, detail="Service unavailable") from exc
    if response.status_code >= 400:
        log.error("storage delete error bucket=%s status=%s", bucket, response.status_code)
        raise HTTPException(status_code=502, detail="Upstream error")


async def close() -> None:
    await client.aclose()
