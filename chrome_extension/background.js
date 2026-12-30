const WS_URL = "ws://127.0.0.1:9223";
let ws = null;
let enabled = true;
let bridgeToken = "";
let authError = false;
let connecting = false;
let reconnectTimer = null;
let reconnectDelayMs = 2500;

chrome.storage.local.get({ jarvisEnabled: true, jarvisToken: "" }, (res) => {
  enabled = res.jarvisEnabled !== false;
  bridgeToken = String(res.jarvisToken || "").trim();
  updateBadge();
  if (enabled && bridgeToken) connect();
});

chrome.alarms.create("jarvis-keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "jarvis-keepalive" && enabled && bridgeToken && !authError) connect();
});

function clearReconnectTimer() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function scheduleReconnect() {
  if (!enabled || !bridgeToken || authError || reconnectTimer) return;
  const wait = reconnectDelayMs;
  reconnectDelayMs = Math.min(15000, Math.round(reconnectDelayMs * 1.5));
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, wait);
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "getStatus") {
    sendResponse({
      connected: ws?.readyState === WebSocket.OPEN,
      enabled,
      hasToken: !!bridgeToken,
      authError,
    });
    return true;
  }
  if (msg?.type === "setToken") {
    bridgeToken = String(msg.token || "").trim();
    authError = false;
    chrome.storage.local.set({ jarvisToken: bridgeToken });
    clearReconnectTimer();
    reconnectDelayMs = 2500;
    if (ws) {
      try {
        ws.close();
      } catch {}
      ws = null;
    }
    updateBadge();
    if (enabled && bridgeToken) connect();
    sendResponse({
      connected: ws?.readyState === WebSocket.OPEN,
      enabled,
      hasToken: !!bridgeToken,
      authError,
    });
    return true;
  }
  if (msg?.type === "setEnabled") {
    enabled = !!msg.enabled;
    chrome.storage.local.set({ jarvisEnabled: enabled });
    updateBadge();
    if (ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "state", enabled }));
    } else if (enabled && bridgeToken && !authError) {
      clearReconnectTimer();
      reconnectDelayMs = 2500;
      connect();
    } else {
      clearReconnectTimer();
    }
    sendResponse({
      connected: ws?.readyState === WebSocket.OPEN,
      enabled,
      hasToken: !!bridgeToken,
      authError,
    });
    return true;
  }
  if (msg?.type === "reconnect") {
    clearReconnectTimer();
    authError = false;
    reconnectDelayMs = 2500;
    if (enabled && bridgeToken) connect();
    sendResponse({ ok: true });
    return true;
  }
});

function updateBadge() {
  const open = ws?.readyState === WebSocket.OPEN;
  if (!enabled) {
    chrome.action.setBadgeText({ text: "OFF" });
    chrome.action.setBadgeBackgroundColor({ color: "#64748b" });
  } else if (!bridgeToken || authError) {
    chrome.action.setBadgeText({ text: "KEY" });
    chrome.action.setBadgeBackgroundColor({ color: "#d97706" });
  } else if (open) {
    chrome.action.setBadgeText({ text: "ON" });
    chrome.action.setBadgeBackgroundColor({ color: "#16a34a" });
  } else {
    chrome.action.setBadgeText({ text: "" });
  }
}

function connect() {
  if (!enabled || !bridgeToken || connecting || ws?.readyState === WebSocket.OPEN || ws?.readyState === WebSocket.CONNECTING) return;
  clearReconnectTimer();
  connecting = true;
  try {
    const sock = new WebSocket(WS_URL);
    ws = sock;
    sock.onopen = () => {
      connecting = false;
      authError = false;
      reconnectDelayMs = 2500;
      clearReconnectTimer();
      updateBadge();
      sock.send(JSON.stringify({ type: "hello", version: "1.0.0", enabled, token: bridgeToken }));
    };
    sock.onmessage = async (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!msg?.id || !msg?.cmd) return;
      try {
        const result = enabled
          ? await handleCommand(msg.cmd, msg.params || {})
          : { ok: false, error: "Jarvis extension is paused." };
        if (sock.readyState === WebSocket.OPEN) {
          sock.send(JSON.stringify({ id: msg.id, result }));
        }
      } catch (err) {
        if (sock.readyState === WebSocket.OPEN) {
          sock.send(JSON.stringify({ id: msg.id, result: { ok: false, error: String(err?.message || err) } }));
        }
      }
    };
    sock.onclose = (ev) => {
      connecting = false;
      if (ws === sock) ws = null;
      if (ev?.code === 1008) authError = true;
      updateBadge();
      scheduleReconnect();
    };
    sock.onerror = () => {
      connecting = false;
    };
  } catch {
    connecting = false;
    scheduleReconnect();
  }
}

function isHttpUrl(url) {
  return /^https?:\/\//i.test(String(url || ""));
}

async function getActiveHttpTab() {
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (active && isHttpUrl(active.url)) return active;
  const all = await chrome.tabs.query({});
  return all.find((t) => t.active && isHttpUrl(t.url)) || all.find((t) => isHttpUrl(t.url)) || null;
}

async function waitTabComplete(tabId, timeoutMs = 4000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === "complete") return tab;
    } catch {
      return null;
    }
    await new Promise((r) => setTimeout(r, 120));
  }
  return await chrome.tabs.get(tabId).catch(() => null);
}

async function waitDomSettled(tabId, beforeUrl, beforeTitle, timeoutMs = 1400, maxItems = 60) {
  const start = Date.now();
  let lastSig = "";
  let stableHits = 0;
  let lastSnap = null;
  let urlChanged = false;
  while (Date.now() - start < timeoutMs) {
    await new Promise((r) => setTimeout(r, 140));
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab && tab.status === "loading") {
        stableHits = 0;
        continue;
      }
    } catch {
      return lastSnap;
    }
    let snap = null;
    try {
      snap = await execInTab(tabId, domSnapshot, [maxItems]);
    } catch {
      stableHits = 0;
      continue;
    }
    if (!snap || typeof snap !== "object" || !snap.ok) {
      stableHits = 0;
      continue;
    }
    lastSnap = snap;
    if ((beforeUrl && snap.url !== beforeUrl) || (beforeTitle && snap.title !== beforeTitle)) {
      urlChanged = true;
    }
    if (snap.ready_state !== "complete" || snap.is_loading) {
      stableHits = 0;
      continue;
    }
    const sig = `${snap.url}|${snap.title}|${(snap.items || []).length}|${(snap.text_excerpt || "").slice(0, 120)}`;
    if (sig === lastSig) {
      stableHits++;
    } else {
      lastSig = sig;
      stableHits = 0;
    }
    if (stableHits >= 1 || (urlChanged && Date.now() - start >= 280)) {
      return snap;
    }
  }
  return lastSnap;
}

function attachSnapFields(res, snap) {
  if (!snap || typeof snap !== "object" || !snap.ok) return res;
  res.dom_items = (snap.items || []).slice(0, 50);
  res.items = (snap.items || []).slice(0, 60);
  res.file_inputs = (snap.file_inputs || []).slice(0, 12);
  res.text_excerpt = snap.text_excerpt || "";
  res.scroll = snap.scroll || {};
  res.url = snap.url || res.url || "";
  res.title = snap.title || res.title || "";
  res.ready_state = snap.ready_state || "";
  res.has_canvas = !!snap.has_canvas;
  res.is_loading = !!snap.is_loading;
  res.needs_vision = !!snap.needs_vision;
  res.modal_open = !!snap.modal_open;
  res.settled = !snap.is_loading && snap.ready_state === "complete";
  return res;
}

async function execInTab(tabId, func, args = []) {
  const out = await chrome.scripting.executeScript({
    target: { tabId },
    world: "ISOLATED",
    func,
    args,
  });
  return out?.[0]?.result;
}

