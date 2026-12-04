# ILAN database design

Migrations, applied in order in the Supabase SQL Editor (later: `supabase/migrations/`):

1. `01_schema_rls.sql`: tables, Row Level Security, storage policies
2. `02_integrity_indexes_retention.sql`: integrity constraints, topics junction, indexes, 60-day purge
3. `04_backend_settings_audit.sql`: preserve the acting parent when the service-role API writes duration settings
4. `05_session_syllabus_notes.sql`: session syllabus and session-linked extracted note text
5. `06_monitoring_alerts.sql`: parent-managed blocked domains, violation counts, and missed-heartbeat alerts
6. `07_note_chunks.sql`: heading-aware chunks and vector-ready storage for uploaded notes
7. `08_note_retrieval.sql`: service-role-only RPCs for session-scoped corpus and dense retrieval
8. `09_note_processing_consent.sql`: parent/child consent state for external note processing
9. `10_quiz_pipeline.sql`: consent-gated quiz, question, citation, and grade storage
10. `11_authenticity_signals.sql`: separate parent/child consent and derived answer-interaction summaries
11. `12_rewards_reports.sql`: completion/streak badges and stored UTC daily summaries

```mermaid
erDiagram
  PROFILES ||--o{ FAMILY_LINKS : "is parent in"
  PROFILES ||--o{ FAMILY_LINKS : "is member in"
  PROFILES ||--o| STUDY_SETTINGS : "has one"
  PROFILES ||--o{ SESSIONS : runs
  SESSIONS ||--o{ EVENTS : logs
  SESSIONS ||--o{ QUIZ_ATTEMPTS : "may have"
  SESSIONS ||--o| QUIZZES : generates
  QUIZZES ||--o{ QUIZ_QUESTIONS : contains
  SESSIONS ||--o{ SESSION_TOPICS : covers
  SESSIONS ||--o{ SESSION_ALERTS : triggers
  TOPICS ||--o{ SESSION_TOPICS : "appears in"
  PROFILES ||--o{ TOPICS : studies
  PROFILES ||--o{ NOTES : uploads
  NOTES ||--o{ NOTE_CHUNKS : indexes
  NOTE_CHUNKS ||--o{ QUESTION_CHUNKS : supports
  QUIZ_QUESTIONS ||--o{ QUESTION_CHUNKS : cites
  PROFILES ||--o{ NOTE_PROCESSING_CONSENTS : grants
  PROFILES ||--o{ AUTHENTICITY_SIGNAL_CONSENTS : grants
  PROFILES ||--o{ SITE_RULES : configures
  PROFILES ||--o{ SESSION_ALERTS : receives
  PROFILES ||--o{ BADGES : earns
  PROFILES ||--o{ DAILY_REPORTS : has
  PROFILES ||--o{ EXPORT_JOBS : "data of"
```

## Decisions and why

| Decision | Reason |
|---|---|
| Emails and passwords live only in Supabase `auth.users` | Auth already enforces unique emails. Copying them into `profiles` would create two sources of truth. No phone number is stored: a minor's phone is not needed (data minimization). Add one only if SMS alerts are built, with a unique constraint and an E.164 format check. |
| `family_links` is a many-to-many junction (parent, member) | A child can have two parents, and a parent can have several children and viewers. |
| `topics` + `session_topics` is a many-to-many junction | A topic recurs across sessions, and a session covers many topics. This is the base for mastery tracking. |
| `child_id` is repeated on `events` and `quiz_attempts` | Deliberate denormalization: faster RLS checks and simple per-child retention and export. A composite foreign key `(session_id, child_id)` makes divergence impossible. |
| `rubric`, `authenticity` stored as JSONB snapshots | Scores and consented answer-interaction summaries stay explainable after raw events are purged ("snapshot, don't reference"). No authenticity classification is calibrated. |
| `audit_log` has no foreign keys and a no-update/no-delete trigger | Audit rows must survive account deletion and cannot be rewritten. |
| Roles come from `profiles`, set by a trigger from server-only `app_metadata` | Users can edit `user_metadata`, so it is never trusted. |
| Small tables, few indexes | Estimated about 1,000 events per child per day, so about 60,000 rows at the 60-day limit. Partitioning would be over-engineering here. |

## Indexes (all foreign keys used in queries are covered)

`sessions(child_id, started_at desc)`, `events(child_id, created_at)`, `events(session_id)`,
`events` BRIN on `created_at` (purge), `quiz_attempts(child_id, created_at desc)`,
`quiz_attempts(session_id)`, `notes(child_id, created_at desc)`, `export_jobs(child_id, created_at desc)`,
`audit_log(child_id, created_at desc)`, `session_topics(topic_id)`, unique `topics(child_id, lower(name))`.
`badges(child_id, awarded_at desc)` and `daily_reports(child_id, report_date desc)`.
`note_chunks(child_id, note_id)` and a partial HNSW cosine index over non-null `note_chunks.embedding`.
`quizzes(child_id, created_at desc)`, `quiz_questions(quiz_id, position)`, and
`question_chunks(note_id, chunk_index)`.
Primary-key and unique constraints are indexed by Postgres automatically; plain foreign keys are not.

## Tables still to add (with the feature that needs them)

- Quiz pipeline tables are added in migration 10. Completed attempts snapshot question text, rubric grades, answer excerpts, and citations so results remain explainable if notes are later deleted.
- Migration 11 adds separate parent/child consent for answer-interaction metrics, stores only aggregate input timing/counts, and snapshots them on completed attempts. The event log contains the same summaries and remains subject to 60-day retention.
- Migration 12 implements badge-only rewards for the first completed session and 3-/7-day completion streaks. Points, ranking, and parent-defined redemptions are intentionally not included.
- Migration 12 stores UTC daily report summaries; `pg_cron` must be enabled and configured to schedule generation.
- Adaptive quizzing: `topic_mastery` (child, topic).
- Parent deletion with 7-day grace: `deletion_requests`.
- Family-configured block domains: `site_rules` (implemented in migration 06).

## Migration plan

- Treat each applied SQL file as immutable. Every change is a new numbered file.
- Move to the Supabase CLI when you start the extension and dashboard: `supabase init`, `supabase migration new <name>`, `supabase db reset` (local rebuild), `supabase db push` (apply to the hosted project).
- Use two Supabase projects (the free plan allows two): one for development, one for the trial.
- In CI, apply all migrations to an empty database and run `db/tests/`. These tests already caught real bugs.
- Make risky changes in steps: add the new column, backfill, switch the code, then drop the old one.

## Backups and recovery

- Do not assume the free plan backs anything up. The pricing summary I found lists daily backups (7-day retention) under Pro. Check your project's Backups page.
- On the free plan: take a regular `pg_dump` of the database (connection string from the dashboard's Connect panel, or `supabase db dump`), encrypt it, and store it outside the repo.
- A backup you have never restored is not a backup. Restore it into a scratch database once and run `db/tests/`.
- The parent export (scores, reports) is a second, human-readable safety net.
- Backups also hold data the 60-day purge removed. Keep backups short-lived (for example 14 days) so they do not undermine the retention policy.
- Not yet tested: the backup and restore commands themselves.
