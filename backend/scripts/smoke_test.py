"""End-to-end check against YOUR real Supabase project and a locally running ILAN API.

Before running:  (1) backend/.env is filled in, (2) the API is running in another window:
                     uvicorn app.main:app
Run from the backend folder:
                     python scripts/smoke_test.py
It creates a throwaway parent and child, walks the real flow, then deletes them."""
import asyncio
import logging
import secrets
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app import admin, db  # noqa: E402
from app.config import get_settings  # noqa: E402

logging.basicConfig(level=logging.ERROR, format="   server-side log: %(message)s")
API = "http://localhost:8000"
PUBLISHABLE = get_settings().supabase_anon_key.get_secret_value()
results: list[bool] = []

KEY_HINT = """
   If you use a new sb_secret_ key and the line above mentions status 401 or 403, Supabase's admin
   API may not accept it yet. Fallback: Supabase -> Project Settings -> API Keys -> "Legacy" tab,
   copy the service_role key into SUPABASE_SERVICE_ROLE_KEY in backend/.env, restart, run again."""


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append(ok)
    print(("PASS  " if ok else "FAIL  ") + name + (f"   ({detail})" if detail and not ok else ""))
    return ok


def as_user(token: str) -> dict:
    return {"apikey": PUBLISHABLE, "Authorization": f"Bearer {token}"}


async def sign_in(c: httpx.AsyncClient, email: str, password: str) -> str | None:
    r = await c.post(
        f"{db.base_url()}/auth/v1/token",
        params={"grant_type": "password"},
        headers={"apikey": PUBLISHABLE},
        json={"email": email, "password": password},
    )
    return r.json().get("access_token") if r.status_code == 200 else None


async def main() -> None:
    tag = uuid.uuid4().hex[:8]
    parent_email, parent_pw = f"smoke-parent-{tag}@example.com", secrets.token_urlsafe(16)
    child_email = f"smoke-child-{tag}@example.com"
    created: list[str] = []
    rest = f"{db.base_url()}/rest/v1"

    async with httpx.AsyncClient(timeout=20) as c:
        try:
            try:
                parent_id = await admin.create_auth_user(parent_email, parent_pw, "parent", "Smoke Parent")
                created.append(parent_id)
            except Exception as e:  # noqa: BLE001
                check("admin API can create a user with your secret key", False, str(e))
                print(KEY_HINT)
                return
            check("admin API can create a user with your secret key", True)

            parent_token = await sign_in(c, parent_email, parent_pw)
            if not check("parent can sign in", bool(parent_token)):
                return

            r = await c.post(f"{API}/members", headers={"Authorization": f"Bearer {parent_token}"},
                             json={"member_role": "child", "email": child_email, "display_name": "Smoke Child"})
            if not check("parent creates a child through the API", r.status_code == 201, f"status {r.status_code}"):
                return
            child = r.json()
            created.append(child["id"])

            child_token = await sign_in(c, child_email, child["temporary_password"])
            if not check("child can sign in with the temporary password", bool(child_token)):
                return

            r = await c.post(f"{rest}/study_settings", headers={**as_user(parent_token), "Prefer": "return=representation"},
                             json={"child_id": child["id"], "duration_minutes": 45})
            check("parent can set the study duration (RLS allows)", r.status_code == 201, f"status {r.status_code}")

            r = await c.patch(f"{rest}/study_settings", headers={**as_user(child_token), "Prefer": "return=representation"},
                              params={"child_id": f"eq.{child['id']}"}, json={"duration_minutes": 480})
            blocked = r.status_code in (401, 403) or (r.status_code == 200 and r.json() == [])
            check("child can NOT change the duration (RLS blocks)", blocked, f"status {r.status_code}")

            r = await c.post(f"{API}/members", headers={"Authorization": f"Bearer {child_token}"},
                             json={"member_role": "child", "email": f"x-{tag}@example.com", "display_name": "X"})
            check("child can NOT create members", r.status_code == 403, f"status {r.status_code}")

            r = await c.post(
                f"{API}/sessions/start",
                headers={"Authorization": f"Bearer {child_token}"},
                json={"syllabus_text": "Smoke test topics"},
            )
            started = r.status_code == 200 and r.json().get("planned_minutes") == 45
            check("child starts a session; server applies the parent's 45 minutes", started, f"status {r.status_code}")
            if started:
                sid = r.json()["id"]
                r = await c.post(f"{API}/events", headers={"Authorization": f"Bearer {child_token}"},
                                 json={"session_id": sid, "type": "heartbeat"})
                check("heartbeat event accepted", r.status_code == 202, f"status {r.status_code}")
                r = await c.get(f"{rest}/events", headers=as_user(child_token), params={"select": "type"})
                check("child can read their own events (RLS)", r.status_code == 200 and len(r.json()) == 1,
                      f"status {r.status_code}")
        finally:
            for uid in reversed(created):
                await admin.delete_auth_user(uid)
            print("cleaned up the test accounts")
            await db.close()


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if results and all(results) else 1)