async function handleCommand(cmd, params) {
  if (cmd === "status") {
    const all = await chrome.tabs.query({});
    return {
      ok: true,
      connected: true,
      tabs: all.filter((t) => isHttpUrl(t.url)).slice(0, 12).map((t) => ({
        id: String(t.id),
        title: (t.title || "").slice(0, 60),
        url: (t.url || "").slice(0, 120),
        active: !!t.active,
      })),
    };
  }

  if (cmd === "focus_tab") {
    const rawUrl = String(params.url || "").trim();
    const rawQuery = String(params.query || "").trim().toLowerCase();
    const normHost = (h) => String(h || "").toLowerCase().replace(/^www\./, "");
    const baseDomain = (h) => {
      const parts = normHost(h).split(".").filter(Boolean);
      return parts.length >= 2 ? parts.slice(-2).join(".") : normHost(h);
    };
    const isSearchResultsTitle = (t) => /( - google search| - bing| - duckduckgo| - yahoo search)/i.test(t || "");
    const all = await chrome.tabs.query({});
    let target = null;
    if (rawUrl && isHttpUrl(rawUrl)) {
      let parsedTarget = null;
      try { parsedTarget = new URL(rawUrl); } catch {}
      if (parsedTarget) {
        const tHost = normHost(parsedTarget.hostname);
        const tBase = baseDomain(tHost);
        const tPath = (parsedTarget.pathname || "/").replace(/\/+$/, "") || "/";
        const isRoot = tPath === "/" && !parsedTarget.search;
        // Pass 1: exact URL match (ignoring hash).
        for (const t of all) {
          if (!t.id || !isHttpUrl(t.url)) continue;
          try {
            const tu = new URL(t.url);
            const pPath = (tu.pathname || "/").replace(/\/+$/, "") || "/";
            if (normHost(tu.hostname) === tHost && pPath === tPath && tu.search === parsedTarget.search) {
              target = t;
              break;
            }
          } catch {}
        }
        // Pass 2: for root URLs (e.g. open youtube / gmail / bookmyshow), focus any tab on that host/domain.
        if (!target && isRoot) {
          for (const t of all) {
            if (!t.id || !isHttpUrl(t.url)) continue;
            try {
              const tu = new URL(t.url);
              const th = normHost(tu.hostname);
              if (th === tHost || th.endsWith("." + tHost) || (tHost === "google.com" && th === "www.google.com") || (tBase !== "google.com" && baseDomain(th) === tBase && tHost.split(".").length <= 2)) {
                target = t;
                if (t.active) break;
              }
            } catch {}
          }
        }
      }
    }
    if (!target && rawQuery && rawQuery.length >= 3) {
      const escaped = rawQuery.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const wordRe = new RegExp(`\\b${escaped}\\b`, "i");
      for (const t of all) {
        if (!t.id || !isHttpUrl(t.url)) continue;
        const title = String(t.title || "");
        if (isSearchResultsTitle(title) && !rawQuery.includes("search")) continue;
        if (wordRe.test(title)) {
          target = t;
          if (t.active) break;
        }
      }
    }
    if (!target) return { ok: true, focused_existing: false };
    try {
      if (target.windowId != null) {
        await chrome.windows.update(target.windowId, { focused: true });
      }
      await chrome.tabs.update(target.id, { active: true });
    } catch (err) {
      return { ok: false, focused_existing: false, error: String(err?.message || err) };
    }
    return {
      ok: true,
      focused_existing: true,
      switched_to: String(target.title || ""),
      url: String(target.url || ""),
      tab_id: String(target.id),
      window_id: target.windowId != null ? String(target.windowId) : "",
    };
  }

  const isReusableUrl = (u) => {
    const s = String(u || "").trim().toLowerCase();
    return (
      isHttpUrl(s) ||
      !s ||
      s === "about:blank" ||
      s.startsWith("chrome://newtab") ||
      s.startsWith("chrome-search://") ||
      s.startsWith("edge://newtab")
    );
  };
  const sameExactUrl = (a, b) => {
    try {
      const ua = new URL(a);
      const ub = new URL(b);
      const pa = (ua.pathname || "/").replace(/\/+$/, "") || "/";
      const pb = (ub.pathname || "/").replace(/\/+$/, "") || "/";
      return ua.hostname.toLowerCase().replace(/^www\./, "") === ub.hostname.toLowerCase().replace(/^www\./, "")
        && pa === pb && ua.search === ub.search;
    } catch {
      return false;
    }
  };
  const findReusableTab = async () => {
    const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    if (focused?.id && isReusableUrl(focused.url)) return focused;
    const activeHttp = await getActiveHttpTab();
    if (activeHttp?.id) return activeHttp;
    const all = await chrome.tabs.query({});
    return all.find((t) => t.id && isReusableUrl(t.url)) || null;
  };

  if (cmd === "navigate") {
    const url = String(params.url || "").trim();
    if (!isHttpUrl(url)) return { ok: false, error: `Invalid URL: ${url}` };
    const existing = await findReusableTab();
    let tab;
    if (existing?.id) {
      if (existing.windowId != null) {
        try { await chrome.windows.update(existing.windowId, { focused: true }); } catch {}
      }
      tab = await chrome.tabs.update(existing.id, { url, active: true });
    } else {
      tab = await chrome.tabs.create({ url, active: true });
    }
    await waitTabComplete(tab.id, 4500);
    const snap = await execInTab(tab.id, domSnapshot, [60]);
    if (snap && typeof snap === "object") {
      snap.dom_items = (snap.items || []).slice(0, 45);
      return snap;
    }
    return { ok: true, url, title: tab.title || "" };
  }

  if (cmd === "skip_ad") {
    const skipIntros = !!params.skip_intros;
    const all = await chrome.tabs.query({});
    let pendingReal = null;
    for (const tab of all) {
      if (!tab.id || !isHttpUrl(tab.url)) continue;
      try {
        const res = await execInTab(tab.id, domSkipAd, [skipIntros]);
        if (res?.skipped) return res;
        if (res?.needs_real_click && res.x != null && res.y != null) {
          // Extension-native trusted click (works even in background tabs, detaches immediately).
          const dbgOk = await trustedClickInTab(tab.id, Number(res.x), Number(res.y));
          if (dbgOk) {
            await new Promise((r) => setTimeout(r, 240));
            const stillOpen = await execInTab(tab.id, domIsAdSkipStillOpen, []);
            if (!stillOpen) {
              return {
                ok: true,
                skipped: true,
                via: "extension_trusted",
                kind: res.kind || "ad",
                label: res.label || "Skip",
                url: res.url || tab.url || "",
              };
            }
          }
          const cand = { ...res, is_active_tab: !!tab.active, tab_title: tab.title || "" };
          if (tab.active) return cand;
          if (!pendingReal) pendingReal = cand;
        }
      } catch {
        continue;
      }
    }
    return pendingReal || { ok: true, skipped: false };
  }

  const tab = await getActiveHttpTab();
  if (!tab?.id) return { ok: false, error: "No active http(s) Chrome tab found." };

  if (cmd === "snapshot") {
    const snap = await execInTab(tab.id, domSnapshot, [Number(params.max_items || 60)]);
    const all = await chrome.tabs.query({});
    if (snap && typeof snap === "object") {
      snap.tab_count = all.filter((t) => isHttpUrl(t.url)).length;
      snap.tabs = all.filter((t) => isHttpUrl(t.url)).slice(0, 8).map((t) => ({
        id: String(t.id),
        title: (t.title || "").slice(0, 60),
        url: (t.url || "").slice(0, 120),
      }));
    }
    return snap || { ok: false, error: "Snapshot returned empty." };
  }

  if (cmd === "click") {
    const beforeUrl = tab.url || "";
    const beforeTitle = tab.title || "";
    const res = await execInTab(tab.id, domClick, [String(params.target || ""), Number(params.index || 1)]);
    if (res?.ok && res.opens_new_tab && isHttpUrl(res.href)) {
      const all = await chrome.tabs.query({});
      const dup = all.find((t) => t.id && isHttpUrl(t.url) && sameExactUrl(t.url, res.href));
      let targetTab;
      if (dup?.id) {
        if (dup.windowId != null) {
          try { await chrome.windows.update(dup.windowId, { focused: true }); } catch {}
        }
        targetTab = await chrome.tabs.update(dup.id, { active: true });
        res.reused_existing_tab = true;
      } else {
        targetTab = await chrome.tabs.create({ url: res.href, active: true });
        res.switched_to_new_tab = true;
      }
      await waitTabComplete(targetTab.id, 3500);
      res.url = res.href;
      const snap = await waitDomSettled(targetTab.id, "", "", 1200, 60);
      return attachSnapFields(res, snap);
    }
    if (res?.ok) {
      const snap = await waitDomSettled(tab.id, beforeUrl, beforeTitle, 1400, 60);
      return attachSnapFields(res, snap);
    }
    return res || { ok: false, error: "Click failed." };
  }

  if (cmd === "read_page") {
    return (await execInTab(tab.id, domReadPage, [Number(params.max_chars || 8000)]))
      || { ok: false, error: "read_page failed." };
  }

  if (cmd === "fill_form") {
    return (await execInTab(tab.id, domFillForm, [params.profile || {}, !!params.overwrite]))
      || { ok: false, error: "fill_form failed." };
  }

  if (cmd === "click_file_input") {
    const idxArg = (params.index === null || params.index === undefined) ? null : Number(params.index);
    return (await execInTab(tab.id, domClickFileInput, [String(params.target || ""), idxArg, String(params.file_ext || "")]))
      || { ok: false, error: "File input click failed." };
  }

  if (cmd === "type") {
    const beforeUrl = tab.url || "";
    const beforeTitle = tab.title || "";
    const res = await execInTab(tab.id, domType, [String(params.target || ""), String(params.text || ""), !!params.press_enter]);
    if (res?.ok && params.press_enter) {
      const snap = await waitDomSettled(tab.id, beforeUrl, beforeTitle, 1200, 60);
      return attachSnapFields(res, snap);
    }
    return res || { ok: false, error: "Type failed." };
  }

  if (cmd === "select") {
    const beforeUrl = tab.url || "";
    const beforeTitle = tab.title || "";
    const res = await execInTab(tab.id, domSelect, [String(params.target || ""), String(params.option_text || "")]);
    if (res?.ok) {
      const snap = await waitDomSettled(tab.id, beforeUrl, beforeTitle, 900, 60);
      return attachSnapFields(res, snap);
    }
    return res || { ok: false, error: "Select failed." };
  }

  if (cmd === "scroll") {
    const res = await execInTab(tab.id, domScroll, [String(params.direction || "down"), Number(params.amount || 600), String(params.target || "")]);
    if (res?.ok) {
      const snap = await execInTab(tab.id, domSnapshot, [60]);
      return attachSnapFields(res, snap);
    }
    return res || { ok: false, error: "Scroll failed." };
  }

  return { ok: false, error: `Unknown command: ${cmd}` };
}

