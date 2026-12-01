# ILAN Study Monitor extension

This minimal Manifest V3 extension starts a child session through the FastAPI backend, records HTTP(S) active-tab URL/title changes, and sends a heartbeat every 30 seconds.

## Load locally

1. Start the backend with `uvicorn app.main:app --reload` from `backend`.
2. In Chrome, open `chrome://extensions`, enable **Developer mode**, and choose **Load unpacked**.
3. Select this `extension` directory.
4. Open the extension popup and enter the API URL, Supabase project URL, publishable key, and child account credentials.
5. Approve access to the API and Supabase origins, then start the session.

The password is used only for the Supabase sign-in request. Access and refresh tokens and connection settings use `chrome.storage.session`, and are cleared when the browser session ends. The extension requests host access only for the two entered origins. Do not enter a Supabase secret/service-role key.

This slice does not yet include a session-end endpoint, blocklist, or violation handling. The backend currently keeps a session active after it starts; end-session behavior must be added before repeated sessions can be run for the same child.
