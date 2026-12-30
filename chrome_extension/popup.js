const dot = document.getElementById("dot");
const statusEl = document.getElementById("status");
const toggleBtn = document.getElementById("toggle");

function render(res) {
  const connected = !!res?.connected;
  const enabled = res?.enabled !== false;
  dot.className = "dot" + (connected && enabled ? " on" : "");
  statusEl.textContent = !enabled ? "Paused" : (connected ? "Connected" : "Waiting");
  toggleBtn.textContent = enabled ? "Pause" : "Resume";
  toggleBtn.dataset.enabled = String(enabled);
}

chrome.runtime.sendMessage({ type: "getStatus" }, (res) => {
  if (!res?.connected) chrome.runtime.sendMessage({ type: "reconnect" });
  render(res);
});

toggleBtn.addEventListener("click", () => {
  const cur = toggleBtn.dataset.enabled !== "false";
  chrome.runtime.sendMessage({ type: "setEnabled", enabled: !cur }, render);
});