function domSnapshot(maxItems) {
  const isVis = (e) => {
    if (!e || e.nodeType !== 1) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < 0 || r.right < 0 || r.top > window.innerHeight || r.left > window.innerWidth) return false;
    const st = window.getComputedStyle(e);
    return st.visibility !== "hidden" && st.display !== "none" && parseFloat(st.opacity) >= 0.05;
  };
  const findTopModal = () => {
    const scoreOf = (e) => {
      let z = 0;
      for (let p = e; p && p.nodeType === 1; p = p.parentElement) {
        const st = window.getComputedStyle(p);
        if (st.zIndex !== "auto") {
          const n = parseInt(st.zIndex, 10);
          if (!Number.isNaN(n) && n > z) z = n;
        }
      }
      return z;
    };
    const isModalBox = (e) => {
      if (!isVis(e)) return false;
      const r = e.getBoundingClientRect();
      if (r.width < 180 || r.height < 90) return false;
      if (r.width > window.innerWidth * 0.96 && r.height > window.innerHeight * 0.96) return false;
      return !!e.querySelector('button,a[href],[role="button"],input,select,[role="tab"],[tabindex]');
    };
    const sem = Array.from(document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')).filter(isModalBox);
    if (sem.length) {
      sem.sort((a, b) => scoreOf(b) - scoreOf(a));
      return sem[0];
    }
    // Fallback for custom fixed/portal modals without role="dialog" (e.g. BookMyShow language/format picker).
    const center = document.elementFromPoint(Math.round(window.innerWidth / 2), Math.round(window.innerHeight / 2));
    if (center) {
      const chain = [];
      let fixedOverlay = false;
      for (let p = center; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
        chain.push(p);
        const st = window.getComputedStyle(p);
        if (st.position === "fixed" || st.position === "sticky") {
          const zi = st.zIndex === "auto" ? 0 : (parseInt(st.zIndex, 10) || 0);
          if (zi >= 10 || st.position === "fixed") fixedOverlay = true;
        }
      }
      if (fixedOverlay) {
        for (const p of chain) {
          const r = p.getBoundingClientRect();
          const st = window.getComputedStyle(p);
          const hasSurface = st.backgroundColor && st.backgroundColor !== "rgba(0, 0, 0, 0)" && st.backgroundColor !== "transparent";
          const isDialogSized = r.width >= 180 && r.height >= 90 && (r.width < window.innerWidth * 0.94 || r.height < window.innerHeight * 0.94);
          if (hasSurface && isDialogSized && p.querySelector('button,a[href],[role="button"],input,select,div,span')) {
            const ctrlCount = p.querySelectorAll('button,a[href],[role="button"],input,select,[style*="cursor"]').length;
            const ptrCount = Array.from(p.querySelectorAll("div,span")).slice(0, 60).filter((n) => window.getComputedStyle(n).cursor === "pointer").length;
            if (ctrlCount + ptrCount >= 1) return p;
          }
        }
      }
    }
    return null;
  };
  const isUncovered = (el) => {
    const r = el.getBoundingClientRect();
    const cx = Math.max(0, Math.min(window.innerWidth - 1, Math.round(r.left + r.width / 2)));
    const cy = Math.max(0, Math.min(window.innerHeight - 1, Math.round(r.top + r.height / 2)));
    const topEl = document.elementFromPoint(cx, cy);
    return !topEl || el.contains(topEl) || topEl.contains(el);
  };
  const sectionLabelFor = (el, root) => {
    let cur = el;
    for (let d = 0; d < 4 && cur && cur !== root && cur !== document.body; d++) {
      let prev = cur.previousElementSibling;
      for (let s = 0; s < 2 && prev; s++) {
        const txt = (prev.innerText || "").replace(/\s+/g, " ").trim();
        if (txt && txt.length >= 2 && txt.length <= 36 && !prev.contains(el)) {
          return txt;
        }
        prev = prev.previousElementSibling;
      }
      cur = cur.parentElement;
    }
    return "";
  };
  document.querySelectorAll("[data-jarvis-id]").forEach((n) => n.removeAttribute("data-jarvis-id"));
  const topModal = findTopModal();
  const scopeRoot = topModal || document;
  const baseSel = 'button,input,textarea,select,[role="button"],[role="searchbox"],[role="textbox"],[role="tab"],[contenteditable="true"],a[href],[role="link"]';
  const els = Array.from(scopeRoot.querySelectorAll(baseSel));
  if (topModal) {
    // Also include compact pointer-cursor divs/spans inside modals (e.g. BookMyShow '2D' pills / close icons).
    const seenSet = new Set(els);
    for (const n of topModal.querySelectorAll('div,span,li,label')) {
      if (seenSet.has(n) || n.children.length > 2) continue;
      if (window.getComputedStyle(n).cursor !== "pointer") continue;
      const r = n.getBoundingClientRect();
      if (r.width < 12 || r.height < 12 || r.width > topModal.getBoundingClientRect().width * 0.95 || r.height > 120) continue;
      const txt = (n.innerText || n.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 60) continue;
      if (Array.from(seenSet).some((k) => k.contains(n) || n.contains(k))) continue;
      seenSet.add(n);
      els.push(n);
    }
  }
  const items = [];
  let nid = 1;
  let belowFold = 0;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    if (!topModal && r.top > window.innerHeight) { belowFold++; continue; }
    if (items.length >= maxItems) continue;
    if (r.bottom < 0 || r.right < 0 || r.left > window.innerWidth || r.top > window.innerHeight) continue;
    const st = window.getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none" || parseFloat(st.opacity) < 0.05) continue;
    if (!topModal && !isUncovered(el)) continue;
    const rawLabel = (
      el.getAttribute("aria-label") || el.getAttribute("placeholder") ||
      el.getAttribute("title") || el.innerText || el.value || ""
    ).replace(/\s+/g, " ").trim();
    if (!rawLabel && el.tagName !== "INPUT" && el.tagName !== "TEXTAREA") continue;
    const card = el.closest("[data-component-type],article,li,[role='listitem']");
    const isSponsored = !!(
      /\bsponsored\b|\bpromoted\b/i.test(rawLabel) ||
      (card && (
        card.getAttribute("data-component-type") === "sp-sponsored-result" ||
        /\bsponsored\b|\bpromoted\b/i.test(card.getAttribute("aria-label") || "") ||
        Array.from(card.querySelectorAll("span,a,div")).slice(0, 12).some((n) => /^(sponsored|ad|promoted)$/i.test((n.innerText || "").trim()))
      ))
    );
    const secCtx = (topModal && rawLabel.length <= 24) ? sectionLabelFor(el, topModal) : "";
    const fullLabel = (secCtx && !rawLabel.toLowerCase().includes(secCtx.toLowerCase())) ? `${secCtx} - ${rawLabel}` : rawLabel;
    const entry = {
      id: nid,
      tag: el.tagName.toLowerCase(),
      role: (el.getAttribute("role") || el.type || "").toLowerCase(),
      label: fullLabel.slice(0, 90),
      disabled: !!(el.disabled || el.getAttribute("aria-disabled") === "true"),
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
    };
    if (secCtx) entry.section = secCtx;
    if (topModal) entry.in_modal = true;
    if (isSponsored) entry.sponsored = true;
    if (el.tagName === "SELECT" && el.options) {
      entry.option_count = el.options.length;
      const sel = el.options[el.selectedIndex];
      entry.selected = sel ? (sel.text || "").trim().slice(0, 50) : "";
    }
    el.setAttribute("data-jarvis-id", String(nid));
    items.push(entry);
    nid++;
  }
  const fileInputs = [];
  let fid = 1;
  for (const fi of document.querySelectorAll('input[type="file"]')) {
    if (fileInputs.length >= 12) break;
    const lblByFor = fi.id ? document.querySelector('label[for="' + CSS.escape(fi.id) + '"]') : null;
    const wrapLbl = fi.closest("label");
    const triggerEl = lblByFor || wrapLbl || fi.parentElement;
    const rFi = fi.getBoundingClientRect();
    const rTr = (triggerEl && triggerEl.getBoundingClientRect) ? triggerEl.getBoundingClientRect() : rFi;
    const stFi = window.getComputedStyle(fi);
    const hidden = (rFi.width < 4 || rFi.height < 4 || stFi.visibility === "hidden" || stFi.display === "none" || parseFloat(stFi.opacity) < 0.05);
    const fiLabel = (
      fi.getAttribute("aria-label") ||
      (lblByFor && lblByFor.innerText) ||
      (wrapLbl && wrapLbl.innerText) ||
      fi.getAttribute("title") ||
      fi.getAttribute("name") ||
      fi.id ||
      (triggerEl && triggerEl.innerText) ||
      fi.getAttribute("accept") ||
      "file input"
    ).replace(/\s+/g, " ").trim().slice(0, 90);
    fi.setAttribute("data-jarvis-file-id", String(fid));
    fileInputs.push({
      id: fid,
      tag: "input",
      role: "file",
      label: fiLabel,
      accept: String(fi.getAttribute("accept") || "").slice(0, 60),
      multiple: !!fi.multiple,
      hidden,
      disabled: !!fi.disabled,
      x: Math.round((hidden ? rTr.left + rTr.width / 2 : rFi.left + rFi.width / 2) || 0),
      y: Math.round((hidden ? rTr.top + rTr.height / 2 : rFi.top + rFi.height / 2) || 0),
    });
    fid++;
  }
  const se = document.scrollingElement || document.documentElement || document.body;
  const sy = Math.round(se ? se.scrollTop : (window.scrollY || 0));
  const maxY = Math.max(0, Math.round((se ? se.scrollHeight : 0) - window.innerHeight));
  const excerptSrc = topModal ? (topModal.innerText || "") : (document.body?.innerText || "");
  const excerpt = excerptSrc.replace(/\s+/g, " ").trim().slice(0, 450);
  const hasCanvas = Array.from((topModal || document).querySelectorAll("canvas")).some((c) => {
    const r = c.getBoundingClientRect();
    if (r.width < 150 || r.height < 120) return false;
    const st = window.getComputedStyle(c);
    return st.display !== "none" && st.visibility !== "hidden" && parseFloat(st.opacity) >= 0.05;
  });
  const hasBusy = Array.from((topModal || document).querySelectorAll('[aria-busy="true"],[role="progressbar"]')).some((n) => {
    const r = n.getBoundingClientRect();
    if (r.width < 10 || r.height < 4) return false;
    const st = window.getComputedStyle(n);
    return st.display !== "none" && st.visibility !== "hidden";
  });
  const loadingText = /\b(please wait|loading seats|confirming your seats|fetching|loading\.\.\.)\b/i.test(excerpt);
  const readyState = document.readyState || "complete";
  const isLoading = readyState !== "complete" || hasBusy || (loadingText && items.length < 8);
  const needsVision = hasCanvas || (!topModal && items.length < 3);
  return {
    ok: true,
    title: document.title || "",
    url: location.href || "",
    items,
    file_inputs: fileInputs,
    text_excerpt: excerpt,
    ready_state: readyState,
    has_canvas: hasCanvas,
    is_loading: isLoading,
    needs_vision: needsVision,
    modal_open: !!topModal,
    scroll: { y: sy, max_y: maxY, can_down: sy + 8 < maxY || belowFold > 0, can_up: sy > 8, below_fold: belowFold },
  };
}

