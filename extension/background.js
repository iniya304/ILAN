import { env, pipeline } from "@huggingface/transformers";
import { cosineSimilarity } from "./relevance-math.js";

const HEARTBEAT_ALARM = "ilan-heartbeat";
const STATE_KEY = "ilanState";
const CONFIG_KEY = "ilanConfig";
const TOKEN_KEY = "ilanTokens";
const RELEVANCE_MODEL = "Xenova/all-MiniLM-L6-v2";
const MAX_PAGE_TEXT_CHARS = 4000;
env.backends.onnx.wasm.wasmPaths = {
  mjs: chrome.runtime.getURL("ort-wasm-simd-threaded.asyncify.mjs"),
  wasm: chrome.runtime.getURL("ort-wasm-simd-threaded.asyncify.wasm"),
};
let featureExtractorPromise = null;
let cachedSyllabusText = null;
let cachedSyllabusEmbedding = null;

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

async function getFeatureExtractor() {
  if (!featureExtractorPromise) {
    featureExtractorPromise = pipeline("feature-extraction", RELEVANCE_MODEL, { dtype: "q8" })
      .catch((error) => {
        featureExtractorPromise = null;
        throw error;
      });
  }
  return featureExtractorPromise;
}

async function embedText(text) {
  const extractor = await getFeatureExtractor();
  const result = await extractor(text, { pooling: "mean", normalize: true });
  return Array.from(result.data);
}

async function getSyllabusEmbedding(syllabusText) {
  if (cachedSyllabusText !== syllabusText || !cachedSyllabusEmbedding) {
    cachedSyllabusText = syllabusText;
    cachedSyllabusEmbedding = await embedText(syllabusText);
  }
  return cachedSyllabusEmbedding;
}

