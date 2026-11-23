# ILAN: Full Project Spec

*ILAN is a focus-enforcement system with AI-driven learning verification. Consolidated from our planning discussion.*

## 1. What it is

ILAN helps a school student stay focused during study hours. A parent (or a sibling with view access) sets the study duration, the child studies on a laptop with a browser extension running, distractions are blocked or flagged, and an LLM quizzes the child on the day's syllabus to check that real studying happened. Everything is stored in a backend, scored, rewarded, and reported to the parent daily.

**What makes it different from Family Link, Qustodio or Freedom:** those only block. This one verifies learning (rubric-graded quizzes), detects distraction by meaning instead of blocklists, and scores the authenticity of answers from behavior signals.

## 2. Users and roles

- **Parent:** account owner. Sets and edits study duration, views everything, exports and deletes data, defines rewards, grants sibling access.
- **Sibling viewer:** view-only monitor granted by the parent. Cannot edit duration and cannot export.
- **Child:** runs sessions, uploads notes, answers quizzes, earns points, and can see what is stored about him and get his own export copy.
- Roles are enforced server-side with row-level security, never only in the UI.

## 3. Architecture and tech stack

| Layer | Role | Specific tech |
| --- | --- | --- |
| Chrome extension | Tab tracking, blocking, warnings, heartbeat, paste and typing signals, on-device relevance check | Manifest V3, TypeScript, Vite; `chrome.tabs`, `chrome.alarms`, `declarativeNetRequest`; content script listening to `paste` and `keydown` events; Transformers.js running `all-MiniLM-L6-v2` (ONNX/WASM) |
| Web dashboard | Login, set duration, live status, reports, score history, export, rewards | Next.js, TypeScript, Tailwind CSS, Recharts |
| Database, auth, storage | Roles, event log, scores, notes files, retention | Supabase: Postgres, Auth, Row Level Security, Storage, Realtime, `pgvector`, `pg_cron` |
| AI service | Ingestion, retrieval, question and rubric generation, grading, relevance embeddings | FastAPI (Python), Pydantic, sentence-transformers, `rank_bm25`, PyMuPDF, pytesseract, scikit-learn, Anthropic API (`anthropic` Python SDK) |
| Job queue | Exports, LLM calls, daily reports | Redis, RQ, rq-scheduler |
| Email | Violation alerts, daily report, day-50 export reminder | Resend |
| Camera focus | Face presence, head pose, eye aspect ratio, all on-device | MediaPipe Face Landmarker (`@mediapipe/tasks-vision`) |
| Export | CSV, JSON, PDF, short-lived links | Postgres queries to CSV and JSON, WeasyPrint for PDF, Supabase Storage signed URLs |
| Voice answers (optional) | Speech-to-text for spoken answers | faster-whisper |
| Deployment and CI | Run, test, ship, monitor | Docker Compose, GitHub Actions, Vercel (dashboard), Render or Fly.io (FastAPI), Sentry |
| Desktop agent (optional, later) | Detect and close apps like Discord and games | Python, `psutil`, `pygetwindow` (Windows), PyInstaller, standard non-admin account |

One Docker Compose setup is the right scale. No Kubernetes or microservices.

**Assumptions to confirm:** his laptop runs Windows with Chrome or another Chromium browser (Edge, Brave). Library versions are unpinned, so pin and verify them at setup. For the Anthropic API, the current model names are `claude-sonnet-5-5` and `claude-haiku-5-5`; confirm them at docs.claude.com before coding.

## 4. Core features

### 4.1 Session control

- Parent sets the study duration each day (for example 2 hrs or 45 min).
- Only the parent's authorized account can edit it.
- The server owns the timer, so editing it through dev tools does nothing.
- The child starts a session by stating the day's syllabus and topics.

### 4.2 Monitoring and blocking

- Active tab URL and title are logged during the session.
- A basic blocklist blocks games and distracting sites.
- **Semantic relevance detection:** embed the page title and content, compare with the day's syllabus embedding, and flag low-similarity pages. This handles cases like YouTube, where a physics lecture and a Minecraft video share a domain.
- Only approved apps and sites are accessible during a session.

### 4.3 Violations