function domClick(target, idx) {
  const clean = String(target || "").trim();
  const numMatch = clean.match(/^#?(\d+)$/);
  const isVis = (e) => {
    if (!e || e.nodeType !== 1) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < 0 || r.right < 0 || r.top > window.innerHeight || r.left > window.innerWidth) return false;
    const st = window.getComputedStyle(e);
    return st.visibility !== "hidden" && st.display !== "none" && parseFloat(st.opacity) >= 0.05;
  };
  const isUncovered = (el) => {
    const r = el.getBoundingClientRect();
    const cx = Math.max(0, Math.min(window.innerWidth - 1, Math.round(r.left + r.width / 2)));
    const cy = Math.max(0, Math.min(window.innerHeight - 1, Math.round(r.top + r.height / 2)));
    const topEl = document.elementFromPoint(cx, cy);
    return !topEl || el.contains(topEl) || topEl.contains(el);
  };
  const findTopModal = () => {
    const scoreOf = (e) => {
      let z = 0;
      for (let p = e; p && p.nodeType === 1; p = p.parentElement) {
        const st = window.getComputedStyle(p);
        if (st.zIndex !== "auto") {
          const n = parseInt(st.zIndex, 10);
          if (!Number.isNaN(n) && n > z) z = n;
        }
      }
      return z;
    };
    const sem = Array.from(document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')).filter((e) => {
      if (!isVis(e)) return false;
      const r = e.getBoundingClientRect();
      return r.width >= 180 && r.height >= 90 && !(r.width > window.innerWidth * 0.96 && r.height > window.innerHeight * 0.96);
    });
    if (sem.length) { sem.sort((a, b) => scoreOf(b) - scoreOf(a)); return sem[0]; }
    const center = document.elementFromPoint(Math.round(window.innerWidth / 2), Math.round(window.innerHeight / 2));
    if (center) {
      const chain = [];
      let fixedOverlay = false;
      for (let p = center; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
        chain.push(p);
        const st = window.getComputedStyle(p);
        if (st.position === "fixed" || st.position === "sticky") {
          const zi = st.zIndex === "auto" ? 0 : (parseInt(st.zIndex, 10) || 0);
          if (zi >= 10 || st.position === "fixed") fixedOverlay = true;
        }
      }
      if (fixedOverlay) {
        for (const p of chain) {
          const r = p.getBoundingClientRect();
          const st = window.getComputedStyle(p);
          const hasSurface = st.backgroundColor && st.backgroundColor !== "rgba(0, 0, 0, 0)" && st.backgroundColor !== "transparent";
          const isDialogSized = r.width >= 180 && r.height >= 90 && (r.width < window.innerWidth * 0.94 || r.height < window.innerHeight * 0.94);
          if (hasSurface && isDialogSized) return p;
        }
      }
    }
    return null;
  };
  const sectionLabelFor = (el, root) => {
    let cur = el;
    for (let d = 0; d < 4 && cur && cur !== root && cur !== document.body; d++) {
      let prev = cur.previousElementSibling;
      for (let s = 0; s < 2 && prev; s++) {
        const txt = (prev.innerText || "").replace(/\s+/g, " ").trim();
        if (txt && txt.length >= 2 && txt.length <= 36 && !prev.contains(el)) return txt;
        prev = prev.previousElementSibling;
      }
      cur = cur.parentElement;
    }
    return "";
  };
  const topModal = findTopModal();
  const scopeRoot = topModal || document;
  let el = null;
  if (numMatch) {
    el = scopeRoot.querySelector(`[data-jarvis-id="${numMatch[1]}"]`) || document.querySelector(`[data-jarvis-id="${numMatch[1]}"]`);
    if (el && (!isVis(el) || (topModal && !topModal.contains(el) && !isUncovered(el)))) el = null;
  }
  const norm = (s) => String(s || "").replace(/[₹$€£,.\-_:;!?()[\]{}]+/g, " ").replace(/\s+/g, " ").trim().toLowerCase();
  const getLbl = (e) => (e.getAttribute("aria-label") || e.getAttribute("placeholder") || e.getAttribute("title") || e.innerText || e.value || "").replace(/\s+/g, " ").trim();
  const getSearchLbl = (e) => {
    const base = getLbl(e);
    if (!topModal || base.length > 24) return base;
    const sec = sectionLabelFor(e, topModal);
    return sec ? `${sec} ${base}` : base;
  };
  if (!el) {
    const needle = clean.toLowerCase();
    const normNeedle = norm(clean);
    const tokens = normNeedle.split(" ").filter(Boolean);
    const stPointer = (e) => window.getComputedStyle(e).cursor === "pointer";
    const matchPool = (selectors, requirePointer = false) => {
      const pool = Array.from(scopeRoot.querySelectorAll(selectors));
      const hits = pool.filter((e) => {
        if (!isVis(e)) return false;
        if (!topModal && !isUncovered(e)) return false;
        const r = e.getBoundingClientRect();
        if (requirePointer) {
          if (e.children.length > 3 || r.width > window.innerWidth * 0.85 || r.height > 160) return false;
        }
        const raw = getLbl(e);
        const searchRaw = getSearchLbl(e);
        if (!raw) return false;
        const low = searchRaw.toLowerCase();
        const nl = norm(searchRaw);
        const baseNl = norm(raw);
        if (low.includes(needle) || (normNeedle && (nl.includes(normNeedle) || baseNl.includes(normNeedle)))) return true;
        if (tokens.length >= 2 && tokens.every((t) => nl.includes(t))) return true;
        if (requirePointer && stPointer(e) && (nl === normNeedle || baseNl === normNeedle)) return true;
        return false;
      });
      hits.sort((a, b) => {
        const aUnc = isUncovered(a) ? 0 : 1;
        const bUnc = isUncovered(b) ? 0 : 1;
        if (aUnc !== bUnc) return aUnc - bUnc;
        const al = norm(getLbl(a));
        const bl = norm(getLbl(b));
        const aFull = norm(getSearchLbl(a));
        const bFull = norm(getSearchLbl(b));
        const aExact = (al === normNeedle || aFull === normNeedle) ? 0 : (al.startsWith(normNeedle) ? 1 : 2);
        const bExact = (bl === normNeedle || bFull === normNeedle) ? 0 : (bl.startsWith(normNeedle) ? 1 : 2);
        if (aExact !== bExact) return aExact - bExact;
        return al.length - bl.length;
      });
      return hits;
    };
    let hits = matchPool('button,input,textarea,select,[role="button"],[role="link"],[role="searchbox"],[role="textbox"],[role="tab"],[contenteditable="true"],a[href]');
    if (!hits.length) {
      hits = matchPool('div,span,label,p,li,h3,h4', true).filter((e) => stPointer(e) || norm(getLbl(e)) === normNeedle);
    }
    el = hits[Math.max(0, (idx || 1) - 1)] || null;
  }
  if (!el) return { ok: false, error: `Element not found: ${clean}` };
  el.scrollIntoView({ block: "center", inline: "center" });
  const label = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("title") || el.innerText || el.value || "").replace(/\s+/g, " ").trim().slice(0, 90);
  const isBlank = el.tagName === "A" && el.getAttribute("target") === "_blank" && /^https?:\/\//i.test(el.href || "");
  if (isBlank) {
    return { ok: true, clicked: label, tag: "a", opens_new_tab: true, href: String(el.href), url: location.href, title: document.title };
  }
  el.click();
  return { ok: true, clicked: label, tag: el.tagName.toLowerCase(), opens_new_tab: false, url: location.href, title: document.title };
}