async function scorePageRelevance(syllabusText, pageText) {
  const syllabusEmbedding = await getSyllabusEmbedding(syllabusText);
  const pageEmbedding = await embedText(pageText);
  return cosineSimilarity(syllabusEmbedding, pageEmbedding);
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

async function authenticatedFetch(config, tokens, url, options) {
  let activeTokens = tokens;
  const request = () =>
    fetch(url, {
      ...options,
      headers: {
        ...options.headers,
        Authorization: `Bearer ${activeTokens.accessToken}`,
      },
    });
  let response = await request();
  if (response.status === 401) {
    activeTokens = await refreshAccessToken(config, activeTokens);
    response = await request();
  }
  return { response, tokens: activeTokens };
}

async function sendApiEvent(config, tokens, sessionId, type, payload) {
  const { response, tokens: updatedTokens } = await authenticatedFetch(
    config,
    tokens,
    apiUrl(config, "/events"),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, type, payload }),
    },
  );
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    const error = new Error(result.detail || `Event request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  const result = await response.json().catch(() => ({}));
  return { tokens: updatedTokens, result };
}

function findBlockedRule(urlValue, siteRules) {
  let hostname;
  try {
    hostname = new URL(urlValue).hostname.toLowerCase();
  } catch {
    return null;
  }
  return siteRules.find(({ domain }) => hostname === domain || hostname.endsWith(`.${domain}`)) || null;
}

async function applySiteRules(siteRules) {
  const existing = await chrome.declarativeNetRequest.getDynamicRules();
  const addRules = siteRules.map((rule, index) => ({
    id: index + 1,
    priority: 1,
    action: { type: "block" },
    condition: {
      requestDomains: [rule.domain],
      resourceTypes: ["main_frame"],
    },
  }));
  await chrome.declarativeNetRequest.updateDynamicRules({
    removeRuleIds: existing.map((rule) => rule.id),
    addRules,
  });
}

async function fetchSiteRules(config, tokens) {
  const { response, tokens: updatedTokens } = await authenticatedFetch(
    config,
    tokens,
    apiUrl(config, "/site-rules"),
    { method: "GET" },
  );
  const rules = await response.json().catch(() => []);
  if (!response.ok || !Array.isArray(rules)) {
    throw new Error("Could not load the parent-configured site blocklist.");
  }
  return { rules, tokens: updatedTokens };
}

async function recordEvent(type, payload) {
  const { state, config, tokens } = await getState();
  if (!state || state.status !== "active" || !config || !tokens) return;

  try {
    const { tokens: updatedTokens, result } = await sendApiEvent(config, tokens, state.sessionId, type, payload);
    const nextState = { ...state, lastError: null };
    if (type === "heartbeat") nextState.lastHeartbeatAt = new Date().toISOString();
    if (type === "violation" && Number.isInteger(result.violation_count)) {
      nextState.violationCount = result.violation_count;
      nextState.lastViolationWarning = result.violation_count < 3
        ? `Blocked site warning ${result.violation_count} of 2.`
        : "Parent alert recorded after the third blocked-site attempt.";
    }
    await chrome.storage.session.set({
      [STATE_KEY]: nextState,
      [TOKEN_KEY]: updatedTokens,
    });
  } catch (error) {
    if (error.status === 409) {
      const completed = error.message === "Study duration has elapsed";
      await chrome.storage.session.set({
        [STATE_KEY]: {
          ...state,
          status: completed ? "completed" : "ended",
          endedAt: new Date().toISOString(),
          lastError: null,
        },
      });
      await chrome.alarms.clear(HEARTBEAT_ALARM);
      await applySiteRules([]);
    } else {
      await chrome.storage.session.set({
        [STATE_KEY]: { ...state, lastError: error.message || "Event request failed." },
      });
    }
  }
}

async function recordActiveTab(tabId) {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (!tab.url || !/^https?:\/\//i.test(tab.url)) return;
    const { state } = await getState();
    let relevance = {};
    const locationKey = `${tabId}:${tab.url}`;
    if (
      state?.status === "active"
      && state.semanticEnabled
      && state.lastRelevanceLocation !== locationKey
    ) {
      try {
        const [page] = await chrome.scripting.executeScript({
          target: { tabId },
          args: [MAX_PAGE_TEXT_CHARS],
          func: (maxChars) => (document.body?.innerText || "").slice(0, maxChars),
        });
        const pageText = typeof page?.result === "string" ? page.result.trim() : "";
        if (pageText) {
          const score = await scorePageRelevance(
            state.syllabusText || "",
            `${tab.title || ""}\n${pageText}`,
          );
          relevance = {
            relevance_score: Number(Math.max(-1, Math.min(1, score)).toFixed(4)),
            relevance_model: RELEVANCE_MODEL,
          };
        }
      } catch {
        const current = await getState();
        if (current.state?.status === "active") {
          await chrome.storage.session.set({
            [STATE_KEY]: {
              ...current.state,
              lastRelevanceError: "On-device similarity could not run. Check site access and internet for the first model download.",
            },
          });
        }
      }
    }
    await recordEvent("tab_change", {
      url: tab.url,
      title: (tab.title || "").slice(0, 300),
      ...relevance,
    });
    if (Object.keys(relevance).length) {
      const current = await getState();
      if (current.state?.status === "active" && current.state.sessionId === state.sessionId) {
        await chrome.storage.session.set({
          [STATE_KEY]: {
            ...current.state,
            lastRelevanceLocation: locationKey,
            lastRelevanceError: null,
          },
        });
      }
    }
  } catch (error) {
    const { state } = await getState();
    if (state) {
      await chrome.storage.session.set({
        [STATE_KEY]: { ...state, lastError: error.message || "Could not read the active tab." },
      });
    }
  }
}

async function recordBlockedNavigation(details) {
  const { state } = await getState();
  if (!state || state.status !== "active") return;
  const rule = findBlockedRule(details.url, state.siteRules || []);
  if (!rule) return;
  await recordEvent("violation", { domain: rule.domain });
  try {
    await chrome.tabs.update(details.tabId, { url: chrome.runtime.getURL("blocked.html") });
  } catch (error) {
    const { state: currentState } = await getState();
    if (currentState) {
      await chrome.storage.session.set({
        [STATE_KEY]: { ...currentState, lastError: error.message || "Could not show the blocked-site page." },
      });
    }
  }
}

async function startSession({ config, tokens, syllabusText, semanticEnabled = false }) {
  await chrome.storage.session.set({ [CONFIG_KEY]: config, [TOKEN_KEY]: tokens });
  const siteRuleData = await fetchSiteRules(config, tokens);
  tokens = siteRuleData.tokens;
  await applySiteRules(siteRuleData.rules);
  let response;
  try {
    response = await fetch(apiUrl(config, "/sessions/start"), {
      method: "POST",
      headers: {
        Authorization: `Bearer ${tokens.accessToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ syllabus_text: syllabusText }),
    });
  } catch (error) {
    await applySiteRules([]);
    throw error;
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    await applySiteRules([]);
    throw new Error(result.detail || `Could not start session (${response.status}).`);
  }

  await chrome.storage.session.set({
    [STATE_KEY]: {
      sessionId: result.id,
      startedAt: result.started_at,
      plannedMinutes: result.planned_minutes,
      syllabusText: result.syllabus_text,
      siteRules: siteRuleData.rules,
      semanticEnabled,
      lastRelevanceLocation: null,
      lastRelevanceError: null,
      violationCount: result.violation_count || 0,
      lastViolationWarning: null,
      status: "active",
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

async function endSession() {
  const { state, config, tokens } = await getState();
  if (!state || state.status !== "active" || !config || !tokens) {
    throw new Error("No active session to end.");
  }

  const { response, tokens: updatedTokens } = await authenticatedFetch(
    config,
    tokens,
    apiUrl(config, "/sessions/end"),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId }),
    },
  );
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.detail || `Could not end session (${response.status}).`);
  }

  const endedState = {
    ...state,
    status: result.status,
    endedAt: result.ended_at,
    lastError: null,
  };
  await chrome.storage.session.set({ [STATE_KEY]: endedState, [TOKEN_KEY]: updatedTokens });
  await chrome.alarms.clear(HEARTBEAT_ALARM);
  await applySiteRules([]);
  return { ok: true, state: endedState };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type === "start_session") {
    startSession(message)
      .then(sendResponse)
      .catch((error) => sendResponse({ ok: false, error: error.message || "Could not start session." }));
    return true;
  }
  if (message.type === "end_session") {
    endSession()
      .then(sendResponse)
      .catch((error) => sendResponse({ ok: false, error: error.message || "Could not end session." }));
    return true;
  }
  if (message.type === "clear_session") {
    chrome.storage.session.remove(STATE_KEY)
      .then(() => sendResponse({ ok: true }))
      .catch((error) => sendResponse({ ok: false, error: error.message || "Could not clear session." }));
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
  if (tab.active && (changeInfo.url || changeInfo.title || changeInfo.status === "complete")) recordActiveTab(tabId);
});

chrome.webNavigation.onBeforeNavigate.addListener((details) => {
  if (details.frameId === 0 && details.tabId >= 0) recordBlockedNavigation(details);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === HEARTBEAT_ALARM) {
    recordEvent("heartbeat", { client_time: new Date().toISOString() });
  }
});

async function clearRulesIfNoActiveSession() {
  const { state } = await getState();
  if (!state || state.status !== "active") await applySiteRules([]);
}

chrome.runtime.onStartup.addListener(clearRulesIfNoActiveSession);
chrome.runtime.onInstalled.addListener(clearRulesIfNoActiveSession);
