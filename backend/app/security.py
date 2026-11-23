"""Authentication, role checks and rate limiting for the ILAN API."""
import hashlib
import logging
import uuid
from dataclasses import dataclass

import httpx
from cachetools import TTLCache
from fastapi import Depends, HTTPException, Request
from limits import parse
from limits.storage import storage_from_string
from limits.strategies import MovingWindowRateLimiter

from . import db
from .config import get_settings

settings = get_settings()
log = logging.getLogger("ilan.security")

# Short cache so we don't call Supabase on every request. Trade-off: a token revoked at
# logout can still work for up to 30 s here (Supabase access tokens also live until expiry).
_auth_cache: TTLCache = TTLCache(maxsize=2048, ttl=30)


@dataclass(frozen=True)
class AuthUser:
    id: str
    role: str  # 'parent' | 'sibling_viewer' | 'child'


async def get_current_user(request: Request) -> AuthUser:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 4096:
        raise HTTPException(status_code=401, detail="Not authenticated")

    key = hashlib.sha256(token.encode()).hexdigest()
    user = _auth_cache.get(key)
    if user is None:
        # Ask Supabase Auth to validate the token (checks signature, expiry, revoked session).
        try:
            r = await db.client.get(
                f"{db.base_url()}/auth/v1/user",
                headers={
                    "apikey": settings.supabase_anon_key.get_secret_value(),
                    "Authorization": f"Bearer {token}",
                },
            )
        except httpx.HTTPError:
            log.warning("auth provider unreachable")
            raise HTTPException(status_code=503, detail="Service unavailable")
        if r.status_code != 200:
            raise HTTPException(status_code=401, detail="Not authenticated")
        try:
            user_id = str(uuid.UUID(r.json().get("id", "")))
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Not authenticated")

        # Role comes from our own table, never from user-editable token metadata.
        profile = await db.select_one("profiles", {"id": f"eq.{user_id}", "select": "role"})
        if not profile:
            raise HTTPException(status_code=403, detail="Forbidden")
        user = AuthUser(id=user_id, role=profile["role"])
        _auth_cache[key] = user

    return user


def require_role(*roles: str):
    async def dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="Forbidden")
        return user

    return dependency


# ---- Rate limiting ---------------------------------------------------------------------
# Two layers: (1) per-IP limit that runs BEFORE authentication, so floods of bad tokens are
# stopped before they trigger calls to Supabase; (2) per-user limits after authentication.
# Behind a proxy (Render etc.) run uvicorn with --proxy-headers and set --forwarded-allow-ips
# to the proxy, otherwise every client appears to share one IP.
_strategy = MovingWindowRateLimiter(storage_from_string(settings.rate_limit_storage))
_IP_LIMIT = parse("100/minute")


def _too_many() -> HTTPException:
    return HTTPException(status_code=429, detail="Too many requests", headers={"Retry-After": "60"})


async def ip_rate_limit(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    if not _strategy.hit(_IP_LIMIT, "ip", ip):
        raise _too_many()


def user_rate_limit(spec: str):
    """Per-user limit, e.g. user_rate_limit("120/minute"). Use as a dependency on a route."""
    item = parse(spec)

    async def dependency(user: AuthUser = Depends(get_current_user)) -> None:
        if not _strategy.hit(item, f"user:{spec}", user.id):
            raise _too_many()

    return dependency
