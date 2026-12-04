# ILAN

**Focus enforcement with AI-driven learning verification.**

ILAN helps a student stay on task during study hours, then checks that real studying happened. A parent sets the study time, a browser extension keeps the session honest, and an LLM quizzes the student on their own notes. Every question is grounded in what they uploaded, and every score comes with evidence.

> **Status: early development.** The database, access control and backend security layer are built and tested. The extension, dashboard and AI pipeline are in progress. The [roadmap](#roadmap) shows exactly what is done and what is not, and the [evaluation plan](#evaluation-plan) lists results that will be published only once they are measured.

---

## Why ILAN

Parental-control tools such as Google Family Link, Qustodio and Freedom block sites and apps. They cannot tell whether a student studied or just kept a study tab open. ILAN adds three things on top of blocking:

1. **Meaning-based distraction detection.** A blocklist cannot separate a physics lecture from a gaming video on the same site. ILAN compares each page to the day's syllabus.
2. **Learning verification.** Quizzes are generated from the student's own notes using retrieval-augmented generation (RAG), and descriptive answers are graded against a rubric with cited evidence.
3. **Evidence instead of accusations.** With both parent and child opt-in, ILAN can save written-answer length, elapsed input time, keypress, correction, and paste counts. It never stores raw keystrokes or clipboard contents, and these uncalibrated summaries do not label answers or affect scores. Note-overlap and per-user baseline signals are not implemented yet.

## How it works

1. The parent sets the daily study duration. Only the parent can change it, and the database enforces that rule.
2. The student starts a session and states today's syllabus. The server starts and owns the timer.
3. The extension tracks active tabs and sends heartbeats. Parent-configured blocked domains are stopped; the first two reported attempts warn the child, and the third creates a parent alert record. If the child explicitly opts in, an on-device model compares up to 4,000 visible page characters with the session syllabus. Page text stays in the browser; only a numeric similarity score and model name are sent to the backend. Scores are not calibrated and are not proof of distraction.
4. The student can upload PDF, text, or Markdown notes. Originals are stored privately; text is extracted, scanned PDF pages are OCRed locally with Tesseract, then notes are split into heading-aware 400-model-token chunks with 50-token overlap and embedded locally with BGE-small. A child can retrieve the current session's notes with pgvector, BM25, reciprocal-rank fusion, and BGE reranking; retrieval quality has not yet been evaluated.
5. Consent-gated RAG quizzes generate MCQs, descriptive questions, rubrics, and a follow-up. The child answers in the dashboard; MCQs are graded locally and descriptive answers are rubric-graded by Anthropic after consent checks.
6. Parents and children can generate UTC daily study summaries and see non-punitive completion badges. Email delivery, export, and deletion workflows are still pending.

## Architecture

```mermaid
flowchart LR
  EXT[Chrome extension<br/>Manifest V3] -->|events and heartbeat| API
  DASH[Parent dashboard<br/>Next.js] -->|settings, reports, export| API
  subgraph Backend
    API[FastAPI service<br/>auth, roles, rate limits]
    RAG[RAG and grading<br/>pgvector, BM25, reranker]
    JOBS[Background jobs<br/>exports, reports, alerts]
  end
  API --> DB[(Supabase Postgres<br/>Auth, RLS, Storage)]
  API --> RAG
  API --> JOBS
  RAG --> DB
  RAG --> LLM[Claude API]
  JOBS --> DB
  JOBS --> MAIL[Email alerts and daily report]
```

## Tech stack

| Layer | Technology |
|---|---|
| Browser extension | Manifest V3, TypeScript, Vite, `chrome.tabs`, `chrome.alarms`, `declarativeNetRequest`, Transformers.js (`all-MiniLM-L6-v2`) |
| Dashboard | Next.js App Router, TypeScript, Supabase Auth, CSS |
| Backend | FastAPI (Python), Pydantic, httpx, `limits` for rate limiting |
| Database and auth | Supabase: PostgreSQL, Auth, Row Level Security, Storage, `pgvector`, `pg_cron` |
| AI and retrieval | Anthropic Claude API, `BAAI/bge-small-en-v1.5` embeddings, BM25 (`rank_bm25`), `BAAI/bge-reranker-base`, PyMuPDF, Tesseract |
| Focus signals | MediaPipe Face Landmarker, on-device (planned) |
| Jobs and email | Resend delivery (planned; requires opt-in and configuration); pg_cron summaries |
| Delivery | Docker Compose, GitHub Actions |

## RAG pipeline (design)

Text-based notes are split with the BGE tokenizer and embedded locally using `BAAI/bge-small-en-v1.5`; normalized 384-dimensional vectors are stored with their chunks in `pgvector`. The tokenizer and embedding/reranker assets download from Hugging Face when first needed; uploaded note content is not sent to Hugging Face. Session-scoped retrieval uses dense pgvector search and BM25, fuses ranks with reciprocal rank fusion, then reranks the top 20 candidates to return 5. Question generation, verification, grading, and follow-ups are implemented in code; live provider behavior and retrieval quality remain unverified, and evaluation is pending.

## Security and privacy by design

Built and tested:

- **Default-deny Row Level Security on every table.** A child cannot read another family's data. Child and sibling accounts cannot change the study duration, and roles cannot be self-assigned.
- **Roles live in a `profiles` table** created by a trigger from server-only metadata, never from user-editable metadata.
- **Every API request is validated with Supabase Auth.** Role checks and ownership checks run on every route.
- **Per-IP rate limiting runs before authentication,** so floods of bad tokens are stopped early. Per-user limits apply afterwards.
- **Strict input validation:** unknown fields rejected, size caps, typed events, upload checks.
- **Generic error responses.** No stack traces or database details reach the client, and API docs are disabled in production.
- **Append-only audit log** for sensitive actions such as duration changes.
- **Secret scanning script** and environment-based configuration. Only the public project URL and publishable key belong in client code.

How it was verified: backend API and authorization tests live in `backend/tests`; SQL integrity checks live in `db/tests` and require PostgreSQL/Supabase. Live Supabase, load testing, and penetration testing remain unverified. See [`SECURITY.md`](SECURITY.md) for the security mapping and current gaps.

GitHub Actions runs the backend test suite and the dashboard typecheck, lint, and production build on pushes and pull requests to `main`. The build uses placeholder public Supabase configuration and does not verify live authentication or database migrations.

Privacy principles: monitoring is agreed openly with the student, raw camera frames, screenshots and keystroke text are never stored, and raw events are deleted after 60 days. Parent export and deletion workflows are still pending.
Quiz generation, groundedness verification, follow-up questions, and rubric grading are implemented in code. The API checks current child and linked-parent consent before each Anthropic request and sends only retrieved note passages, not the full note corpus. Migration 10, local retrieval models, and `ANTHROPIC_API_KEY` are required before this can run. Model quality, retrieval quality, and human grading agreement have not been evaluated.

## Roadmap

| Area | Status |
|---|---|
| Database schema, Row Level Security, storage policies | Done and tested |
| Backend security baseline (auth, roles, rate limits, validation, errors) | Done and tested |
| Parent dashboard: authentication, duration, live status, blocklist, alerts, session and quiz-score history | Implemented; daily reports and badges added; external alert delivery pending |
| Frontend auth helpers (logout, idle timeout) | Integrated in the dashboard |
| Chrome extension: session start/end, tab tracking, heartbeat, blocklist | Implemented; external alert delivery pending |
| Notes upload, text extraction, and local OCR for scanned PDFs | Implemented; OCR supports printed English and is capped at 20 scanned pages per PDF |
| Note chunking, local embeddings, hybrid retrieval, and reranking | Implemented; retrieval evaluation pending |
| Parent and child consent records for external note processing | Implemented; earlier consent versions must be renewed when the disclosure changes |
| RAG question generation, verification, rubric grading, and follow-up | Implemented in code; requires migration 10, local retrieval models, and Anthropic configuration; evaluation pending |
| Semantic relevance detector | Opt-in on-device similarity scores wired to session events; calibration and labeled evaluation pending |
| Authenticity signals | Written-answer length, elapsed input time, keypress, correction, and paste summaries; collection requires current parent and child opt-in. Signals are evidence only, not a calibrated authenticity judgment. Per-user baselines, notes overlap, and evaluation remain pending. |
| Rewards and daily reports | UTC daily summaries and completion/streak badges implemented; no points, ranking, composite score, or scheduled delivery. The optional pg_cron schedule must be configured. |
| Export and deletion | Planned |
| 60-day retention job | Purge function implemented; pg_cron schedule must be configured and verified in the target Supabase project. |
| Camera presence and focus estimate | Planned. Must remain a separate opt-in, on-device-only presence estimate; no camera permissions are currently requested. |
| Evaluation harness | Metric calculators implemented; real labeled datasets and measured outcomes remain pending. |
| Real-world trial and write-up | Planned |

## Evaluation plan

Results will be added here as they are measured. Nothing below has been measured yet. Repeatable metric calculators are in `backend/app/evaluation.py`; they require externally supplied human labels and do not call a model. Dataset formats and commands are documented in `backend/scripts/eval_schemas/README.md`.

| Component | Metric | Dataset | Status |
|---|---|---|---|
| Relevance detector | Precision, recall, latency, cost: on-device MiniLM vs server-side bge-small | About 200 labeled pages | Planned |
| Retrieval | recall@5 and MRR: dense, BM25, hybrid, hybrid with reranker | About 50 questions with labeled passages | Planned |
| Question quality | Groundedness error rate before and after the verifier | About 100 human-rated questions | Planned |
| Grading | Cohen's kappa against human grading | About 50 hand-graded answers | Planned |
| Prompt injection | Attack success rate before and after defenses | About 30 attacks | Planned |
| Real-world trial | Distraction minutes and quiz trend, before and after | 2 to 3 weeks with one student | Planned |

Example evaluation commands (run from `backend`; input paths must point to owner-provided JSONL data):

```powershell
python -m scripts.evaluate relevance --input path\to\pages.jsonl --threshold 0.35
python -m scripts.evaluate retrieval --input path\to\retrieval.jsonl --method hybrid --k 5
python -m scripts.evaluate groundedness --input path\to\groundedness.jsonl
python -m scripts.evaluate grading --input path\to\grading.jsonl
python -m scripts.evaluate injection --input path\to\attacks.jsonl
```

## Getting started

Requires Python 3.10 or newer and a free Supabase project.

```bash
git clone https://github.com/<your-username>/ilan.git
cd ilan/backend

python -m venv .venv
# Windows PowerShell:  .\.venv\Scripts\Activate.ps1
# macOS or Linux:      source .venv/bin/activate
pip install -r requirements.txt

python -m pytest tests          # backend tests
```

Scanned-PDF OCR also requires Tesseract 5 installed on the server and available on `PATH`. OCR runs locally, supports printed English, and is limited to 20 image-only pages per PDF.

1. Create a Supabase project and copy its URL, publishable key and secret key.
2. Copy `backend/.env.example` to `backend/.env` and fill in the values. Never commit `.env`.
3. In the Supabase SQL Editor, run `db/01_schema_rls.sql`, `db/02_integrity_indexes_retention.sql`, `db/04_backend_settings_audit.sql`, `db/05_session_syllabus_notes.sql`, `db/06_monitoring_alerts.sql`, `db/07_note_chunks.sql`, `db/08_note_retrieval.sql`, `db/09_note_processing_consent.sql`, `db/10_quiz_pipeline.sql`, `db/11_authenticity_signals.sql`, and `db/12_rewards_reports.sql`, then create a **private** Storage bucket named `notes`.
4. Enable `pg_cron` and schedule `public.create_missed_heartbeat_alerts()`, `public.purge_old_events(60)`, and `public.generate_yesterdays_daily_reports()` as documented in the SQL migrations.
5. Add `ANTHROPIC_API_KEY` to `backend/.env` to enable quizzes. The key must remain server-side and must never use a `NEXT_PUBLIC_*` variable.
6. Download the local embedding and reranker assets once: `python -m scripts.download_models` (run from `backend`; requires internet access to Hugging Face).
7. Start the API: `uvicorn app.main:app --reload`, then open `http://localhost:8000/docs`.

Daily report and streak badge APIs require migration 12. Reports are stored as UTC snapshots. After enabling `pg_cron`, schedule `public.generate_yesterdays_daily_reports()` daily as shown in migration 12. Report snapshots older than the 60-day event-retention window are not regenerated if missing, because their raw-event counts can no longer be reconstructed.

### Build the browser extension

From `extension`, run `npm ci` and `npm run build`. In Chrome, load the generated `extension/dist` directory as an unpacked extension. On-device topic similarity is optional and off by default; enabling it requests access to all HTTP/HTTPS sites and the Hugging Face model host. It downloads the model once and does not upload page text. Scores currently have no calibrated threshold.

### Run the dashboard

Use Node.js 20.9 or newer. Configure the dashboard and create the initial parent account at `/signup`. Supabase Auth stores the account; the database's `on_auth_user_created` trigger stores its parent profile. The signup flow never accepts a role from the browser. Add the local dashboard URL (`http://localhost:3000/login`) to the Supabase Auth redirect allowlist if email confirmation is enabled.

```powershell
cd ../frontend
npm ci
Copy-Item .env.example .env.local
npm run dev
```

Set `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, and `NEXT_PUBLIC_API_URL` in `frontend/.env.local`. Enable email signups in Supabase Auth if needed. The backend's `ALLOWED_ORIGINS` must include the dashboard origin (`http://localhost:3000` for local development). The dashboard supports parent registration/sign-in, child accounts, duration settings, blocklist management, family session/alert viewing, session/quiz-score history, UTC daily summaries, and completion badges. Export/deletion and external email/push delivery are not implemented yet.

## Project structure

```
backend/        FastAPI app (auth, roles, rate limits, RAG) and tests
db/             Migrations (schema, Row Level Security, integrity, retention), design notes in SCHEMA.md, and database tests
extension/      Manifest V3 session monitor
frontend/app/   Next.js parent/sibling dashboard and sign-in page
frontend/lib/   Supabase auth, API client, and idle logout
scripts/        Secret scanner
.github/        GitHub Actions CI workflow
SECURITY.md     Security design, key handling, test coverage and gaps
```

## Known limitations

- ILAN detects tampering and cheating but cannot prevent it. A student with admin rights or a second device can bypass any browser-based tool.
- Mobile devices are out of scope.
- Quizzes reduce cheating but are not proof of studying: a phone can still be used to look up answers.
- Note uploads accept PDF, plain text, and Markdown files. Scanned PDFs use local Tesseract OCR for printed English, with a 20-page OCR cap; handwriting recognition is not supported.
- Camera signals show that a face is present, not that the student is studying, and they are noisy in poor light.
- With data from a single student, there is no meaningful machine-learning prediction. Statistics will stay simple and clearly labeled.

## Author

Built by **[Iniya M]**, B.Tech CSE (AI), third year.

## License

To be decided before the repository is made public.
