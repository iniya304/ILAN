# ILAN Study Monitor extension

This Manifest V3 extension starts or resumes a child session through the FastAPI backend, records HTTP(S) active-tab URL/title changes, and sends a heartbeat every 30 seconds. It applies the child's parent-configured blocked-domain rules during active sessions and reports matching navigation attempts. The backend enforces the rolling 24-hour study-time budget; expired sessions are completed and early endings are recorded as abandoned.

## Load locally

1. Start the backend with `uvicorn app.main:app --reload` from `backend`.
2. In Chrome, open `chrome://extensions`, enable **Developer mode**, and choose **Load unpacked**.
3. Select this `extension` directory.
4. Open the extension popup and enter the API URL, Supabase project URL, publishable key, and child account credentials.
5. Approve access to the API and Supabase origins, then start the session.

The password is used only for the Supabase sign-in request. Access and refresh tokens and connection settings use `chrome.storage.session`, and are cleared when the browser session ends. The extension requests host access only for the two entered origins. Do not enter a Supabase secret/service-role key.

Parents manage domains through the backend's `GET`, `POST`, and `DELETE /children/{child_id}/site-rules` endpoints. Rule changes take effect when the next session starts. The first two reported attempts show a child warning; the third creates a parent alert record. Parent dashboard display and email/push delivery are not implemented yet. Missed-heartbeat alerts require the `pg_cron` schedule documented in `db/06_monitoring_alerts.sql`.
