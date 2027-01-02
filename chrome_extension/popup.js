const dot = document.getElementById("dot");
const statusEl = document.getElementById("status");
const toggleBtn = document.getElementById("toggle");
const tokenInput = document.getElementById("token");
const saveTokenBtn = document.getElementById("saveToken");
const hintEl = document.getElementById("hint");

function render(res) {
  const connected = !!res?.connected;
  const enabled = res?.enabled !== false;
  const hasToken = !!res?.hasToken;
  const authError = !!res?.authError;
  if (!enabled) {
    dot.className = "dot";
    statusEl.textContent = "Paused";
  } else if (authError) {
    dot.className = "dot warn";
    statusEl.textContent = "Auth failed";
    hintEl.textContent = "Token rejected. Paste the current token from %APPDATA%\\Jarvis-Beta\\ext_bridge_token.txt.";
  } else if (!hasToken) {
    dot.className = "dot warn";
    statusEl.textContent = "Needs token";
  } else if (connected) {
    dot.className = "dot on";
    statusEl.textContent = "Connected";
  } else {
    dot.className = "dot";
    statusEl.textContent = "Waiting";
  }
  toggleBtn.textContent = enabled ? "Pause" : "Resume";
  toggleBtn.dataset.enabled = String(enabled);
}

chrome.runtime.sendMessage({ type: "getStatus" }, (res) => {
  if (!res?.connected && res?.hasToken && !res?.authError) {
    chrome.runtime.sendMessage({ type: "reconnect" });
  }
  render(res);
});

toggleBtn.addEventListener("click", () => {
  const cur = toggleBtn.dataset.enabled !== "false";
  chrome.runtime.sendMessage({ type: "setEnabled", enabled: !cur }, render);
});

saveTokenBtn.addEventListener("click", () => {
  const tok = String(tokenInput.value || "").trim();
  if (!tok) return;
  chrome.runtime.sendMessage({ type: "setToken", token: tok }, (res) => {
    tokenInput.value = "";
    hintEl.textContent = "Token saved locally. Connecting to 127.0.0.1:9223...";
    render(res);
    setTimeout(() => chrome.runtime.sendMessage({ type: "getStatus" }, render), 400);
  });
});
