# ILAN security baseline

**Status:** this is a baseline written *before* the application exists. Nothing here has been
penetration-tested, and no existing code was audited (there was none). When you have code,
re-run the checks in section 4 against the real thing.

## 1. What each requirement maps to

| Requirement | Where | Your remaining action |
|---|---|---|
| Secure password storage | Supabase Auth handles hashing and storage. ILAN never sees or stores passwords. | Turn on email confirmation and a minimum password length in Auth settings. Check which plan offers leaked-password protection. |
| Session timeout + logout | `frontend/lib/useIdleLogout.ts`, `logout()` in `auth.ts`; short JWT expiry | Supabase's session time-box and inactivity timeout are Pro-plan features. On Free, set a short JWT expiry (not below 5 min) and use the idle hook. Access tokens stay valid until expiry even after logout. |
| Roles + data isolation | `db/01_schema_rls.sql` (helpers, policies) and `require_role()` in `security.py` | Create child/viewer accounts only from the backend (admin API) with `app_metadata.role`. |
| Supabase Auth | `auth.ts`, `get_current_user()` validates every token with Supabase Auth | None. |
| RLS | Enabled on every table; privileges revoked from `anon`/`authenticated`; default deny | Run the cross-family tests in section 4. |
| Input validation | `schemas.py`: strict models, size caps, enum types, upload checks | Apply `check_upload()` in the notes endpoint; escape HTML in emails; never use `dangerouslySetInnerHTML`. |
| Rate limiting | `limits` library: 100/min per IP that runs *before* auth, plus per-user limits on `/events` and `/sessions/start` | Use Redis storage when running more than one worker. Login brute-force limits are Supabase Auth's job. |
| Safe error handling | Handlers in `main.py`: generic bodies, request id, details only in server logs | Keep `ENVIRONMENT=production` on the server. |
| Hide DB details | DB errors become generic 502/503; `/docs` off in production; no DB URL anywhere client-side | Do not publish a Postgres port in Docker Compose. |
| Keys out of the frontend | `.env.example`, `SecretStr` config, `scripts/scan_secrets.sh` | Run the scan in CI; add gitleaks. |

## 2. Which keys go where

| Value | Backend | Frontend / extension |
|---|---|---|
| Supabase URL | yes | yes |
| Supabase anon key | yes | yes (public by design; RLS protects data) |
| Supabase service-role key | yes | **never** (bypasses RLS) |
| Anthropic API key | yes | **never** |
| Database connection string | backend only, if used | **never** |

Next.js exposes only variables prefixed `NEXT_PUBLIC_`; Vite exposes only `VITE_`. Anything with
those prefixes ends up readable in the shipped bundle.

Extension: keep tokens in the service worker (e.g. `chrome.storage.session`), send API calls
from the service worker, and keep content scripts limited to capturing paste/typing signals.

## 3. Design decisions you should know about

- **The backend uses the service role, which bypasses RLS.** So every backend route must
  authorize itself (`require_role`, ownership checks). RLS protects direct client access.
- **Role source of truth** is the `profiles` table, created by a trigger from `app_metadata`,
  never from `user_metadata`, which users can edit.
- **Duration edits are protected in the database** (parent-only RLS), not just in the UI, and
  each change is written to the append-only `audit_log`.
- **Auth cache:** the backend caches a validated token for 30 s, so a revoked token can work
  that long.

## 4. What was actually tested (and what was not)

Tested in a scratch environment:
- `backend/tests/test_baseline.py` (7 tests, pass): auth required, docs hidden in production, security
  headers, generic 500 body (no secret leakage), IP rate limit returns 429 before auth, input
  validation rejects bad types/oversize/unknown fields/`javascript:` URLs, upload checks.
- `db/tests/` (about 30 checks, pass) against plain PostgreSQL 16 with a **stub** of Supabase's
  `auth.uid()`, roles and `storage.objects`: cross-family reads return nothing, child/viewer cannot
  change the duration, role escalation and self-linking are denied, anon has no access, `audit_log`
  cannot be edited or deleted, storage folders are isolated. Writing these tests found two bugs in my
  first draft (rate limiting ran after auth; viewers could not see a child's files), both fixed.

NOT tested: real Supabase (hosted Auth, Storage, JWT handling), the `/auth/v1/user` token check
against a live project, the frontend files, the extension, Redis-backed limits, and any load or
penetration testing. Treat it as a strong starting point, not a certificate.

## 4b. Verify it works on your real project (once it exists)

1. Create two families (parent + child each). Sign in as family A's child with the Supabase
   client and select from `events`, `sessions`, `quiz_attempts`, `notes`: only A's rows.
2. As a child, `update study_settings` for yourself: must be denied.
3. As a sibling viewer, try to insert or update anything: must be denied.
4. `POST /events` with another child's `session_id`: must return 404.
5. Send 130 `/events` in a minute: expect 429s.
6. Force an exception in a route: response must contain only `internal_error` and a request id.
7. Run `scripts/scan_secrets.sh` on the built frontend and extension bundles.

## 5. Not covered yet (next steps)

- Prompt-injection defenses and the attack set for the LLM grader.
- Dependency scanning (e.g. `pip-audit`, `npm audit`) and pinned versions.
- Export download links, the retention purge job, and the hash-chained audit log.
- HTTPS-only deployment config, backups, and an incident plan.
- A real threat model (STRIDE) and red-teaming of the extension.
