const HEARTBEAT_ALARM = "ilan-heartbeat";
const STATE_KEY = "ilanState";
const CONFIG_KEY = "ilanConfig";
const TOKEN_KEY = "ilanTokens";

async function getState() {
  const values = await chrome.storage.session.get([STATE_KEY, CONFIG_KEY, TOKEN_KEY]);
  return {
    state: values[STATE_KEY] || null,
    config: values[CONFIG_KEY] || null,
    tokens: values[TOKEN_KEY] || null,
  };
}

function apiUrl(config, path) {
  return `${config.apiUrl.replace(/\/+$/, "")}${path}`;
}

async function refreshAccessToken(config, tokens) {
  if (!tokens.refreshToken) {
    throw new Error("Sign-in expired. Sign in again to continue.");
  }
  const response = await fetch(
    `${config.supabaseUrl.replace(/\/+$/, "")}/auth/v1/token?grant_type=refresh_token`,
    {
      method: "POST",
      headers: {
        apikey: config.publishableKey,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ refresh_token: tokens.refreshToken }),
    },
  );
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.access_token) {
    throw new Error("Sign-in expired. Sign in again to continue.");
  }
  const renewed = {
    accessToken: result.access_token,
    refreshToken: result.refresh_token || tokens.refreshToken,
  };
  await chrome.storage.session.set({ [TOKEN_KEY]: renewed });
  return renewed;
}

async function sendApiEvent(config, tokens, sessionId, type, payload) {
  let activeTokens = tokens;
  let response = await fetch(apiUrl(config, "/events"), {
    method: "POST",
    headers: {
      Authorization: `Bearer ${activeTokens.accessToken}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ session_id: sessionId, type, payload }),
  });
  if (response.status === 401) {
    activeTokens = await refreshAccessToken(config, activeTokens);
    response = await fetch(apiUrl(config, "/events"), {
      method: "POST",
      headers: {
        Authorization: `Bearer ${activeTokens.accessToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ session_id: sessionId, type, payload }),
    });
  }
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(result.detail || `Event request failed (${response.status}).`);
  }
  return activeTokens;
}

async function recordEvent(type, payload) {
  const { state, config, tokens } = await getState();
  if (!state || !config || !tokens) return;

  try {
    const updatedTokens = await sendApiEvent(config, tokens, state.sessionId, type, payload);
    const nextState = { ...state, lastError: null };
    if (type === "heartbeat") nextState.lastHeartbeatAt = new Date().toISOString();
    await chrome.storage.session.set({
      [STATE_KEY]: nextState,
      [TOKEN_KEY]: updatedTokens,
    });
  } catch (error) {
    await chrome.storage.session.set({
      [STATE_KEY]: { ...state, lastError: error.message || "Event request failed." },
    });
  }
}

async function recordActiveTab(tabId) {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (!tab.url || !/^https?:\/\//i.test(tab.url)) return;
    await recordEvent("tab_change", {
      url: tab.url,
      title: (tab.title || "").slice(0, 300),
    });
  } catch (error) {
    const { state } = await getState();
    if (state) {
      await chrome.storage.session.set({
        [STATE_KEY]: { ...state, lastError: error.message || "Could not read the active tab." },
      });
    }
  }
}

async function startSession({ config, tokens }) {
  await chrome.storage.session.set({ [CONFIG_KEY]: config, [TOKEN_KEY]: tokens });
  const response = await fetch(apiUrl(config, "/sessions/start"), {
    method: "POST",
    headers: { Authorization: `Bearer ${tokens.accessToken}` },
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.detail || `Could not start session (${response.status}).`);
  }

  await chrome.storage.session.set({
    [STATE_KEY]: {
      sessionId: result.id,
      startedAt: result.started_at,
      plannedMinutes: result.planned_minutes,
      lastHeartbeatAt: null,
      lastError: null,
    },
  });
  await chrome.alarms.create(HEARTBEAT_ALARM, { periodInMinutes: 0.5 });

  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (tab && tab.id !== undefined) await recordActiveTab(tab.id);
  await recordEvent("heartbeat", { client_time: new Date().toISOString() });

  const { state } = await getState();
  return { ok: true, state };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type === "start_session") {
    startSession(message)
      .then(sendResponse)
      .catch((error) => sendResponse({ ok: false, error: error.message || "Could not start session." }));
    return true;
  }
  if (message.type === "get_status") {
    getState()
      .then(({ state }) => sendResponse({ ok: true, state }))
      .catch((error) => sendResponse({ ok: false, error: error.message || "Could not read session status." }));
    return true;
  }
  return false;
});

chrome.tabs.onActivated.addListener(({ tabId }) => {
  recordActiveTab(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (tab.active && (changeInfo.url || changeInfo.title)) recordActiveTab(tabId);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === HEARTBEAT_ALARM) {
    recordEvent("heartbeat", { client_time: new Date().toISOString() });
  }
});