function domReadPage(maxChars) {
  const skip = new Set(["SCRIPT","STYLE","NOSCRIPT","SVG","CANVAS","IFRAME","TEMPLATE","HEAD"]);
  const root = document.querySelector('article,main,[role="main"]') || document.body;
  if (!root) return { ok: false, error: "Empty document body" };
  const lines = [];
  const seen = new Set();
  const norm = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const walk = (el) => {
    if (!el || lines.length >= 260 || el.nodeType !== 1 || skip.has(el.tagName)) return;
    if (el.getAttribute && el.getAttribute("aria-hidden") === "true") return;
    const tag = el.tagName;
    if ((tag === "NAV" || tag === "FOOTER" || tag === "ASIDE") && root === document.body) return;
    const st = window.getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden") return;
    if (/^H[1-6]$/.test(tag)) {
      const t = norm(el.innerText);
      if (t && !seen.has(t)) { seen.add(t); lines.push("#".repeat(Number(tag[1])) + " " + t.slice(0, 180)); }
      return;
    }
    if (tag === "TR") {
      const cells = Array.from(el.querySelectorAll("th,td")).map((c) => norm(c.innerText)).filter(Boolean);
      if (cells.length) {
        const row = cells.join(" | ").slice(0, 240);
        if (!seen.has(row)) { seen.add(row); lines.push(row); }
      }
      return;
    }
    if (tag === "LI") {
      const t = norm(el.innerText);
      if (t && t.length <= 260 && !seen.has(t)) { seen.add(t); lines.push("- " + t); }
      return;
    }
    if (tag === "P" || tag === "PRE" || tag === "BLOCKQUOTE") {
      const t = norm(el.innerText);
      if (t && !seen.has(t)) { seen.add(t); lines.push(t.slice(0, 600)); }
      return;
    }
    if (el.children.length === 0) {
      const t = norm(el.innerText);
      if (t && t.length >= 25 && !seen.has(t)) { seen.add(t); lines.push(t.slice(0, 400)); }
      return;
    }
    for (const ch of el.children) walk(ch);
  };
  walk(root);
  const fullText = lines.join("\n");
  const limit = Math.max(500, Math.min(20000, Number(maxChars || 8000)));
  const headings = Array.from(document.querySelectorAll("h1,h2,h3")).slice(0, 15).map((h) => norm(h.innerText).slice(0, 100)).filter(Boolean);
  return {
    ok: true,
    title: document.title || "",
    url: location.href || "",
    headings,
    content: fullText.slice(0, limit),
    chars_total: fullText.length,
    truncated: fullText.length > limit,
  };
}