- Each session has a violation counter.
- Violations 1 and 2 show a warning to the child.
- The 3rd sends an alert to the parent (email or push).
- Violation flags are not auto-punishments. The parent sees the evidence.

### 4.4 Tamper detection

- A heartbeat ping every 30 seconds. If no ping arrives for about 2 minutes, alert the parent.
- Catches a disabled extension, stopped screen sharing, or a spoofed client.
- Design goal is detection, not unbypassable prevention.

### 4.5 Syllabus and notes upload

- The child enters today's topics at the start of the session.
- Notes and files (PDFs) are uploaded, text extracted, chunked, and embedded for retrieval.

### 4.6 LLM quiz pipeline

Per-session structure:

- 2-3 quick MCQs on the day's syllabus.
- 1-2 **descriptive questions**, each generated with a **rubric of 3-5 key points** and a cited source passage from his own notes.
- A **random follow-up** on one descriptive answer, every time and not only when suspicious, so no one feels profiled. It can be answered by voice.
- Grading: the LLM checks each rubric point as present or absent and quotes the supporting part of the answer. Score = points covered / total. The parent sees the rubric and what was missed.
- Questions are drawn from his own notes (for example "according to your notes, what example did your teacher use for X?"), which makes external lookup harder.
- Adaptive layer: per-topic mastery tracking, spaced repetition (SM-2), and Elo-style difficulty adjustment.

### 4.7 Answer authenticity flag

Not "AI detection". A multi-signal confidence flag, shown with evidence:

- Paste events, or long answers appearing with no keystrokes.
- Typing dynamics against his own baseline (pauses, bursts, corrections).
- Response time versus answer length, and suspiciously uniform delays.
- Overlap of vocabulary and examples with his own notes.
- Follow-up question performance.
- Optional: voice answers (speech-to-text, then graded).
- Optional: head-pose signal during quizzes, flagged as "possible external lookup", never as a violation.
- Output example: "authenticity: low (paste detected, 6 s response, no overlap with notes)". The parent decides. Nothing is auto-punished.

### 4.8 Camera presence and focus

- On-device face detection (MediaPipe), sending only present or absent and a focus score.
- Optional head pose and eye aspect ratio for looking away or drowsiness, calibrated per user.
- No video or frames leave the device. Treated as a noisy trend, not truth.

### 4.9 Rewards

- Points for completed time, quiz score, and zero violations. Streaks and badges.
- Parents define real rewards (for example 30 min of gaming for 100 points).
- Every earn and spend is a ledger entry.

### 4.10 Daily report

- A cron job aggregates duration (planned versus actual), violations, quiz scores, presence percentage, points, and a composite score.
- The report is emailed as HTML and also stored in the database.

## 5. RAG pipeline

RAG is a core component of ILAN: every question, rubric point and grade is built from the child's own notes, and each stage is measured.

