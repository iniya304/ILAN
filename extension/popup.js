const connectSection = document.getElementById("connect");
const sessionSection = document.getElementById("session");
const statusElement = document.getElementById("status");
const errorElement = document.getElementById("error");
const startButton = document.getElementById("start");
const endButton = document.getElementById("end-session");
const startAnotherButton = document.getElementById("start-another");

function getOrigin(value, field, allowLocalHttp) {
  let url;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${field} must be a valid URL.`);
  }
  const isLocal = ["localhost", "127.0.0.1"].includes(url.hostname);
  if (url.username || url.password || url.search || url.hash || url.pathname !== "/") {
    throw new Error(`${field} must contain only the server origin.`);
  }
  if (url.protocol !== "https:" && !(allowLocalHttp && isLocal && url.protocol === "http:")) {
    throw new Error(`${field} must use HTTPS (HTTP is allowed for localhost).`);
  }
  return url.origin;
}

async function requestServerPermissions(apiUrl, supabaseUrl, semanticEnabled) {
  const origins = [`${apiUrl}/*`, `${supabaseUrl}/*`];
  if (semanticEnabled) {
    origins.push(
      "http://*/*",
      "https://*/*",
      "https://huggingface.co/*",
      "https://hf.co/*",
      "https://*.hf.co/*",
      "https://cdn-lfs.huggingface.co/*",
      "https://cas-bridge.xethub.hf.co/*",
    );
  }
  const granted = await chrome.permissions.request({ origins });
  if (!granted) {
    throw new Error(
      semanticEnabled
        ? "Allow the requested API, site, and model-host access, or leave on-device topic similarity disabled."
        : "Allow access to the API and Supabase origins to continue.",
    );
  }
}

async function loadConfig() {
  const values = await chrome.storage.session.get("ilanConfig");
  if (!values.ilanConfig) return;
  document.getElementById("api-url").value = values.ilanConfig.apiUrl;
  document.getElementById("supabase-url").value = values.ilanConfig.supabaseUrl;
  document.getElementById("publishable-key").value = values.ilanConfig.publishableKey;
}

async function signIn(config, email, password) {
  const response = await fetch(
    `${config.supabaseUrl}/auth/v1/token?grant_type=password`,
    {
      method: "POST",
      headers: {
        apikey: config.publishableKey,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ email, password }),
    },
  );
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.access_token) {
    throw new Error(result.msg || result.message || result.error_description || "Sign-in failed.");
  }
  return {
    accessToken: result.access_token,
    refreshToken: result.refresh_token,
  };
}

function showStatus(state) {
  if (!state) {
    connectSection.hidden = false;
    sessionSection.hidden = true;
    return;
  }
  connectSection.hidden = true;
  sessionSection.hidden = false;
  const active = state.status === "active";
  const lines = [
    `Session ${active ? "active" : state.status}`,
    `Planned duration: ${state.plannedMinutes} minutes`,
    `Started: ${new Date(state.startedAt).toLocaleString()}`,
  ];
  if (state.syllabusText) lines.push(`Syllabus: ${state.syllabusText}`);
  if (state.semanticEnabled) {
    lines.push("On-device topic similarity enabled; scores are uncalibrated.");
    if (state.lastRelevanceError) lines.push(state.lastRelevanceError);
  }
  if (state.lastViolationWarning) lines.push(state.lastViolationWarning);
  if (active) {
    lines.push(`Last heartbeat: ${state.lastHeartbeatAt ? new Date(state.lastHeartbeatAt).toLocaleTimeString() : "waiting"}`);
  } else if (state.endedAt) {
    lines.push(`Ended: ${new Date(state.endedAt).toLocaleString()}`);
  }
  if (state.lastError) lines.push(`Monitoring error: ${state.lastError}`);
  statusElement.textContent = lines.join("\n");
  endButton.hidden = !active;
  startAnotherButton.hidden = active;
}

async function updateStatus() {
  const response = await chrome.runtime.sendMessage({ type: "get_status" });
  if (!response || !response.ok) {
    errorElement.textContent = response?.error || "Could not read session status.";
    return;
  }
  showStatus(response.state);
}

startButton.addEventListener("click", async () => {
  errorElement.textContent = "";
  startButton.disabled = true;
  try {
    const apiUrl = getOrigin(document.getElementById("api-url").value.trim(), "ILAN API URL", true);
    const supabaseUrl = getOrigin(document.getElementById("supabase-url").value.trim(), "Supabase URL", true);
    const publishableKey = document.getElementById("publishable-key").value.trim();
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    const syllabusText = document.getElementById("syllabus").value.trim();
    const semanticEnabled = document.getElementById("semantic-relevance").checked;
    if (!publishableKey || !email || !password) {
      throw new Error("Enter the publishable key, child account email, and password.");
    }
    if (!syllabusText) throw new Error("Enter today's syllabus before starting a session.");

    await requestServerPermissions(apiUrl, supabaseUrl, semanticEnabled);
    const config = { apiUrl, supabaseUrl, publishableKey };
    const tokens = await signIn(config, email, password);
    document.getElementById("password").value = "";

    const response = await chrome.runtime.sendMessage({ type: "start_session", config, tokens, syllabusText, semanticEnabled });
    if (!response || !response.ok) throw new Error(response?.error || "Could not start session.");
    showStatus(response.state);
  } catch (error) {
    errorElement.textContent = error.message || "Could not start session.";
  } finally {
    startButton.disabled = false;
  }
});

endButton.addEventListener("click", async () => {
  errorElement.textContent = "";
  endButton.disabled = true;
  try {
    const response = await chrome.runtime.sendMessage({ type: "end_session" });
    if (!response || !response.ok) throw new Error(response?.error || "Could not end session.");
    showStatus(response.state);
  } catch (error) {
    errorElement.textContent = error.message || "Could not end session.";
  } finally {
    endButton.disabled = false;
  }
});

startAnotherButton.addEventListener("click", async () => {
  errorElement.textContent = "";
  const response = await chrome.runtime.sendMessage({ type: "clear_session" });
  if (!response || !response.ok) {
    errorElement.textContent = response?.error || "Could not start another session.";
    return;
  }
  showStatus(null);
});

loadConfig().then(updateStatus).catch((error) => {
  errorElement.textContent = error.message || "Could not load extension state.";
});
setInterval(() => updateStatus(), 5000);