function domFillForm(profile, overwrite) {
  const blockedRe = /pass|pwd|otp|pin|cvv|cvc|card|iban|bank|account|routing|ssn|aadhaar|aadhar|pan|captcha|secret|token|one-time-code|cc-/i;
  const aliases = {
    full_name: ["full name", "your name", "applicant name", "candidate name", "name"],
    first_name: ["first name", "given name", "fname"],
    last_name: ["last name", "family name", "surname", "lname"],
    email: ["email", "e-mail", "mail address"],
    phone: ["phone", "mobile", "tel", "telephone", "contact number", "whatsapp"],
    city: ["city", "location", "town"],
    state: ["state", "province", "region"],
    country: ["country", "nation"],
    address: ["street address", "address line", "address"],
    pincode: ["pincode", "pin code", "postal", "zip"],
    college: ["college", "institution", "school"],
    university: ["university", "college", "institution"],
    degree: ["degree", "qualification", "education level"],
    branch: ["branch", "major", "department", "stream", "specialization"],
    graduation_year: ["graduation year", "grad year", "passing year", "year of passing", "class of"],
    cgpa: ["cgpa", "gpa", "percentage", "grade"],
    linkedin: ["linkedin"],
    github: ["github"],
    portfolio: ["portfolio"],
    website: ["website", "personal site", "blog", "url"],
    current_company: ["current company", "company", "employer", "organization"],
    role: ["role", "job title", "position", "designation"],
    experience_years: ["experience", "years of experience", "yoe"],
    skills: ["skills", "tech stack", "technologies"],
    summary: ["summary", "about you", "bio", "cover letter", "introduction"],
  };
  const norm = (s) => String(s || "").replace(/\s+/g, " ").trim().toLowerCase();
  const getLabel = (el) => {
    const parts = [el.getAttribute("aria-label"), el.getAttribute("placeholder"), el.getAttribute("name"), el.id, el.getAttribute("autocomplete")];
    if (el.id) {
      try {
        const lb = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (lb) parts.push(lb.innerText);
      } catch {}
    }
    const wrap = el.closest("label");
    if (wrap) parts.push(wrap.innerText);
    return norm(parts.filter(Boolean).join(" "));
  };
  const filled = [];
  const skipped = [];
  for (const el of document.querySelectorAll("input,textarea,select")) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (["password","hidden","file","submit","button","reset","image","checkbox","radio"].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (r.width < 4 || r.height < 4 || st.display === "none" || st.visibility === "hidden") continue;
    const lbl = getLabel(el);
    if (!lbl || blockedRe.test(lbl) || blockedRe.test(el.getAttribute("autocomplete") || "")) {
      skipped.push({ label: lbl.slice(0, 50), reason: "sensitive_or_unlabeled" });
      continue;
    }
    if (!overwrite && String(el.value || "").trim() !== "") {
      skipped.push({ label: lbl.slice(0, 50), reason: "already_filled" });
      continue;
    }
    let matchedKey = null;
    for (const [k, kws] of Object.entries(aliases)) {
      if (!profile[k]) continue;
      if (kws.some((kw) => lbl.includes(kw))) {
        if (k === "full_name" && (lbl.includes("company") || lbl.includes("file") || lbl.includes("user"))) continue;
        matchedKey = k;
        break;
      }
    }
    if (!matchedKey) continue;
    const val = String(profile[matchedKey]);
    if (tag === "select") {
      const wl = val.toLowerCase();
      const opts = Array.from(el.options || []);
      const hit = opts.find((o) => norm(o.text) === wl || norm(o.value) === wl) || opts.find((o) => norm(o.text).includes(wl));
      if (!hit || hit.disabled) { skipped.push({ label: lbl.slice(0, 50), reason: "select_option_missing" }); continue; }
      el.value = hit.value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      filled.push({ field: matchedKey, label: lbl.slice(0, 50), tag: "select" });
    } else {
      const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      el.focus();
      if (setter) setter.call(el, val);
      else el.value = val;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      filled.push({ field: matchedKey, label: lbl.slice(0, 50), tag });
    }
  }
  return { ok: true, filled, skipped: skipped.slice(0, 20), paused_before_submit: true };
}