| Stage | What it does | Specific tech |
| --- | --- | --- |
| 1. Ingest | Extract text from uploaded notes | PyMuPDF for text PDFs; Tesseract through pytesseract for scans and photos (printed text only); files kept in Supabase Storage |
| 2. Chunk | Split notes by headings into passages | Custom chunker; starting values of 300-500 tokens with 50-token overlap, tuned in the evaluation |
| 3. Embed | Turn each chunk into a vector | `BAAI/bge-small-en-v1.5` (384 dimensions) through sentence-transformers in the FastAPI service |
| 4. Index | Store vectors per child | Supabase Postgres with `pgvector` and an HNSW index; RLS on `child_id` |
| 5. Retrieve | Dense search plus keyword search | `pgvector` cosine search, plus BM25 from the `rank_bm25` package (one child's notes are small enough to hold in memory) |
| 6. Fuse | Merge the two ranked lists | Reciprocal Rank Fusion |
| 7. Rerank | Re-score the top 20 and keep 5 | `BAAI/bge-reranker-base` cross-encoder (sentence-transformers `CrossEncoder`) |
| 8. Generate | Write the question, rubric and cited chunk ids | Anthropic API, JSON output validated with Pydantic |
| 9. Verify | Check each rubric point is supported by its cited chunk and drop failures | Second Anthropic API call |
| 10. Grade | Mark each rubric point present or absent with a quoted excerpt from the answer | Anthropic API, same JSON schema |

### 5.1 How RAG is measured

- **Retrieval:** about 50 test questions, each with a labeled correct chunk. Report recall@5 and MRR for dense only, BM25 only, hybrid (RRF), and hybrid plus reranker.
- **Chunking:** heading-aware versus fixed-size chunks on the same test questions.
- **Generation:** human-rate about 100 generated questions for groundedness. Report the error rate before and after the verifier, and the share of questions the verifier removes.
- **Grading:** about 50 hand-graded answers; report Cohen's kappa with scikit-learn's `cohen_kappa_score`.
- **Injection:** notes and answers are untrusted input and are covered by the attack set in section 9.

### 5.2 Data handling and risks

- Chunks and embeddings are derived from the notes. They are kept until the parent deletes the notes, deleted with them by cascade, and not touched by the 60-day purge.
- Handwritten notes will likely fail with Tesseract, so test with your brother's real notes in week 4.
- Short notes make retrieval look easy. Evaluate on realistic note sizes.
- Optional extra: a "doubt-me" mode where he asks questions about his own notes and gets cited answers, using the same pipeline.

## 6. Data, storage and privacy

### 6.1 What is stored

- **Event log (append-only):** tab changes, violations, heartbeats, paste and typing-signal summaries, quiz events.
- **Permanent (until the parent deletes it):** quiz attempt scores with rubric breakdown, session results, authenticity flag results with their signals, points ledger and badges, per-topic mastery, daily reports, and his descriptive answer text.
- **Never stored:** camera frames, screenshots, raw keystroke text. Only derived features.
- **Snapshot, don't reference:** each saved score copies the question text, rubric, key answer excerpts, score and flag into the score row, so it keeps its context after raw events are purged.

### 6.2 Retention

- **Raw events:** 60 days, then hard delete through a daily `pg_cron` job.
- **Scores, reports, points, mastery:** kept until the parent deletes them.
- The window is a per-family config value, not hardcoded.
- Every purge is logged in `audit_log`.
- A reminder is sent to the parent around day 50 so they can export first.

### 6.3 Export

- Parent-only, enforced server-side. The child can get his own copy.
- Formats: CSV per table, full JSON dump, optional PDF report for a date range.
- Filters: date range, data type, child.
- Asynchronous: request, background job, then a short-lived signed download link.
- Scores are included in every export.
- Every export is recorded in the audit log (who, when, what range).

### 6.4 Deletion

- The parent can delete data, with a 7-day soft-delete grace period.
- Retention purges are hard deletes.
- Cascading deletes are planned in the schema.

### 6.5 Security and privacy by design

- Encryption at rest (Supabase default), row-level security so one family can never read another's rows, signed short-lived links.
- Data minimization, on-device inference where possible, and a consent flow.
- The child sees what is monitored and what is stored. The whole setup is agreed with him and the parents up front.
- Alignment with India's DPDP Act: verifiable parental consent, access and erasure rights.
- Optional tamper-evident audit log using a hash chain.

## 7. Database tables

`users` (role: parent, sibling-viewer, child), `family_links`, `sessions`, `events`, `quizzes`, `quiz_attempts`, `daily_reports`, `points_ledger`, `topic_mastery`, `notes`, `note_chunks` (text plus a `pgvector` embedding), `export_jobs`, `audit_log`, plus separate tables for evaluation datasets. Every table carries `child_id` and `created_at`.

## 8. The four components to go deep on

1. **Semantic relevance detector.** Evaluate precision and recall on about 200 labeled pages. Compare server-side embeddings (`bge-small-en-v1.5` in the FastAPI service) with the on-device `all-MiniLM-L6-v2` in Transformers.js on precision, recall, latency and cost.
2. **Hybrid RAG pipeline.** `pgvector` plus BM25, fused with Reciprocal Rank Fusion and reranked with `bge-reranker-base`. Evaluate recall@5 and MRR on about 50 test questions (section 5).
3. **Rubric-graded quiz pipeline.** Hand-grade about 50 answers and report LLM-versus-human agreement with Cohen's kappa. Human-rate about 100 generated questions for groundedness, before and after the verifier.
4. **Authenticity flag.** Multi-signal scoring with per-user baselines and follow-up verification.

## 9. Security evaluation (high-value differentiator)

- **Prompt injection against the grader.** Notes and answers are untrusted input. Build about 30 injection attacks, measure how often the grader is fooled, add defenses (input delimiting, structured JSON output, a verifier pass), and report before and after.
- **Bypass red-teaming.** Write a threat model (STRIDE). Try to defeat your own system: disable the extension, use another browser, spoof heartbeats, edit the timer. Document each attempt and fix.
- **Eval harness in CI.** Labeled sets and attack sets run automatically on every prompt or model change, reporting metrics so improvements are tracked.

## 10. Optional extras (only if time allows)

- Local speech-to-text with faster-whisper for voice answers, with word error rate measured on Indian-accented English.
- Observability: structured logs, Sentry, a small Grafana dashboard.
- Desktop agent (Python, `psutil`, `pygetwindow`) for closing apps like Discord and games.
- Periodic screenshots with the child's knowledge (last, and only if tab logs prove insufficient).
- "Doubt-me" mode: cited answers about his own notes, reusing the RAG pipeline.

## 11. What is deliberately excluded

Kubernetes and microservices, LLM fine-tuning, deep learning on one kid's data, blockchain, federated learning, "agentic AI" branding, and BKT/DKT knowledge tracing. Also excluded: raw AI-text detection as a core feature, and silent screen mirroring.

## 12. Known limitations (state these honestly in the report)

- A child with admin rights or a second device can bypass the system. Focus is on detection.
- Mobile control is out of scope (iOS and Android restrictions).
- Quizzes reduce cheating but are not proof of studying. A phone can still be used to look up answers.
- Camera signals only show that a face is present, not that he is studying, and they struggle in dim light.
- With data from one child, there is no meaningful ML prediction. Use simple statistics.
- LLM grading is imperfect, so the rubric and kappa measurement are there to quantify that.

## 13. Build timeline

**Before coding (1-2 days)**

- Agree on monitoring with your brother and parents.
- Fix the stack and write a one-page spec.

**Weeks 1-3: skeleton**

- Accounts and roles with RLS, parent-set duration, server-owned timer.
- Extension with tab logging, blocklist, violation counter, heartbeat and email alert.

**Weeks 4-7: the core differentiators**

- Notes ingestion (PyMuPDF, Tesseract) and chunking; hybrid retrieval with `pgvector`, BM25 and the reranker.
- Question and rubric generation, groundedness verifier, rubric grading, adaptive quizzing.
- Semantic relevance detector.
- Build the labeled sets now: about 200 pages, 50 retrieval test questions, 50 hand-graded answers, 100 human-rated generated questions.

**Weeks 8-9: signals and polish**

- Paste and typing capture, follow-up flow, authenticity flag.
- Daily report, points system, export, retention job.
- Docker, CI, deployment, architecture diagram.
- Adversarial testing and eval harness.

**Weeks 10-12: trial**

- Run with your brother for 2-3 weeks. Measure distraction minutes before and after, quiz score trend, and bypass attempts.
- Save trial results to a summary table before the 60-day purge.

## 14. Resume lines this supports

- ILAN: a focus-enforcement system with AI-driven learning verification.
- Semantic distraction detection with measured precision and recall, benchmarked against an on-device model.
- Hybrid RAG pipeline (`pgvector`, BM25, cross-encoder reranker) with retrieval measured by recall@5 and MRR, and a groundedness verifier that filters unsupported questions.
- Rubric-based LLM grading with human agreement measured (Cohen's kappa).
- Multi-signal answer authenticity scoring from typing dynamics and follow-up verification.
- Adversarial evaluation: prompt-injection attack set and bypass red-teaming with before and after results.
- Event-sourced backend with row-level security, async export pipeline, retention policy and audit logging.
- Real-world trial with measured outcomes.

## 15. Next step

Create the repo, set up Supabase, and build a minimal extension that sends the active tab URL to the backend. The first deliverable to ask for is the Supabase schema with RLS policies, the 60-day purge that skips the score tables, and the score snapshot structure.