function domClickFileInput(target, idx, fileExt) {
  const norm = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const collect = (root, out, depth) => {
    if (!root || depth > 5) return;
    try {
      for (const el of root.querySelectorAll('input[type="file"]')) out.push(el);
    } catch {}
    try {
      for (const host of root.querySelectorAll("*")) {
        if (host.shadowRoot) collect(host.shadowRoot, out, depth + 1);
      }
    } catch {}
  };
  const labelFor = (fi) => {
    const parts = [];
    const add = (v) => { const t = norm(v); if (t && t.length <= 160 && !parts.includes(t)) parts.push(t); };
    add(fi.getAttribute("aria-label"));
    add(fi.getAttribute("title"));
    add(fi.getAttribute("placeholder"));
    const lblByFor = fi.id ? document.querySelector('label[for="' + CSS.escape(fi.id) + '"]') : null;
    if (lblByFor) add(lblByFor.innerText || lblByFor.textContent);
    const wrap = fi.closest("label");
    if (wrap) add(wrap.innerText || wrap.textContent);
    add(fi.getAttribute("name"));
    add(fi.id);
    let p = fi.parentElement;
    for (let k = 0; k < 3 && p; k++) {
      const txt = norm(p.innerText || "");
      if (txt && txt.length <= 100) add(txt);
      const nearBtn = p.querySelector('button,[role="button"]');
      if (nearBtn) add(nearBtn.getAttribute("aria-label") || nearBtn.innerText || "");
      p = p.parentElement;
    }
    const acc = norm(fi.getAttribute("accept"));
    if (acc) add(acc);
    return {
      primary: (parts[0] || "file input").slice(0, 90),
      full: parts.join(" | ").toLowerCase(),
      accept: acc.toLowerCase(),
      lblByFor,
      wrap,
    };
  };
  const acceptMatches = (acceptStr, ext) => {
    if (!acceptStr || !ext) return false;
    const ex = ext.toLowerCase();
    for (const t of acceptStr.split(",").map((x) => x.trim().toLowerCase()).filter(Boolean)) {
      if (t === ex || t === "*/*") return true;
      if (t === "image/*" && [".png",".jpg",".jpeg",".webp",".gif",".bmp",".heic",".svg"].includes(ex)) return true;
      if (t === "video/*" && [".mp4",".mov",".mkv",".avi",".webm",".m4v",".wmv"].includes(ex)) return true;
      if (t === "application/pdf" && ex === ".pdf") return true;
      if (t.includes("wordprocessingml") && ex === ".docx") return true;
    }
    return false;
  };
  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    return r.width >= 4 && r.height >= 4 && st.visibility !== "hidden" && st.display !== "none" && parseFloat(st.opacity) >= 0.05;
  };
  const geom = (el) => {
    const r = el.getBoundingClientRect();
    return {
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
      inner_w: window.innerWidth,
      inner_h: window.innerHeight,
      outer_w: window.outerWidth,
      outer_h: window.outerHeight,
      dpr: window.devicePixelRatio || 1,
    };
  };
  const clickAndReport = (clickEl, label, extra) => {
    clickEl.scrollIntoView({ block: "center", inline: "center" });
    const vis = isVisible(clickEl);
    const g = vis ? geom(clickEl) : { x: 0, y: 0, inner_w: window.innerWidth, inner_h: window.innerHeight, outer_w: window.outerWidth, outer_h: window.outerHeight, dpr: window.devicePixelRatio || 1 };
    try { clickEl.click(); } catch {}
    return Object.assign({
      ok: true,
      clicked: label,
      trigger_tag: clickEl.tagName.toLowerCase(),
      is_visible: vis,
      need_real_click: true,
    }, g, extra || {});
  };

  const inputs = [];
  collect(document, inputs, 0);
  const meta = inputs.map((fi, i) => {
    fi.setAttribute("data-jarvis-file-id", String(i + 1));
    const info = labelFor(fi);
    return { id: i + 1, label: info.primary, accept: info.accept, multiple: !!fi.multiple, disabled: !!fi.disabled, info, fi };
  });
  const pubSummary = meta.map((m) => ({ id: m.id, label: m.label, accept: m.accept, multiple: m.multiple, disabled: m.disabled }));
  const clean = norm(target);

  let chosen = null;
  if (inputs.length > 0) {
    if (clean) {
      const numMatch = clean.match(/^(?:file:|#)?(\d+)$/i);
      if (numMatch) {
        const wantNum = parseInt(numMatch[1], 10);
        const wantId = numMatch[1];
        let direct = (wantNum >= 1 && wantNum <= inputs.length) ? inputs[wantNum - 1] : null;
        if (!direct) direct = document.querySelector(`[data-jarvis-file-id="${wantId}"]`);
        if (!direct) {
          const tagged = document.querySelector(`[data-jarvis-id="${wantId}"]`);
          if (tagged) {
            if (tagged.tagName === "INPUT" && tagged.type === "file") direct = tagged;
            else if (tagged.tagName === "LABEL" && tagged.htmlFor) direct = document.getElementById(tagged.htmlFor);
            if (!direct) direct = tagged.querySelector('input[type="file"]');
            if (!direct && tagged.parentElement) direct = tagged.parentElement.querySelector('input[type="file"]');
          }
        }
        if (direct && direct.tagName === "INPUT" && direct.type === "file") {
          chosen = meta.find((m) => m.fi === direct) || null;
        }
      }
      if (!chosen) {
        const needle = clean.toLowerCase();
        const toks = needle.split(/\s+/).filter((t) => t.length >= 2);
        const scored = meta.map((m) => {
          let sc = 0;
          if (m.label.toLowerCase() === needle) sc = 100;
          else if (m.label.toLowerCase().includes(needle)) sc = 85;
          else if (m.info.full.includes(needle)) sc = 70;
          else if (toks.length && toks.every((t) => m.info.full.includes(t))) sc = 60;
          return { m, sc };
        }).filter((x) => x.sc > 0 && !x.m.disabled).sort((a, b) => b.sc - a.sc);
        if (scored.length === 1 || (scored.length > 1 && scored[1].sc < scored[0].sc - 5)) {
          chosen = scored[0].m;
        } else if (scored.length > 1 && idx !== null && idx >= 1 && idx <= scored.length) {
          chosen = scored[idx - 1].m;
        } else if (scored.length > 1) {
          return { ok: false, ambiguous: true, error: `Multiple file inputs match "${clean}".`, available_file_inputs: pubSummary };
        }
      }
    } else {
      const enabled = meta.filter((m) => !m.disabled);
      if (enabled.length === 1) chosen = enabled[0];
      else if (idx !== null && idx >= 1 && idx <= meta.length && !meta[idx - 1].disabled) chosen = meta[idx - 1];
      else if (fileExt) {
        const extHits = enabled.filter((m) => acceptMatches(m.accept, fileExt));
        if (extHits.length === 1) chosen = extHits[0];
      }
      if (!chosen && enabled.length > 1) {
        return { ok: false, ambiguous: true, error: "Multiple file inputs found; specify target label or index.", available_file_inputs: pubSummary };
      }
    }
  }

  if (chosen) {
    if (chosen.disabled) return { ok: false, error: "Matched file input is disabled.", available_file_inputs: pubSummary };
    const fi = chosen.fi;
    const visTrig = isVisible(fi) ? fi : (isVisible(chosen.info.lblByFor) ? chosen.info.lblByFor : (isVisible(chosen.info.wrap) ? chosen.info.wrap : null));
    if (visTrig) return clickAndReport(visTrig, chosen.label, { matched_file_input: true, input_id: chosen.id });
    const parentBtn = fi.parentElement && fi.parentElement.querySelector('button,[role="button"],label');
    if (isVisible(parentBtn)) return clickAndReport(parentBtn, chosen.label, { matched_file_input: true, input_id: chosen.id });
    return clickAndReport(fi, chosen.label, { matched_file_input: true, input_id: chosen.id, is_hidden_input: true });
  }

  // Fallback: look for visible upload/attach buttons even when the site creates <input type="file"> dynamically on click.
  const uploadRe = /\b(choose files?|upload files?|upload resume|upload|attach files?|attach|add files?|browse|select files?)\b/i;
  const btns = Array.from(document.querySelectorAll('button,[role="button"],label,a[href]')).filter((e) => {
    if (!isVisible(e)) return false;
    const lbl = norm(e.getAttribute("aria-label") || e.innerText || e.getAttribute("title") || "");
    if (!lbl || lbl.length > 80) return false;
    if (clean) return lbl.toLowerCase().includes(clean.toLowerCase());
    return uploadRe.test(lbl);
  });
  if (btns.length === 1 || (btns.length > 1 && idx !== null && idx >= 1 && idx <= btns.length)) {
    const b = btns[btns.length === 1 ? 0 : (idx - 1)];
    return clickAndReport(b, norm(b.getAttribute("aria-label") || b.innerText || "upload").slice(0, 90), { matched_file_input: false });
  }
  if (btns.length > 1) {
    return {
      ok: false,
      ambiguous: true,
      error: "Multiple upload buttons found; specify target label.",
      available_file_inputs: pubSummary,
      candidates: btns.slice(0, 8).map((b) => norm(b.getAttribute("aria-label") || b.innerText || "").slice(0, 60)),
    };
  }
  return { ok: false, error: inputs.length ? `No file input matched "${clean}".` : "No file input or upload button found on this page.", available_file_inputs: pubSummary };
}

function domType(target, value, pressEnter) {
  const clean = String(target || "").trim();
  let el = null;
  if (clean) {
    const numMatch = clean.match(/^#?(\d+)$/);
    if (numMatch) el = document.querySelector(`[data-jarvis-id="${numMatch[1]}"]`);
    if (!el) {
      const needle = clean.toLowerCase();
      const pool = Array.from(document.querySelectorAll('input,textarea,[role="searchbox"],[role="textbox"],[contenteditable="true"]'));
      el = pool.find((e) => {
        const r = e.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) return false;
        const lbl = (e.getAttribute("aria-label") || e.getAttribute("placeholder") || e.getAttribute("name") || e.getAttribute("title") || "").toLowerCase();
        return lbl.includes(needle);
      }) || null;
    }
  } else {
    el = document.activeElement;
  }
  if (!el) return { ok: false, error: "Input element not found" };
  el.focus();
  if (el.isContentEditable) {
    el.textContent = "";
    document.execCommand("insertText", false, value);
  } else {
    const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value);
    else el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (pressEnter) {
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
    if (el.form) {
      if (typeof el.form.requestSubmit === "function") el.form.requestSubmit();
      else el.form.submit();
    }
  }
  return { ok: true, typed: value, pressed_enter: !!pressEnter, tag: el.tagName.toLowerCase() };
}

function domSelect(target, want) {
  const clean = String(target || "").trim();
  const wl = String(want || "").trim().toLowerCase();
  let el = null;
  const numMatch = clean.match(/^#?(\d+)$/);
  if (numMatch) el = document.querySelector(`[data-jarvis-id="${numMatch[1]}"]`);
  if (!el && clean) {
    const needle = clean.toLowerCase();
    el = Array.from(document.querySelectorAll("select")).find((s) =>
      (s.getAttribute("aria-label") || s.getAttribute("name") || s.id || s.getAttribute("title") || "").toLowerCase().includes(needle)
    ) || null;
  }
  if (!el || el.tagName !== "SELECT") {
    const selects = Array.from(document.querySelectorAll("select")).filter((s) => {
      const r = s.getBoundingClientRect();
      return r.width > 4 && r.height > 4;
    });
    el = selects.find((s) => Array.from(s.options).some((o) => (o.text || "").trim().toLowerCase() === wl)) || selects[0] || null;
  }
  if (!el || el.tagName !== "SELECT") return { ok: false, error: "Select dropdown not found" };
  const opts = Array.from(el.options);
  let match = opts.find((o) => (o.text || "").trim().toLowerCase() === wl || (o.value || "").trim().toLowerCase() === wl);
  if (!match) match = opts.find((o) => (o.text || "").trim().toLowerCase().includes(wl));
  if (!match) return { ok: false, error: `Option not found: ${want}`, available: opts.slice(0, 20).map((o) => (o.text || "").trim()) };
  if (match.disabled) return { ok: false, error: `Option disabled: ${match.text}` };
  el.scrollIntoView({ block: "center", inline: "center" });
  el.value = match.value;
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return { ok: true, selected: (match.text || "").trim(), value: match.value };
}

function domScroll(direction, amount, target) {
  const d = String(direction || "down").toLowerCase();
  const px = Math.max(120, Math.min(2000, Math.abs(Number(amount || 600))));
  const dx = d.startsWith("l") ? -px : (d.startsWith("r") ? px : 0);
  const dy = d.startsWith("u") ? -px : ((d.startsWith("l") || d.startsWith("r")) ? 0 : px);
  const isScrollable = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    return (dy !== 0 && el.scrollHeight > el.clientHeight + 8 && /(auto|scroll|overlay)/.test(st.overflowY)) ||
           (dx !== 0 && el.scrollWidth > el.clientWidth + 8 && /(auto|scroll|overlay)/.test(st.overflowX));
  };
  let box = null;
  if (target) {
    const needle = String(target).toLowerCase();
    box = Array.from(document.querySelectorAll("*")).find((e) =>
      isScrollable(e) && (e.getAttribute("aria-label") || e.id || e.className || "").toString().toLowerCase().includes(needle)
    ) || null;
  }
  if (!box) {
    const se = document.scrollingElement || document.documentElement;
    if (se && ((dy !== 0 && se.scrollHeight > window.innerHeight + 8) || (dx !== 0 && se.scrollWidth > window.innerWidth + 8))) {
      box = se;
    } else {
      let bestArea = 0;
      for (const el of document.querySelectorAll('main,section,div,[role="main"],[role="region"]')) {
        if (!isScrollable(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.width * r.height > bestArea) { bestArea = r.width * r.height; box = el; }
      }
    }
  }
  if (!box) return { ok: false, scrolled: false, error: "No scrollable area found" };
  const beforeY = Math.round(box.scrollTop);
  const beforeX = Math.round(box.scrollLeft);
  box.scrollBy({ left: dx, top: dy, behavior: "instant" });
  const afterY = Math.round(box.scrollTop);
  const afterX = Math.round(box.scrollLeft);
  const changed = afterY !== beforeY || afterX !== beforeX;
  return { ok: true, scrolled: changed, screen_changed: changed, before_y: beforeY, after_y: afterY, before_x: beforeX, after_x: afterX };
}

async function domSkipAd(skipIntros) {
  const host = (location.hostname || "").toLowerCase();
  const isYouTube = /(^|\.)youtube\.com$/.test(host);
  const hostOk = /(youtube\.com|primevideo\.com|hotstar\.com|netflix\.com|twitch\.tv|jiocinema\.com|sonyliv\.com)/i.test(host);
  const isVisibleBtn = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (r.width < 12 || r.height < 12 || st.visibility === "hidden" || st.display === "none" || parseFloat(st.opacity) < 0.05) return false;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") return false;
    return true;
  };
  const labelOf = (el) => (el.getAttribute("aria-label") || el.innerText || "").replace(/\s+/g, " ").trim();
  const isCountdown = (low) => /\bskip\s+in\s+\d+/.test(low) || /^\d+\s*$/.test(low);
  const adSelectors = [
    "button.ytp-skip-ad-button",
    "button.ytp-ad-skip-button",
    "button.ytp-ad-skip-button-modern",
    ".ytp-ad-skip-button-slot button",
    '[class*="skip-ad"] button',
    '[class*="skipAd"] button',
    'button[aria-label*="Skip Ad" i]',
    'button[aria-label*="Skip ad" i]',
  ];

  const tryTarget = async (el, kind, lbl) => {
    const r = el.getBoundingClientRect();
    const cx = Math.round(r.left + r.width / 2);
    const cy = Math.round(r.top + r.height / 2);
    // Avoid clicking hidden/covered controls.
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return null;
    const hitTop = document.elementFromPoint(cx, cy);
    if (hitTop && hitTop !== el && !el.contains(hitTop) && !hitTop.contains(el)) return null;
    const player = isYouTube ? el.closest(".html5-video-player") : null;
    if (isYouTube && (!player || !player.classList.contains("ad-showing"))) return null;

    // Try synthetic click first; verify 220ms later that YouTube/site actually dismissed the ad button!
    try { el.click(); } catch {}
    await new Promise((res) => setTimeout(res, 220));
    const stillAd = isYouTube
      ? !!(player && player.classList.contains("ad-showing") && el.isConnected && isVisibleBtn(el))
      : !!(el.isConnected && isVisibleBtn(el));
    if (!stillAd) {
      return { ok: true, skipped: true, via: "extension", kind, label: lbl.slice(0, 40), url: location.href };
    }
    // Site ignored untrusted JS click (e.g. YouTube requires event.isTrusted) — return exact viewport coords for a real click.
    return {
      ok: true,
      skipped: false,
      needs_real_click: true,
      via: "extension",
      kind,
      label: lbl.slice(0, 40),
      x: cx,
      y: cy,
      inner_w: window.innerWidth,
      inner_h: window.innerHeight,
      dpr: window.devicePixelRatio || 1,
      url: location.href,
    };
  };

  if (isYouTube && !document.querySelector(".html5-video-player.ad-showing")) {
    return { ok: true, skipped: false };
  }
  for (const sel of adSelectors) {
    const el = document.querySelector(sel);
    if (!isVisibleBtn(el)) continue;
    const lbl = labelOf(el) || "Skip Ad";
    if (isCountdown(lbl.toLowerCase())) continue;
    const out = await tryTarget(el, "ad", lbl);
    if (out) return out;
  }
  if (!hostOk) return { ok: true, skipped: false };
  for (const el of document.querySelectorAll('button,[role="button"]')) {
    if (!isVisibleBtn(el)) continue;
    const lbl = labelOf(el);
    const low = lbl.toLowerCase();
    if (isCountdown(low)) continue;
    if (low === "skip ad" || low === "skip ads" || low.startsWith("skip ad") || (low === "skip" && (!isYouTube || el.closest(".html5-video-player.ad-showing")))) {
      const out = await tryTarget(el, "ad", lbl);
      if (out) return out;
    }
    if (skipIntros && (low === "skip intro" || low === "skip recap" || low === "skip credits")) {
      const out = await tryTarget(el, "intro", lbl);
      if (out) return out;
    }
  }
  return { ok: true, skipped: false };
}

async function trustedClickInTab(tabId, x, y) {
  if (!chrome.debugger || !tabId) return false;
  const target = { tabId };
  let attached = false;
  try {
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
    return true;
  } catch {
    return false;
  } finally {
    if (attached) {
      try {
        await chrome.debugger.detach(target);
      } catch {}
    }
  }
}

function domIsAdSkipStillOpen() {
  const player = document.querySelector(".html5-video-player.ad-showing");
  if (!player) return false;
  const sels = [
    "button.ytp-skip-ad-button",
    "button.ytp-ad-skip-button",
    "button.ytp-ad-skip-button-modern",
    ".ytp-ad-skip-button-slot button",
  ];
  for (const sel of sels) {
    const el = player.querySelector(sel);
    if (!el) continue;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (r.width >= 12 && r.height >= 12 && st.visibility !== "hidden" && st.display !== "none" && parseFloat(st.opacity) >= 0.05) {
      return true;
    }
  }
  return false;
}
