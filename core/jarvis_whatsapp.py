"""Extracted WhatsApp / chat monitoring, verification, send, file-share, and delete logic from desktop_jarvis.py."""
from __future__ import annotations

def _contains_unknown_placeholder(_dj, text: str) -> bool:
    """Detect template placeholders like @[your_username], <handle>, or example.com before sending."""
    s = str(text or "").strip()
    if not s:
        return False
    return bool(_dj._PLACEHOLDER_REPLY_RE.search(s))


def _get_search_models(_dj) -> list[str]:
    explicit = _dj._parse_model_list(_dj.os.getenv("DESKTOP_SEARCH_MODELS", "gemini-2.5-flash-lite"))
    if len(explicit) == 1 and explicit[0].lower() in ("none", "off", "false", "0"):
        return []
    return explicit or ["gemini-2.5-flash-lite"]


def _safe_saved_user_facts(_dj, limit: int = 12) -> list[str]:
    """Return non-sensitive user memories so watch_chat knows real saved facts instead of guessing."""
    try:
        prefs = list((_dj.state_store.STATE.list_memories() or {}).get("preferences") or [])
    except Exception:
        return []
    out: list[str] = []
    for m in prefs[-limit:]:
        k = str(m.get("key") or "").strip()
        v = str(m.get("value") or "").strip()
        if not v:
            continue
        line = f"{k}: {v}" if k else v
        if _dj._MEM_SECRET_RE.search(line):
            continue
        try:
            line = _dj.file_index.mask_sensitive_text(line)
        except Exception:
            pass
        if "[REDACTED" in line:
            continue
        out.append(line[:120])
    return out


def _search_public_info_for_chat(_dj, query: str) -> str:
    """Run Google Search grounding (gemini-2.5-flash-lite) for public facts only; never send private queries."""
    import urllib.error

    q = " ".join(str(query or "").split())[:220]
    if not q or _dj._PRIVATE_SEARCH_QUERY_RE.search(q):
        return ""
    models = _dj._get_search_models()
    if not models:
        return ""
    keys = _dj.load_gemini_keys()
    raw_order = _dj._planner_ordered_keys(keys, advance=True)
    routes = _dj._planner_route_candidates(raw_order, models)
    body = _dj.json.dumps({
        "systemInstruction": {"parts": [{"text": (
            "Use Google Search to find accurate, current public facts for the query. "
            "Answer concisely in 1-2 plain factual sentences. If not found reliably, reply strictly NOT_FOUND."
        )}]},
        "contents": [{"role": "user", "parts": [{"text": q}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 128},
    }).encode("utf-8")
    bad_keys: set[int] = set()
    for key_idx, api_key, model_name in routes:
        if key_idx in bad_keys or _dj.APP_EXIT.is_set():
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        t0 = _dj.time.perf_counter()
        try:
            data = _dj._post_fast_json_raw(url, body, timeout=6.0)
            cand = (data.get("candidates") or [{}])[0]
            txt = "".join(str(p.get("text") or "") for p in ((cand.get("content") or {}).get("parts") or [])).strip()
            _dj._planner_record_latency(api_key, model_name, _dj.time.perf_counter() - t0)
            if not txt or "NOT_FOUND" in txt.upper() or _dj._contains_unknown_placeholder(txt):
                return ""
            print(f"[WATCH SEARCH] '{q}' -> {model_name} ({int((_dj.time.perf_counter()-t0)*1000)}ms)", flush=True)
            return txt[:400]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                bad_keys.add(key_idx)
                _dj._planner_mark_cooldown(api_key, model_name, 300.0)
            elif e.code in (429, 503):
                _dj._planner_mark_cooldown(api_key, model_name, 60.0)
            continue
        except (TimeoutError, OSError):
            _dj._planner_mark_cooldown(api_key, model_name, 20.0)
            continue
        except Exception:
            continue
    return ""


def _generate_fast_chat_reply(_dj, 
    contact: str,
    goal: str,
    incoming_text: str,
    recent_dialogue: list[str],
    transcript: list[dict],
    *,
    search_context: str = "",
    allow_search: bool = True,
) -> str:
    """Text-only fast reply via flash-lite (uses saved non-secret facts, optional Google Search grounding, never guesses)."""
    import urllib.error

    keys = _dj.load_gemini_keys()
    raw_order = _dj._planner_ordered_keys(keys, advance=True)
    candidates = _dj._get_fast_models()
    routes = _dj._planner_route_candidates(raw_order, candidates)
    ctx_lines = recent_dialogue[-6:] or [f"{'You' if m.get('from')=='me' else contact}: {m.get('text','')}" for m in transcript[-6:]]
    facts = _dj._safe_saved_user_facts()
    facts_block = ("Saved user facts:\n" + "\n".join(facts) + "\n") if facts else ""
    search_block = (f"Verified Google Search info:\n{search_context}\n") if search_context else ""
    prompt = (
        f"Contact: {contact}\n"
        f"Goal/tone: {goal}\n"
        f"{facts_block}"
        f"{search_block}"
        f"Recent messages:\n" + "\n".join(ctx_lines) + "\n"
        f"Latest incoming message from {contact}: {incoming_text}\n"
        "Write ONLY the exact short reply message to send (1 concise natural sentence, no quotes, no prefixes). "
        "Reply WAIT if no reply is needed (e.g. just an emoji ack/system note)."
    )

    def _mk_body(mn: str) -> bytes:
        cfg: dict = {"temperature": 0.35, "maxOutputTokens": 96}
        level = _dj.os.getenv("DESKTOP_PLANNER_THINKING_LEVEL", "minimal").strip().lower()
        if level and level not in ("off", "none", "default") and mn.startswith("gemini-3") and mn not in _dj._NO_THINKING_CONFIG_MODELS:
            cfg["thinkingConfig"] = {"thinkingLevel": level}
        return _dj.json.dumps({
            "systemInstruction": {"parts": [{"text": (
                "You reply concisely and naturally on WhatsApp following the user's exact goal and language/tone. "
                "Never invent private facts, usernames, links, OTPs, or commitments. "
                "NEVER use placeholders like [your_username], <handle>, TBD, or say 'sending it now' unless actually using SEND_FILE:. "
                "If the contact is asking for or selecting a file/document, reply strictly SEND_FILE:<exact filename or topic>. "
                "If answering requires a PUBLIC fact you do not know right now (weather, news, scores, movie timings, store hours, public info/links), "
                "reply strictly SEARCH:<concise public Google search query>. "
                "If answering requires PRIVATE/PERSONAL info NOT listed in Saved user facts or Recent messages (e.g. user's own username, phone, email, address, schedule, OTP, password), "
                "reply strictly UNKNOWN:<short name of missing info>."
            )}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": cfg,
        }).encode("utf-8")

    bad_keys: set[int] = set()
    for key_idx, api_key, model_name in routes:
        if key_idx in bad_keys or _dj.APP_EXIT.is_set():
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        t0 = _dj.time.perf_counter()
        try:
            data = _dj._post_fast_with_thinking_fallback(url, _mk_body, model_name, timeout=3.5)
            txt = "".join(str(p.get("text") or "") for p in (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])).strip()
            txt = txt.strip(" \"'")
            _dj._planner_record_latency(api_key, model_name, _dj.time.perf_counter() - t0)
            if not txt or txt.upper() == "WAIT":
                return ""
            if txt.upper().startswith("SEARCH:"):
                q_pub = txt.split(":", 1)[1].strip()
                if not allow_search:
                    return f"UNKNOWN:{q_pub or 'public info'}"
                found = _dj._search_public_info_for_chat(q_pub)
                if not found:
                    return f"UNKNOWN:{q_pub or 'search result'}"
                return _dj._generate_fast_chat_reply(
                    contact,
                    goal,
                    incoming_text,
                    recent_dialogue,
                    transcript,
                    search_context=found,
                    allow_search=False,
                )
            if txt.upper().startswith("UNKNOWN:"):
                return txt[:160]
            if _dj._contains_unknown_placeholder(txt):
                return "UNKNOWN:missing real value (placeholder blocked)"
            return txt[:240]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                bad_keys.add(key_idx)
                _dj._planner_mark_cooldown(api_key, model_name, 300.0)
            elif e.code in (429, 503):
                _dj._planner_mark_cooldown(api_key, model_name, 60.0)
            continue
        except (TimeoutError, OSError):
            _dj._planner_mark_cooldown(api_key, model_name, 15.0)
            continue
        except Exception:
            continue
    return ""


def _read_whatsapp_structured_state(_dj, scope: str = "active", root_ctrl=None) -> dict:
    """Read live WhatsApp chat bubbles via cached FindAllBuildCache, classifying incoming vs outgoing cleanly."""
    import re as _re_wr

    sw, sh = _dj.pyautogui.size()
    state: dict = {"compose_name": "", "header_contact": "", "messages": [], "pane_x": int(sw * 0.43)}
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            import uiautomation.uiautomation as _u

            root = root_ctrl if root_ctrl is not None else _dj._uia_root(scope)
            if not root or not root.Exists(0, 0):
                return state
            doc = _dj._browser_document_root(root)
            sr = doc if doc is not None else root
            raw_sr = getattr(sr, "Element", None)
            if raw_sr is None:
                return state

            uia = _u._AutomationClient.instance().IUIAutomation
            cond = uia.CreateOrConditionFromArray([
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.DataItemControl),
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.EditControl),
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.ButtonControl),
            ])
            cr = uia.CreateCacheRequest()
            cr.AddProperty(_u.PropertyId.NameProperty)
            cr.AddProperty(_u.PropertyId.ControlTypeProperty)
            cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
            cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
            arr = raw_sr.FindAllBuildCache(4, cond, cr)

            compose_right = compose_top = compose_left = header_left = None
            raw_rows = []
            for i in range(arr.Length if arr else 0):
                try:
                    el = arr.GetElement(i)
                    if el.CachedIsOffscreen:
                        continue
                    rc = el.CachedBoundingRectangle
                    if not rc or (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                        continue
                    ct = el.CachedControlType
                    cn = (el.CachedName or "").strip()
                    low = cn.lower()
                except Exception:
                    continue
                if ct in (_u.ControlType.EditControl, _u.ControlType.DocumentControl) and any(
                    w in low for w in ("type a message", "write a message", "send a message")
                ):
                    state["compose_name"] = cn
                    compose_left, compose_right, compose_top = int(rc.left), int(rc.right), int(rc.top)
                    state["compose_xy"] = (int((rc.left + rc.right) // 2), int((rc.top + rc.bottom) // 2))
                elif ct == _u.ControlType.ButtonControl and low.startswith("contact info "):
                    state["header_contact"] = cn[13:].strip()
                    header_left = int(rc.left)
                elif ct == _u.ControlType.DataItemControl:
                    raw_rows.append((int(rc.left), int(rc.right), int(rc.top), int(rc.bottom), el))

            pane_x = (
                header_left
                if header_left is not None and header_left >= int(sw * 0.28)
                else (max(int(sw * 0.30), compose_left - 170) if compose_left is not None else int(sw * 0.43))
            )
            max_bot = (compose_top - 4) if compose_top is not None else int(sh * 0.92)
            state["pane_x"] = pane_x
            chat_rows = [(t, b, el) for l, r, t, b, el in raw_rows if l >= pane_x - 24 and (r - l) >= 280 and t >= int(sh * 0.12) and b <= max_bot]
            chat_rows.sort(key=lambda x: x[0])
            pane_w = max(200, sw - pane_x)
            _time_re = _re_wr.compile(r"^(?:today|yesterday|\d{1,2}:\d{2}(?:\s*(?:am|pm))?|\d{1,2}/\d{1,2}/\d{2,4})$")
            for top_v, bot_v, row_el in chat_rows[-10:]:
                row_ctrl = _dj.auto.Control.CreateControlFromElement(row_el)
                is_out = saw_you_quote = False
                sender_lbl = ""
                texts: list[str] = []
                min_left = sw
                q = [(row_ctrl, 0)]
                while q:
                    c, d = q.pop(0)
                    try:
                        ct_n = c.ControlTypeName
                        nm = (c.Name or "").strip()
                        low_nm = nm.lower()
                        rc_c = c.BoundingRectangle
                    except Exception:
                        continue
                    if ct_n == "ImageControl" and any(k in low_nm for k in ("read", "dblcheck", "check", "delivered", "sent")):
                        is_out = True
                    elif ct_n == "ButtonControl" and any(k in low_nm for k in (" read", " delivered", " sent", " pending")):
                        is_out = True
                    elif ct_n == "GroupControl":
                        if low_nm == "you:" or low_nm.startswith(("you ", "you\xa0")):
                            is_out = True
                        elif low_nm.endswith(":") and len(low_nm) <= 45:
                            sender_lbl = nm[:-1].strip()
                        elif rc_c and compose_right is not None and rc_c.right >= compose_right - 15 and rc_c.left >= pane_x + int(pane_w * 0.28):
                            is_out = True
                    elif ct_n == "TextControl" and nm:
                        if nm in ("You", "You:"):
                            saw_you_quote = True
                        elif (
                            not _time_re.match(low_nm)
                            and low_nm not in ("read", "delivered", "sent", "pending")
                            and not _re_wr.match(r"^\d+\s+unread\s+messages?$", low_nm)
                        ):
                            texts.append(nm)
                            if rc_c:
                                min_left = min(min_left, int(rc_c.left))
                    if d < 8:
                        try:
                            for ch in c.GetChildren():
                                q.append((ch, d + 1))
                        except Exception:
                            pass
                if not is_out and not sender_lbl and texts and min_left >= pane_x + int(pane_w * 0.28):
                    is_out = True
                if saw_you_quote and not is_out:
                    if len(texts) >= 2:
                        texts = [texts[-1]]
                    else:
                        continue
                joined = " ".join(texts).strip()
                if joined and not _dj._is_wa_call_or_system_text(joined):
                    state["messages"].append({"text": joined, "is_out": is_out, "sender": sender_lbl, "cy": (top_v + bot_v) // 2})
    except Exception:
        pass
    return state


def _fast_plan_watch_reply(_dj, 
    contact: str,
    goal: str,
    stop_condition: str,
    transcript: list[dict],
    last_incoming_norm: str,
    visible_lines: list[str] | None = None,
    pending_file_options: list[str] | None = None,
) -> dict | None:
    """Fast local WhatsApp delta + zero-LLM file-request check + text-only flash-lite reply.
    Returns a watch plan dict when handled cleanly, or None to fall back to vision _plan_chat_reply().
    """
    if stop_condition and any(w in stop_condition.lower() for w in ("image", "photo", "screenshot", "picture", "color", "status")):
        return None
    st = _dj._read_whatsapp_structured_state()
    msgs = st.get("messages") or []
    if not msgs:
        return None
    # Verify structured header matches contact when available.
    hdr_c = str(st.get("header_contact") or "").strip()
    if hdr_c and _dj._semantic_name_score(contact, hdr_c) < 0.65:
        return None
    last_msg = msgs[-1]
    if last_msg.get("is_out"):
        return {"action": "wait"}
    inc_txt = str(last_msg.get("text") or "").strip()
    inc_norm = _dj._norm_msg(inc_txt)
    if not inc_txt or not inc_norm:
        return None
    if inc_norm == last_incoming_norm:
        return {"action": "wait"}
    # 0. Check pending numbered file choices (from our previous 'Multiple files match...' clarification).
    active_opts = list(pending_file_options or [])
    if not active_opts:
        for tm in reversed(transcript[-4:]):
            if tm.get("from") == "me":
                parsed_opts = _dj.downloads_mod.parse_numbered_options_from_message(str(tm.get("text") or ""))
                if parsed_opts:
                    active_opts = parsed_opts
                    break
    if active_opts:
        chosen_fn = _dj.downloads_mod.resolve_numbered_file_choice(inc_txt, active_opts)
        if chosen_fn:
            return {
                "action": "send_file",
                "incoming_message": inc_txt,
                "file_query": chosen_fn,
                "file_types": "",
                "reply_text": "",
            }

    # 1. Fast zero-LLM file-request detector (English / Hindi / Tenglish + bare filenames w/ spaces).
    file_req = _dj.downloads_mod.extract_wa_file_request(inc_txt)
    if file_req is not None:
        return {
            "action": "send_file",
            "incoming_message": inc_txt,
            "file_query": file_req["query"],
            "file_types": file_req.get("file_type") or "",
            "reply_text": "",
        }
    recent_dialogue = [f"{'You' if m['is_out'] else contact}: {m['text']}" for m in msgs[-8:]]
    rep = _dj._generate_fast_chat_reply(contact, goal, inc_txt, recent_dialogue, transcript)
    if not rep:
        return None
    if rep.upper().startswith("UNKNOWN:") or _dj._contains_unknown_placeholder(rep):
        miss = rep.split(":", 1)[1].strip() if rep.upper().startswith("UNKNOWN:") else "unknown placeholder blocked"
        return {
            "action": "needs_user_info",
            "incoming_message": inc_txt,
            "summary": miss or "requested personal info",
        }
    # 2. Never send just a filename as plain text — intercept SEND_FILE:<q> or 'Here is the file: Foo.pdf'!
    intercept_fn = _dj.downloads_mod.extract_filename_from_reply_text(rep)
    if intercept_fn:
        return {
            "action": "send_file",
            "incoming_message": inc_txt,
            "file_query": intercept_fn,
            "file_types": "",
            "reply_text": "",
        }
    out_plan: dict = {"action": "reply", "incoming_message": inc_txt, "reply_text": rep}
    cxy = st.get("compose_xy")
    if isinstance(cxy, tuple) and len(cxy) == 2:
        try:
            sw_c, sh_c = _dj.pyautogui.size()
            if sw_c > 0 and sh_c > 0:
                out_plan["input_x"] = round(float(cxy[0]) * 1000.0 / float(sw_c), 1)
                out_plan["input_y"] = round(float(cxy[1]) * 1000.0 / float(sh_c), 1)
        except Exception:
            pass
    return out_plan


def _plan_chat_reply(_dj, 
    contact: str,
    goal: str,
    stop_condition: str,
    replies_sent: int,
    max_replies: int,
    transcript: list[dict],
    img_b64: str,
    visible_text: list[str],
    active_win: str,
    last_incoming: str,
) -> dict:
    payload = {
        "contact": contact,
        "goal": goal,
        "stop_condition": stop_condition or "(none — keep going until stopped)",
        "replies_sent": f"{replies_sent}/{max_replies}" if max_replies > 0 else f"{replies_sent} (unlimited)",
        "last_replied_incoming": last_incoming,
        "active_window": active_win,
        "transcript": transcript[-20:],
        "visible_text": visible_text[-60:],
    }
    prompt_text = (
        f"CHAT WATCH STATE:\n{_dj.json.dumps(payload, ensure_ascii=False)[:9000]}\n\n"
        "Inspect the screenshot carefully and decide: reply, wait, wrong_chat, done, or failed."
    )
    return _dj._call_planner_json(_dj.CHAT_WATCH_PROMPT, img_b64, prompt_text, temperature=0.25)


def _collect_chat_thread_lines(_dj, sw: int | None = None, sh: int | None = None, target_win=None) -> list[str]:
    """Read visible text strictly inside the right-hand chat pane (works foreground OR on a background window)."""
    if sw is None or sh is None:
        sw, sh = _dj.pyautogui.size()
    bg_hwnd = 0
    if target_win is not None:
        try:
            bg_hwnd = int(getattr(target_win, "_hWnd", 0) or 0)
            if bg_hwnd and _dj.ctypes.windll.user32.IsIconic(bg_hwnd):
                return []
            left = max(0, int(target_win.left))
            top = max(0, int(target_win.top))
            right = min(sw, int(target_win.left + target_win.width))
            bottom = min(sh, int(target_win.top + target_win.height))
            if right - left < 300 or bottom - top < 250:
                left, top, right, bottom = 0, 0, sw, sh
        except Exception:
            left, top, right, bottom = _dj._active_window_box(sw, sh)
    else:
        left, top, right, bottom = _dj._active_window_box(sw, sh)
    ww, wh = right - left, bottom - top
    min_x = left + int(ww * (0.28 if ww >= 900 else 0.04))
    min_y = top + int(wh * 0.14)
    max_y = top + int(wh * 0.89)
    lines: list[str] = []
    seen: set[str] = set()
    check_hwnd = bg_hwnd or _dj._uia_fg_hwnd()
    if not _dj._uia_is_hwnd_slow(check_hwnd):
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root = _dj.auto.ControlFromHandle(bg_hwnd) if bg_hwnd else _dj._uia_root("active")
                if root and root.Exists(0, 0):
                    doc = _dj._browser_document_root(root)
                    start_root = doc if doc is not None else root
                    pool = _dj._uia_find_all_cached(
                        start_root,
                        ("TextControl", "DocumentControl", "HyperlinkControl", "ListItemControl", "DataItemControl"),
                        budget=0.35,
                        max_scan=700,
                    )
                    if pool:
                        for cname, _ctype, cx, cy in pool:
                            if cx < min_x or not (min_y <= cy <= max_y):
                                continue
                            nm = " ".join(str(cname or "").split())
                            if nm and len(nm) <= 240 and nm not in seen:
                                seen.add(nm)
                                lines.append(nm)
        except Exception:
            pass
    if target_win is None and len(lines) < 2:
        try:
            x1 = max(0, min_x)
            y1 = max(0, min_y)
            x2 = min(sw, right - int(ww * 0.02))
            y2 = min(sh, max_y)
            if x2 - x1 > 80 and y2 - y1 > 80:
                crop = _dj.ImageGrab.grab(bbox=(x1, y1, x2, y2))
                for ln in _dj._ocr_extract_lines(img=crop, timeout=1.8):
                    txt = " ".join(str(ln.get("t") or "").split())
                    if txt and len(txt) <= 240 and txt not in seen:
                        seen.add(txt)
                        lines.append(txt)
        except Exception:
            pass
    return lines[-120:]


def _find_chat_composer_cached(_dj, min_x: float, min_y: float) -> tuple[int, int] | None:
    """Fast single-IPC UIA FindAllBuildCache lookup for Edit/Document composer at any tree depth."""
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            import uiautomation.uiautomation as _u

            root = _dj._uia_root("active")
            if not root or not root.Exists(0, 0):
                return None
            doc = _dj._browser_document_root(root)
            sr = doc if doc is not None else root
            raw_sr = getattr(sr, "Element", None)
            if raw_sr is None:
                return None
            uia = _u._AutomationClient.instance().IUIAutomation
            cond = uia.CreateOrConditionFromArray([
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.EditControl),
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.DocumentControl),
            ])
            cr = uia.CreateCacheRequest()
            cr.AddProperty(_u.PropertyId.NameProperty)
            cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
            cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
            arr = raw_sr.FindAllBuildCache(4, cond, cr)
            best: tuple[int, int, int, int] | None = None
            for i in range(arr.Length if arr else 0):
                try:
                    el = arr.GetElement(i)
                    if el.CachedIsOffscreen:
                        continue
                    rc = el.CachedBoundingRectangle
                    if not rc or (rc.right - rc.left) < 40 or (rc.bottom - rc.top) < 14:
                        continue
                    cx = int((rc.left + rc.right) // 2)
                    cy = int((rc.top + rc.bottom) // 2)
                    if cx < min_x or cy < min_y:
                        continue
                    nm_low = (el.CachedName or "").strip().lower()
                    if "search" in nm_low:
                        continue
                    if any(k in nm_low for k in ("type a message", "write a message", "send a message")):
                        score = 0
                    elif any(k in nm_low for k in ("message", "reply")):
                        score = 1
                    else:
                        score = 2
                    # Prefer exact composer labels, then lowest box on screen.
                    cand = (score, -cy, cx, cy)
                    if best is None or cand[:2] < best[:2]:
                        best = (score, -cy, cx, cy)
                except Exception:
                    continue
            if best is not None and best[0] <= 1:
                return (best[2], best[3])
    except Exception:
        pass
    return None


def _focus_chat_input(_dj, fallback_xy: tuple[float, float] | None = None) -> bool:
    sw, sh = _dj.pyautogui.size()
    left, top, right, bottom = _dj._active_window_box(sw, sh)
    ww, wh = right - left, bottom - top
    min_x = left + ww * 0.25
    min_y = top + wh * 0.65

    # 1. Fastest & deepest: cached FindAllBuildCache finds 'Type a message to <Name>' past node #700.
    cached_xy = _dj._find_chat_composer_cached(min_x, min_y)
    if cached_xy is not None:
        _dj.pyautogui.moveTo(cached_xy[0], cached_xy[1], duration=0.02)
        _dj.pyautogui.click(cached_xy[0], cached_xy[1])
        _dj.time.sleep(0.04)
        return True

    # 2. Planner/fast-state exact coordinates when available.
    if fallback_xy is not None:
        rx, ry = fallback_xy
        px, py, _, _ = _dj._resolve_screen_xy(float(rx), float(ry))
        if (left + ww * 0.30) <= px <= (right - ww * 0.03) and (top + wh * 0.76) <= py <= (bottom - 10):
            print(f"[WATCH] Clicking planner composer fallback ({px}, {py})", flush=True)
            _dj.pyautogui.moveTo(px, py, duration=0.02)
            _dj.pyautogui.click(px, py)
            _dj.time.sleep(0.04)
            return True

    for label in ("Type a message", "Write a message", "Send a message", "Message"):
        hits = _dj._find_ui_elements_by_name(label, scope="active", max_depth=30)
        in_composer = [h for h in hits if h["cx"] >= min_x and h["cy"] >= min_y]
        edits = [h for h in in_composer if h["type"] in ("Edit", "ComboBox", "Document")]
        pick = edits[0] if edits else (in_composer[0] if in_composer and label != "Message" else None)
        if pick:
            _dj.pyautogui.moveTo(pick["cx"], pick["cy"], duration=0.02)
            _dj.pyautogui.click(pick["cx"], pick["cy"])
            _dj.time.sleep(0.04)
            return True

    # 3. Direct deep EditControl fallback (WhatsApp Desktop 2026 places 'Type a message to <Name>' past node #700).
    fg_hwnd = _dj._uia_fg_hwnd()
    if not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            for e in _dj._collect_ui_elements("active", max_depth=28, max_items=450):
                nm_low = str(e.get("name") or "").lower()
                if (
                    e.get("type") in ("Edit", "Document")
                    and e["cx"] >= min_x
                    and e["cy"] >= top + wh * 0.80
                    and "search" not in nm_low
                    and any(k in nm_low for k in ("type a message", "write a message", "message", "reply"))
                ):
                    _dj.pyautogui.moveTo(e["cx"], e["cy"], duration=0.02)
                    _dj.pyautogui.click(e["cx"], e["cy"])
                    _dj.time.sleep(0.04)
                    return True
        except Exception:
            pass

    # 4. Verified chat-window bottom-right composer fallback (same coordinates send_chat_message uses).
    win_low = (_dj._active_window_title() or "").lower()
    if any(app_k in win_low for app_k in ("whatsapp", "telegram", "discord", "slack", "teams")):
        fx = int(left + ww * 0.60)
        fy = int(top + wh * 0.91)
        print(f"[WATCH] Clicking chat-window composer fallback ({fx}, {fy})", flush=True)
        _dj.pyautogui.moveTo(fx, fy, duration=0.02)
        _dj.pyautogui.click(fx, fy)
        _dj.time.sleep(0.04)
        return True
    return False


def _send_chat_reply(_dj, 
    text: str,
    contact: str,
    fallback_xy: tuple[float, float] | None = None,
    stop_event: threading.Event | None = None,
    my_gen: int | None = None,
    job_key: str = "",
) -> tuple[bool, str]:
    """Thread-safe, header-verified chat reply (NEVER types or presses Enter into a wrong chat)."""
    clean = str(text or "").strip()
    if not clean:
        return False, "Empty reply"

    def _aborted() -> bool:
        if _dj.APP_EXIT.is_set():
            return True
        if stop_event is not None and stop_event.is_set():
            return True
        if my_gen is not None:
            with _dj._WATCH_LOCK:
                if job_key:
                    j = _dj._WATCH_JOBS.get(job_key)
                    if (j is None) or (j.get("gen") != my_gen):
                        return True
                elif _dj._WATCH_GEN != my_gen:
                    return True
        return False

    with _dj._CHAT_SEND_LOCK:
        if _aborted():
            return False, "Cancelled"
        if not _dj._is_chat_window_active(contact):
            return False, f"Active window is not a chat window for '{contact}'"
        sw, sh = _dj.pyautogui.size()
        hdr_ok, hdr_seen = _dj._verify_chat_header_matches(contact, sw, sh)
        if not hdr_ok:
            print(f"[WATCH BLOCKED] Refused send to wrong header '{hdr_seen}' (expected '{contact}')", flush=True)
            return False, f"wrong_header:{hdr_seen}"
        if not _dj._focus_chat_input(fallback_xy=fallback_xy):
            return False, "Could not locate chat message input box"
        if _aborted():
            return False, "Cancelled"
        # Re-verify header right before typing in case the user switched chats during focus.
        hdr_ok2, hdr_seen2 = _dj._verify_chat_header_matches(contact, sw, sh)
        if not hdr_ok2:
            print(f"[WATCH BLOCKED] Chat switched to '{hdr_seen2}' before typing (expected '{contact}')", flush=True)
            return False, f"wrong_header:{hdr_seen2}"
        _dj._type_unicode_text(clean, interval=min(0.012, 2.5 / max(1, len(clean))))
        if _aborted():
            return False, "Cancelled"
        _dj.pyautogui.press("enter")
        return True, ""


def _find_wa_green_send_button(_dj, sw: int, sh: int) -> tuple[int, int] | None:
    """Locate WhatsApp's bright-green circular Send button in the bottom-right corner of the active window."""
    try:
        left, top, right, bottom = _dj._active_window_box(sw, sh)
        ww, wh = right - left, bottom - top
        if ww < 300 or wh < 250:
            return None
        x1 = left + int(ww * 0.85)
        y1 = top + int(wh * 0.82)
        if right - x1 < 40 or bottom - y1 < 40:
            return None
        crop = _dj.np.asarray(_dj.ImageGrab.grab(bbox=(x1, y1, right, bottom)).convert("RGB"), dtype=_dj.np.int16)
        r, g, b = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]
        mask = (g >= 130) & ((g - r) >= 45) & ((g - b) >= 25)
        ys, xs = _dj.np.where(mask)
        count = int(xs.size)
        win_area = max(1, ww * wh)
        if count < max(80, int(win_area * 0.00025)) or count > int(win_area * 0.02):
            return None
        bw = int(xs.max() - xs.min() + 1)
        bh = int(ys.max() - ys.min() + 1)
        if bw < 16 or bh < 16:
            return None
        aspect = bw / max(1, bh)
        fill = count / max(1, bw * bh)
        if not (0.60 <= aspect <= 1.65) or not (0.45 <= fill <= 0.92):
            return None
        return (x1 + int(xs.mean()), y1 + int(ys.mean()))
    except Exception:
        return None


def _inspect_chat_preview_ui(_dj, sw: int, sh: int) -> tuple[bool, tuple[int, int] | None]:
    """Single-IPC UIA check for an open attachment preview caption box and/or Send button."""
    left, top, right, bottom = _dj._active_window_box(sw, sh)
    ww, wh = right - left, bottom - top
    min_x = left + ww * 0.72
    min_y = top + wh * 0.65
    has_caption = False
    send_cands: list[tuple[int, int, int, int, int]] = []
    fg_hwnd = _dj._uia_fg_hwnd()
    if not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                import uiautomation.uiautomation as _u

                root = _dj._uia_root("active")
                if root and root.Exists(0, 0):
                    doc = _dj._browser_document_root(root)
                    sr = doc if doc is not None else root
                    raw_sr = getattr(sr, "Element", None)
                    if raw_sr is not None:
                        uia = _dj._get_fast_uia() or _u._AutomationClient.instance().IUIAutomation
                        cond = uia.CreateOrConditionFromArray([
                            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.ButtonControl),
                            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.EditControl),
                            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.DocumentControl),
                            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.ImageControl),
                            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.GroupControl),
                        ])
                        cr = uia.CreateCacheRequest()
                        cr.AddProperty(_u.PropertyId.NameProperty)
                        cr.AddProperty(_u.PropertyId.ControlTypeProperty)
                        cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
                        cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
                        arr = raw_sr.FindAllBuildCache(4, cond, cr)
                        for i in range(arr.Length if arr else 0):
                            try:
                                el = arr.GetElement(i)
                                if el.CachedIsOffscreen:
                                    continue
                                nm = (el.CachedName or "").strip()
                                if not nm:
                                    continue
                                rc = el.CachedBoundingRectangle
                                if not rc or (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                                    continue
                                cx = int((rc.left + rc.right) // 2)
                                cy = int((rc.top + rc.bottom) // 2)
                                ctype = _u.ControlTypeNames.get(el.CachedControlType, "")
                                nm_low = nm.lower()
                                if ctype in ("EditControl", "DocumentControl") and "caption" in nm_low and cy >= top + wh * 0.55:
                                    has_caption = True
                                elif (
                                    ctype in ("ButtonControl", "ImageControl", "GroupControl")
                                    and cx >= min_x
                                    and cy >= min_y
                                    and _dj._is_attachment_send_label(nm)
                                ):
                                    exact_rank = 0 if nm_low == "send" else 1
                                    send_cands.append((exact_rank, -cy, -cx, cx, cy))
                            except Exception:
                                continue
        except Exception:
            pass
    if not send_cands:
        try:
            for h in _dj._find_ui_elements_by_name("Send", scope="active", max_depth=30):
                nm = str(h.get("name") or "").strip()
                if (
                    h["cx"] >= min_x
                    and h["cy"] >= min_y
                    and _dj._is_attachment_send_label(nm)
                    and h.get("type") in ("Button", "Image", "Text", "Group")
                ):
                    exact_rank = 0 if nm.lower() == "send" else 1
                    send_cands.append((exact_rank, -int(h["cy"]), -int(h["cx"]), int(h["cx"]), int(h["cy"])))
        except Exception:
            pass
    send_xy = None
    if send_cands:
        send_cands.sort()
        send_xy = (send_cands[0][3], send_cands[0][4])
    return (has_caption or send_xy is not None), send_xy


def _wait_for_chat_attachment_preview(_dj, 
    sw: int,
    sh: int,
    before_paste: np.ndarray | None,
    before_green: tuple[int, int] | None,
    is_video: bool = False,
    aborted_fn=None,
) -> tuple[bool, bool]:
    """Wait for the attachment preview to appear and briefly stabilize (e.g. PDF thumbnail rendering)."""
    preview_wait = 3.5 if is_video else 2.2
    deadline = _dj.time.monotonic() + preview_wait
    appeared = False
    last_t: _dj.np.ndarray | None = None
    while _dj.time.monotonic() < deadline:
        if aborted_fn is not None and aborted_fn():
            return False, True
        _dj.time.sleep(0.08)
        cur_t = _dj._screen_thumb()
        if before_paste is not None and cur_t is not None and _dj._thumb_changed(before_paste, cur_t):
            appeared = True
            last_t = cur_t
            break
        green_now = _dj._find_wa_green_send_button(sw, sh) if before_green is None else None
        if green_now is not None:
            appeared = True
            last_t = cur_t
            break
        ui_open, _ = _dj._inspect_chat_preview_ui(sw, sh)
        if ui_open:
            appeared = True
            last_t = cur_t
            break
    if not appeared:
        return False, False
    settle_deadline = _dj.time.monotonic() + (1.6 if is_video else 1.0)
    while _dj.time.monotonic() < settle_deadline:
        if aborted_fn is not None and aborted_fn():
            return False, True
        _dj.time.sleep(0.12)
        cur_t = _dj._screen_thumb()
        if last_t is not None and cur_t is not None and not _dj._thumb_changed(last_t, cur_t):
            break
        if cur_t is not None:
            last_t = cur_t
    return True, False


def _submit_chat_attachment_preview(_dj, 
    sw: int,
    sh: int,
    before_green: tuple[int, int] | None,
    caption: str = "",
    aborted_fn=None,
) -> tuple[bool, str, np.ndarray | None]:
    """Submit an open WhatsApp/chat attachment preview via Enter, falling back to clicking Send if still open."""
    cap = str(caption or "").strip()
    if cap:
        _dj._type_unicode_text(cap, interval=min(0.012, 2.0 / max(1, len(cap))))
        _dj.time.sleep(0.05)
    if aborted_fn is not None and aborted_fn():
        return False, "cancelled", None

    saw_preview_signal = False

    def _preview_state() -> tuple[bool, tuple[int, int] | None]:
        """Return (is_open, send_xy) and remember if a WhatsApp/caption preview indicator was seen."""
        nonlocal saw_preview_signal
        ui_open, ui_send_xy = _dj._inspect_chat_preview_ui(sw, sh)
        green_xy = _dj._find_wa_green_send_button(sw, sh)
        green_is_new = green_xy is not None and before_green is None
        send_xy = ui_send_xy or (green_xy if (green_is_new or ui_open) else None)
        is_open = bool(ui_open or green_is_new)
        if is_open:
            saw_preview_signal = True
        return is_open, send_xy

    def _wait_closed(before_t: np.ndarray | None, timeout_s: float) -> tuple[bool, bool, tuple[int, int] | None, np.ndarray | None]:
        deadline = _dj.time.monotonic() + timeout_s
        last_xy: tuple[int, int] | None = None
        after_t: _dj.np.ndarray | None = None
        while True:
            if aborted_fn is not None and aborted_fn():
                return False, True, None, after_t
            after_t = _dj._screen_thumb()
            last_open, last_xy = _preview_state()
            changed = (before_t is not None and after_t is not None and _dj._thumb_changed(before_t, after_t))
            if not last_open and (changed or (saw_preview_signal and before_t is not None and after_t is not None)):
                return True, False, last_xy, after_t
            if _dj.time.monotonic() >= deadline:
                break
            _dj.time.sleep(0.12)
        return False, False, last_xy, after_t

    before_send_t = _dj._screen_thumb()
    _preview_state()
    _dj.pyautogui.press("enter")
    closed, aborted, send_xy, _after_enter_t = _wait_closed(before_send_t, 0.70)
    if aborted:
        return False, "cancelled", before_send_t
    if closed:
        return True, "enter", before_send_t

    # Preview stayed open (or Enter showed no visible change) — click the Send button directly.
    clicked_send = False
    for attempt in range(2):
        if aborted_fn is not None and aborted_fn():
            return False, "cancelled", before_send_t
        if send_xy is None:
            _, send_xy = _preview_state()
        if send_xy is not None:
            attempt_before = _dj._screen_thumb()
            _dj.pyautogui.moveTo(send_xy[0], send_xy[1], duration=0.03)
            _dj.pyautogui.click(send_xy[0], send_xy[1])
            clicked_send = True
            closed, aborted, send_xy, _ = _wait_closed(attempt_before, 0.85)
            if aborted:
                return False, "cancelled", before_send_t
            if closed:
                return True, "send_button", before_send_t
        elif attempt == 0:
            _dj.time.sleep(0.15)
            continue
        # If button click still left the modal open (e.g. just finished rendering/focusing), press Enter once more.
        if attempt == 0:
            _dj.time.sleep(0.15)
            attempt_before = _dj._screen_thumb()
            _dj.pyautogui.press("enter")
            closed, aborted, send_xy, _ = _wait_closed(attempt_before, 0.65)
            if aborted:
                return False, "cancelled", before_send_t
            if closed:
                return True, "enter_retry", before_send_t

    still_open, _ = _preview_state()
    if still_open:
        return False, "preview_still_open", before_send_t
    if clicked_send:
        return True, "send_button_unverified", before_send_t
    return True, "enter_unverified", before_send_t


def _send_chat_file_reply(_dj, 
    file_query: str,
    contact: str,
    file_types: str = "",
    caption: str = "",
    stop_event: threading.Event | None = None,
    my_gen: int | None = None,
    job_key: str = "",
) -> tuple[bool, str]:
    """Find a single unambiguous allowed document and paste/send it to a header-verified chat."""
    q = str(file_query or "").strip()
    if not q:
        return False, "file_query_empty"

    def _aborted() -> bool:
        if _dj.APP_EXIT.is_set():
            return True
        if stop_event is not None and stop_event.is_set():
            return True
        if my_gen is not None:
            with _dj._WATCH_LOCK:
                if job_key:
                    j = _dj._WATCH_JOBS.get(job_key)
                    if (j is None) or (j.get("gen") != my_gen):
                        return True
                elif _dj._WATCH_GEN != my_gen:
                    return True
        return False

    if not _dj.file_index.INDEX.is_enabled():
        return False, "file_index_disabled"
    res = _dj.file_index.INDEX.search(query=q, file_types=file_types or None, limit=5)
    matches = list(res.get("matches") or [])
    if not matches:
        return False, f"file_not_found:{q}"
    chosen_match = matches[0]
    if res.get("ambiguous"):
        ql = q.lower()
        exact_hits = [m for m in matches if str(m.get("name") or "").lower() == ql]
        if len(exact_hits) == 1:
            chosen_match = exact_hits[0]
        else:
            stem_hits = [m for m in matches if _dj.os.path.splitext(str(m.get("name") or ""))[0].lower() == _dj.os.path.splitext(ql)[0]]
            if len(stem_hits) == 1:
                chosen_match = stem_hits[0]
            else:
                opts = ", ".join(str(m.get("name") or "") for m in matches[:3] if m.get("name"))
                return False, f"file_ambiguous:{opts}"
    p, err = _dj.file_index.INDEX.validate_path(str(chosen_match.get("path") or ""))
    if p is None:
        return False, f"file_blocked:{err}"

    with _dj._CHAT_SEND_LOCK:
        if _aborted():
            return False, "Cancelled"
        if not _dj._is_chat_window_active(contact):
            return False, f"Active window is not a chat window for '{contact}'"
        sw, sh = _dj.pyautogui.size()
        hdr_ok, hdr_seen = _dj._verify_chat_header_matches(contact, sw, sh)
        if not hdr_ok:
            print(f"[WATCH BLOCKED] Refused file send to wrong header '{hdr_seen}' (expected '{contact}')", flush=True)
            return False, f"wrong_header:{hdr_seen}"
        try:
            _dj._focus_chat_input()
            _dj.time.sleep(0.06)
        except Exception:
            pass
        before_paste = _dj._screen_thumb()
        before_green = _dj._find_wa_green_send_button(sw, sh)
        paste_res = _dj.file_dlg.run_clipboard_action(action="paste", file_query=str(p))
        if not paste_res.get("ok"):
            return False, f"paste_failed:{paste_res.get('error') or 'clipboard error'}"
        preview_ready, aborted = _dj._wait_for_chat_attachment_preview(
            sw,
            sh,
            before_paste=before_paste,
            before_green=before_green,
            is_video=p.suffix.lower() in _dj.file_index.VIDEO_EXTS,
            aborted_fn=_aborted,
        )
        if aborted:
            return False, "Cancelled"
        if not preview_ready:
            return False, f"preview_not_ready:{p.name}"
        if _aborted():
            return False, "Cancelled"
        hdr_ok2, hdr_seen2 = _dj._verify_chat_header_matches(contact, sw, sh)
        if not hdr_ok2:
            print(f"[WATCH BLOCKED] Chat switched to '{hdr_seen2}' before sending file (expected '{contact}')", flush=True)
            return False, f"wrong_header:{hdr_seen2}"
        sent_ok, send_mode, _ = _dj._submit_chat_attachment_preview(
            sw,
            sh,
            before_green=before_green,
            caption=caption,
            aborted_fn=_aborted,
        )
        if not sent_ok:
            if send_mode == "cancelled":
                return False, "Cancelled"
            return False, f"send_button_unconfirmed:{p.name}"
        return True, p.name


def _watch_chat_worker(_dj, 
    contact: str,
    goal: str,
    stop_condition: str = "",
    opening_message: str = "",
    max_replies: int = 0,
    max_minutes: float = 15.0,
    poll_seconds: float = 1.0,
    stop_event: threading.Event | None = None,
    my_gen: int = 0,
    tone: str = "",
    quiet_hours: str = "",
    job_key: str = "",
):
    pass
    if stop_event is None:
        stop_event = _dj.threading.Event()
    if tone:
        goal = f"{goal} (Tone: {tone})"

    def _is_dead() -> bool:
        if _dj.APP_EXIT.is_set() or stop_event.is_set():
            return True
        with _dj._WATCH_LOCK:
            if job_key:
                j = _dj._WATCH_JOBS.get(job_key)
                return (j is None) or (j.get("gen") != my_gen)
            return _dj._WATCH_GEN != my_gen

    def _sleep(secs: float) -> bool:
        return _dj._sleep_cancelable(secs, stop_event=stop_event, my_gen=my_gen, job_key=job_key)

    deadline = _dj.time.monotonic() + max(1.0, min(60.0, float(max_minutes))) * 60.0
    max_replies = max(0, int(max_replies or 0))
    _rep_label = lambda n: f"{n}/{max_replies}" if max_replies > 0 else str(n)
    poll_seconds = max(0.6, min(5.0, float(poll_seconds)))
    mem_key = _dj._compact_name(contact) or contact.strip().lower()
    with _dj._WATCH_LOCK:
        prev_mem = dict(_dj._WATCH_MEMORY.get(mem_key) or {})
        if not job_key or len(_dj._WATCH_JOBS) <= 1:
            _dj._WATCH_GOAL = goal
    if prev_mem and (_dj.time.time() - float(prev_mem.get("updated_ts") or 0.0)) < 1800.0:
        transcript: list[dict] = list(prev_mem.get("transcript") or [])[-16:]
        last_incoming_norm = str(prev_mem.get("last_incoming_norm") or "")
        prev_opening_sent = str(prev_mem.get("opening_sent_text") or "")
        prev_opening_ts = float(prev_mem.get("opening_sent_ts") or 0.0)
    else:
        transcript = []
        last_incoming_norm = ""
        prev_opening_sent = ""
        prev_opening_ts = 0.0
    replies_sent = 0
    last_sent_reply_ts = 0.0
    tried_open_chat = False
    paused_notice_sent = False
    did_initial_check = False
    bg_notice_sent = False
    was_in_background = False
    bg_last_switch_ts = 0.0
    pending_bg_trigger = ""
    pending_bg_ts = 0.0
    deferred_notice_logged = False
    pending_file_options: list[str] = []
    pending_file_ts = 0.0
    consecutive_429 = 0
    recheck_on_fg = False
    baseline_bg_sig: tuple[str, ...] = ()
    baseline_row_text: str | None = None
    try:
        seen_notif_ids: set[str] = {
            str(e["id"]) for e in _dj._collect_notification_events() if e.get("id")
        }
    except Exception:
        seen_notif_ids = set()

    def _save_mem(opening_sent: str = ""):
        if _is_dead():
            return
        with _dj._WATCH_LOCK:
            rec = dict(_dj._WATCH_MEMORY.get(mem_key) or {})
            rec["transcript"] = list(transcript[-16:])
            rec["last_incoming_norm"] = last_incoming_norm
            rec["updated_ts"] = _dj.time.time()
            if opening_sent:
                rec["opening_sent_text"] = opening_sent
                rec["opening_sent_ts"] = _dj.time.time()
            _dj._WATCH_MEMORY[mem_key] = rec
            snap = dict(_dj._WATCH_MEMORY)
        if _dj.state_store.STATE.is_enabled():
            _dj.state_store.STATE.set_watch_memory(snap)

    _dj._emit_watch_notice(f"Watching {contact}'s chat...")
    try:
        if _is_dead():
            return
        if (
            getattr(_dj, "get_operating_mode", lambda: "drive")() == "background"
            and bool(getattr(_dj, "EXT_BRIDGE", None) and _dj.EXT_BRIDGE.is_connected())
        ):
            _dj._emit_watch_notice(f"Watching {contact} silently on WhatsApp Web (background tab).")
            bg_init = _dj.EXT_BRIDGE.read_whatsapp_web(contact, max_messages=10, open_if_missing=True)
            if bg_init.get("needs_foreground"):
                _dj._emit_watch_notice(str(bg_init.get("error") or "WhatsApp Web needs sign-in."))
                return
            if not bg_init.get("ok"):
                _dj._emit_watch_notice(str(bg_init.get("error") or f"Could not watch {contact} on WhatsApp Web."))
                return
            if bg_init.get("tab_id") and hasattr(_dj, "modes_mod"):
                _dj.modes_mod.set_bg_tab(bg_init["tab_id"], "https://web.whatsapp.com")
            last_seen_id = str(bg_init.get("last_incoming_id") or "")
            last_seen_text = _dj._norm_msg(str(bg_init.get("last_incoming") or ""))
            if opening_message.strip():
                op_norm = _dj._norm_msg(opening_message)
                recent_op = (op_norm == _dj._norm_msg(prev_opening_sent)) and ((_dj.time.time() - prev_opening_ts) < 600.0)
                if not recent_op and not _is_dead():
                    s_op = _dj.EXT_BRIDGE.send_whatsapp_web(contact, opening_message, send=True)
                    if s_op.get("ok") and s_op.get("sent"):
                        transcript.append({"role": "me", "text": opening_message})
                        _save_mem(opening_sent=opening_message)
                        _dj._emit_watch_notice(f"[WATCH-BG] Sent opening message to {contact}.")
            bg_prompt = (
                "You are Jarvis monitoring a WhatsApp Web chat silently in the background. "
                "Reply naturally, briefly, and contextually according to GOAL. "
                "NEVER fabricate unknown facts, passwords, OTPs, bank details, or unapproved promises. "
                "If the incoming message asks for personal/unknown info you do not know, return action='wait' and explain in summary. "
                "Return STRICT JSON: {\"action\": \"reply|wait|done\", \"reply_text\": \"...\", \"summary\": \"...\"}"
            )
            while not _is_dead() and _dj.time.monotonic() < deadline:
                if _sleep(max(1.2, poll_seconds)):
                    return
                if quiet_hours and _dj._in_quiet_hours(quiet_hours):
                    continue
                if getattr(_dj, "EXT_BRIDGE", None) is None or not _dj.EXT_BRIDGE.is_connected():
                    continue
                snap = _dj.EXT_BRIDGE.read_whatsapp_web(contact, max_messages=10, open_if_missing=False)
                if snap.get("needs_foreground"):
                    _dj._emit_watch_notice(str(snap.get("error") or "WhatsApp Web needs foreground login."))
                    return
                if not snap.get("ok"):
                    continue
                cur_id = str(snap.get("last_incoming_id") or "")
                cur_raw = str(snap.get("last_incoming") or "").strip()
                cur_norm = _dj._norm_msg(cur_raw)
                if not cur_raw or not cur_norm:
                    continue
                is_new = (cur_id and cur_id != last_seen_id) or (not cur_id and cur_norm != last_seen_text)
                if not is_new:
                    continue
                last_seen_id = cur_id
                last_seen_text = cur_norm
                last_incoming_norm = cur_norm
                transcript.append({"role": contact, "text": cur_raw})
                _save_mem()
                if _is_dead():
                    return
                payload = _dj.json.dumps({
                    "contact": contact,
                    "goal": goal,
                    "stop_condition": stop_condition,
                    "new_incoming_message": cur_raw,
                    "recent_messages": list(snap.get("messages") or [])[-8:],
                    "transcript": transcript[-8:],
                }, ensure_ascii=False)
                try:
                    plan_bg = _dj._call_planner_json(bg_prompt, None, payload, temperature=0.3)
                except Exception as exc:
                    _dj._emit_watch_notice(f"[WATCH-BG] Reply planner error: {exc}")
                    continue
                if _is_dead():
                    return
                b_act = str((plan_bg or {}).get("action") or "wait").strip().lower()
                b_reply = str((plan_bg or {}).get("reply_text") or "").strip()
                b_sum = str((plan_bg or {}).get("summary") or "").strip()
                if b_act == "done":
                    if b_reply:
                        sr = _dj.EXT_BRIDGE.send_whatsapp_web(contact, b_reply, send=True)
                        if sr.get("ok") and sr.get("sent"):
                            replies_sent += 1
                            transcript.append({"role": "me", "text": b_reply})
                            _save_mem()
                            _dj._emit_watch_notice(f"[WATCH-BG] Replied to {contact} ({_rep_label(replies_sent)}): {b_reply}")
                    _dj._emit_watch_notice(b_sum or f"Done watching {contact}.")
                    return
                if b_act == "reply" and b_reply:
                    sr = _dj.EXT_BRIDGE.send_whatsapp_web(contact, b_reply, send=True)
                    if sr.get("ok") and sr.get("sent"):
                        replies_sent += 1
                        transcript.append({"role": "me", "text": b_reply})
                        _save_mem()
                        _dj._emit_watch_notice(f"[WATCH-BG] Replied to {contact} ({_rep_label(replies_sent)}): {b_reply}")
                        if max_replies > 0 and replies_sent >= max_replies:
                            _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent}/{max_replies} replies).")
                            return
                elif b_sum:
                    _dj._emit_watch_notice(f"[WATCH-BG] {contact}: {b_sum}")
            return
        restore_after_opening = 0
        restore_pos_after_opening = None
        if not _dj._is_chat_window_active(contact):
            bg_init_win = _dj._find_chat_app_window(contact)
            if bg_init_win is None:
                _dj.run_tool("open_app", {"name": "whatsapp"})
                wait_end = _dj.time.monotonic() + 3.0
                while _dj.time.monotonic() < wait_end and not _dj._is_chat_window_active(contact):
                    if _sleep(0.25):
                        return
            elif opening_message.strip():
                # Briefly bring WhatsApp up to send the requested opening message, then restore previous window.
                prev_hwnd = _dj._uia_fg_hwnd()
                prev_pos = _dj.pyautogui.position()
                try:
                    _dj._activate_window(bg_init_win)
                    _sleep(0.35)
                    # Record restore target to return after startup block below.
                    restore_after_opening = prev_hwnd
                    restore_pos_after_opening = prev_pos
                except Exception:
                    restore_after_opening = 0
                    restore_pos_after_opening = None

        def _parse_input_xy(plan_obj: dict) -> tuple[float, float] | None:
            ix, iy = plan_obj.get("input_x"), plan_obj.get("input_y")
            if ix is None or iy is None:
                return None
            try:
                return float(ix), float(iy)
            except Exception:
                return None

        # Ensure the intended contact's chat header is actually open in Python BEFORE planning or replying.
        def _header_matches() -> tuple[bool, str]:
            sw, sh = _dj.pyautogui.size()
            return _dj._verify_chat_header_matches(contact, sw, sh)

        def _try_open_target_chat() -> bool:
            nonlocal tried_open_chat
            if tried_open_chat or _is_dead():
                return False
            tried_open_chat = True
            sw, sh = _dj.pyautogui.size()
            # 1. Screen-first: if the target chat is ALREADY visible in the sidebar, click it directly (NO search bar!).
            try:
                vis_row, _ = _dj._pick_unique_chat_candidate(contact, sw, sh)
                if vis_row is not None and not _is_dead():
                    _dj.pyautogui.click(vis_row["cx"], vis_row["cy"])
                    if _sleep(0.45):
                        return False
                    ok_h, _ = _header_matches()
                    if ok_h:
                        return True
            except Exception:
                pass
            # 2. Only if not visible on screen, use search bar (ctrl+f) cleanly.
            try:
                _dj.pyautogui.hotkey("ctrl", "f")
                if _sleep(0.20):
                    return False
                _dj.pyautogui.hotkey("ctrl", "a")
                _dj.pyautogui.press("backspace")
                _dj._type_unicode_text(contact, interval=0.010)
                if _sleep(0.55):
                    return False
                row, _ = _dj._pick_unique_chat_candidate(contact, sw, sh)
                if row is not None and not _is_dead():
                    _dj.pyautogui.click(row["cx"], row["cy"])
                    if _sleep(0.45):
                        return False
                    ok_h, _ = _header_matches()
                    if ok_h:
                        return True
            except Exception:
                pass
            if _is_dead():
                return False
            _dj.execute_goal_loop(f"Open the chat with '{contact}' (do NOT send any message yet).", max_steps=6)
            if _is_dead():
                return False
            ok_h, _ = _header_matches()
            return ok_h

        def _execute_watch_action(plan_obj: dict, is_bg: bool = False) -> tuple[bool, bool]:
            """Handle reply / send_file / done / failed consistently in startup, foreground, and background."""
            nonlocal last_sent_reply_ts, last_incoming_norm, replies_sent, paused_notice_sent
            nonlocal pending_bg_trigger, pending_bg_ts, recheck_on_fg, pending_file_options, pending_file_ts
            act = str(plan_obj.get("action") or "").strip().lower()
            inc = str(plan_obj.get("incoming_message") or "").strip()
            rep = str(plan_obj.get("reply_text") or "").strip()
            fq = str(plan_obj.get("file_query") or "").strip()
            ft = str(plan_obj.get("file_types") or "").strip()
            summ = str(plan_obj.get("summary") or "").strip()
            if act == "done":
                _dj._emit_watch_notice(summ or f"Done watching {contact}.")
                return False, True
            if act == "failed":
                _dj._emit_watch_notice(summ or f"Watch skipped a turn for {contact} — continuing to monitor.")
                return False, False
            if act == "wrong_chat":
                paused_notice_sent = True
                return False, False
            norm_in = _dj._norm_msg(inc)
            if act == "send_file" and fq:
                if (norm_in and norm_in == last_incoming_norm) or (_dj.time.monotonic() - last_sent_reply_ts) < 3.0:
                    return False, False
                ok_f, info_f = _dj._send_chat_file_reply(
                    file_query=fq,
                    contact=contact,
                    file_types=ft,
                    caption=rep,
                    stop_event=stop_event,
                    my_gen=my_gen,
                    job_key=job_key,
                )
                if ok_f:
                    last_sent_reply_ts = _dj.time.monotonic()
                    if inc:
                        transcript.append({"from": "them", "text": inc})
                        last_incoming_norm = norm_in
                    transcript.append({"from": "me", "text": f"[Sent file: {info_f}] {rep}".strip()})
                    _save_mem()
                    pending_file_options = []
                    pending_file_ts = 0.0
                    replies_sent += 1
                    _dj._emit_watch_notice(f"Sent file '{info_f}' to {contact} ({_rep_label(replies_sent)}).")
                    return True, False
                if info_f.startswith("wrong_header:"):
                    paused_notice_sent = True
                    return False, False
                if info_f == "Cancelled":
                    return False, True
                print(f"[WATCH] send_file skipped for {contact}: {info_f}", flush=True)
                _dj._emit_watch_notice(f"Could not send file '{fq}' to {contact}: {info_f}")
                clarify_msg = ""
                if info_f.startswith("file_ambiguous:"):
                    opts = [x.strip() for x in info_f.split(":", 1)[1].split(",") if x.strip()]
                    if opts:
                        numbered = ", ".join(f"{i + 1}) {nm}" for i, nm in enumerate(opts[:3]))
                        clarify_msg = f"Multiple files match '{fq}' — which one do you need? {numbered}"
                elif info_f.startswith("file_not_found:"):
                    clarify_msg = f"Sorry, I couldn't find '{fq}' right now."
                if clarify_msg:
                    ok_c, err_c = _dj._send_chat_reply(
                        clarify_msg,
                        contact=contact,
                        fallback_xy=_parse_input_xy(plan_obj),
                        stop_event=stop_event,
                        my_gen=my_gen,
                        job_key=job_key,
                    )
                    if ok_c:
                        last_sent_reply_ts = _dj.time.monotonic()
                        if inc:
                            transcript.append({"from": "them", "text": inc})
                            last_incoming_norm = norm_in
                        transcript.append({"from": "me", "text": clarify_msg})
                        _save_mem()
                        if info_f.startswith("file_ambiguous:"):
                            pending_file_options = [x.strip() for x in info_f.split(":", 1)[1].split(",") if x.strip()][:3]
                            pending_file_ts = _dj.time.monotonic()
                        replies_sent += 1
                        _dj._emit_watch_notice(f"Asked {contact} which file ({_rep_label(replies_sent)}): {clarify_msg}")
                        return True, False
                    if err_c.startswith("wrong_header:"):
                        paused_notice_sent = True
                    elif err_c == "Cancelled":
                        return False, True
                return False, False
            if act == "needs_user_info":
                if norm_in and norm_in == last_incoming_norm:
                    return False, False
                if inc:
                    last_incoming_norm = norm_in
                miss_msg = summ or rep or "requested info"
                print(f"[WATCH] Skipped reply to {contact} — missing real info ({miss_msg}).", flush=True)
                _dj._emit_watch_notice(f"Didn't reply to {contact} — I don't know: {miss_msg}. Please tell me or reply manually.")
                return False, False
            if act == "reply" and rep:
                if _dj._contains_unknown_placeholder(rep):
                    if inc:
                        last_incoming_norm = norm_in
                    print(f"[WATCH] Blocked placeholder reply to {contact}: {rep}", flush=True)
                    _dj._emit_watch_notice(f"Blocked sending unknown/placeholder reply to {contact}. Please reply manually or share the real detail.")
                    return False, False
                if (norm_in and norm_in == last_incoming_norm) or (_dj.time.monotonic() - last_sent_reply_ts) < 3.0:
                    return False, False
                ok_s, err_s = _dj._send_chat_reply(
                    rep,
                    contact=contact,
                    fallback_xy=_parse_input_xy(plan_obj),
                    stop_event=stop_event,
                    my_gen=my_gen,
                    job_key=job_key,
                )
                if ok_s:
                    last_sent_reply_ts = _dj.time.monotonic()
                    if inc:
                        transcript.append({"from": "them", "text": inc})
                        last_incoming_norm = norm_in
                    transcript.append({"from": "me", "text": rep})
                    _save_mem()
                    replies_sent += 1
                    _dj._emit_watch_notice(f"Replied to {contact} ({_rep_label(replies_sent)}): {rep}")
                    return True, False
                if err_s.startswith("wrong_header:"):
                    paused_notice_sent = True
                    return False, False
                if err_s == "Cancelled":
                    return False, True
                if "active window" in err_s.lower():
                    pending_bg_trigger = "focus_retry"
                    pending_bg_ts = _dj.time.monotonic()
                    recheck_on_fg = True
                print(
                    f"[WATCH] Deferred {'background ' if is_bg else ''}reply for {contact} ({err_s}) — continuing to monitor via notifications.",
                    flush=True,
                )
                return False, False
            return False, False

        if not _is_dead() and _dj._is_chat_window_active(contact):
            hdr_ok, _ = _header_matches()
            if not hdr_ok and not tried_open_chat:
                hdr_ok = _try_open_target_chat()
            if _is_dead():
                return

            if opening_message.strip():
                op_norm = _dj._norm_msg(opening_message)
                already_opened_recently = (
                    prev_opening_sent
                    and _dj._norm_msg(prev_opening_sent) == op_norm
                    and (_dj.time.monotonic() - prev_opening_ts) < 1800.0
                )
                if already_opened_recently:
                    print(f"[WATCH] Resuming {contact} — skipping duplicate opening message.", flush=True)
                else:
                    if not hdr_ok:
                        _dj._emit_watch_notice(f"Paused: open {contact}'s chat first (wrong chat was open).")
                        return
                    ok, err = _dj._send_chat_reply(
                        opening_message,
                        contact=contact,
                        stop_event=stop_event,
                        my_gen=my_gen,
                        job_key=job_key,
                    )
                    if not ok:
                        if err == "Cancelled":
                            return
                        if "active window" in err.lower():
                            pending_bg_trigger = "focus_retry"
                            pending_bg_ts = _dj.time.monotonic()
                            recheck_on_fg = True
                        print(f"[WATCH] Deferred opening message for {contact} ({err}) — continuing to monitor via notifications.", flush=True)
                    else:
                        last_sent_reply_ts = _dj.time.monotonic()
                        transcript.append({"from": "me", "text": opening_message.strip()})
                        _save_mem(opening_sent=opening_message.strip())
                        replies_sent += 1
                        _dj._emit_watch_notice(f"Sent to {contact} ({_rep_label(replies_sent)}): {opening_message.strip()}")
                        if max_replies > 0 and replies_sent >= max_replies:
                            _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent} replies).")
                            return
                        if _sleep(1.2):
                            return
            elif hdr_ok:
                did_initial_check = True
                vtext = _dj._collect_chat_thread_lines()
                try:
                    init_plan = _dj._fast_plan_watch_reply(contact, goal, stop_condition, transcript, last_incoming_norm, vtext, pending_file_options=(pending_file_options if (_dj.time.monotonic() - pending_file_ts) < 600.0 else []))
                    if init_plan is None:
                        img = _dj.capture_screen_jpeg_b64(max_dim=1152, quality=70, grid=True)
                        init_plan = _dj._plan_chat_reply(
                            contact, goal, stop_condition, replies_sent, max_replies,
                            transcript, img, vtext, _dj._active_window_title(), last_incoming_norm,
                        )
                except Exception as e:
                    print(f"[WATCH] startup check error: {e}", flush=True)
                    init_plan = {"action": "wait"}
                if _is_dead():
                    return
                did_init_send, should_stop_init = _execute_watch_action(init_plan, is_bg=False)
                if should_stop_init:
                    return
                if did_init_send:
                    if max_replies > 0 and replies_sent >= max_replies:
                        _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent}/{max_replies} replies).")
                        return
                    if _sleep(1.2):
                        return
            else:
                _dj._emit_watch_notice(f"Watching {contact} — waiting for {contact}'s chat to be open.")

        if restore_after_opening:
            baseline_thumb = _dj._chat_thread_thumb()
            baseline_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
            baseline_bg_sig = baseline_sig
            _dj._activate_hwnd_safe(restore_after_opening)
            if restore_pos_after_opening is not None:
                try:
                    _dj.pyautogui.moveTo(restore_pos_after_opening.x, restore_pos_after_opening.y, duration=0.0)
                except Exception:
                    pass
            restore_after_opening = 0
            was_in_background = True
        elif _dj._is_chat_window_active(contact):
            baseline_thumb = _dj._chat_thread_thumb()
            baseline_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
            baseline_bg_sig = baseline_sig
        else:
            baseline_thumb = None
            baseline_sig = ()
            bg_w0 = _dj._find_chat_app_window(contact)
            if bg_w0 is not None:
                baseline_bg_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines(target_win=bg_w0))
            was_in_background = True
            _dj._emit_watch_notice(f"Watching {contact} in background — will briefly switch to WhatsApp to reply, then return.")

        def _handle_background_event(bg_win, trigger_label: str, allow_open_chat: bool = False) -> tuple[bool, bool]:
            """Focus chat app briefly, verify header, plan & reply/send file, then ALWAYS restore previous window/cursor.
            Returns (attempted, should_stop). When attempted=False, caller preserves the pending trigger to retry later.
            """
            nonlocal baseline_thumb, baseline_sig, baseline_bg_sig, tried_open_chat, bg_last_switch_ts, deferred_notice_logged
            if _dj.GOAL_ACTIVE.is_set() or _is_dead():
                if not deferred_notice_logged and not _is_dead():
                    deferred_notice_logged = True
                    print(f"[WATCH] Deferred background reply for {contact} (goal active).", flush=True)
                return False, False
            if not _dj.nav.DESKTOP.acquire(timeout=0.35):
                if not deferred_notice_logged and not _is_dead():
                    deferred_notice_logged = True
                    print(f"[WATCH] Deferred background reply for {contact} (desktop busy).", flush=True)
                return False, False
            deferred_notice_logged = False
            prev_hwnd = _dj._uia_fg_hwnd()
            try:
                prev_pos = _dj.pyautogui.position()
            except Exception:
                prev_pos = None
            replied = False
            try:
                bg_last_switch_ts = _dj.time.monotonic()
                print(f"[WATCH] Background trigger ({trigger_label}) — focusing chat to reply to {contact}.", flush=True)
                _dj._activate_window(bg_win)
                if _sleep(0.35):
                    return True, False
                hdr_bg, _ = _header_matches()
                if not hdr_bg and allow_open_chat:
                    tried_open_chat = False
                    hdr_bg = _try_open_target_chat()
                if not hdr_bg or _is_dead():
                    print(f"[WATCH] Background reply skipped — could not verify '{contact}' header.", flush=True)
                    return True, False
                curr_lines_bg = _dj._collect_chat_thread_lines()
                try:
                    plan_bg = _dj._fast_plan_watch_reply(contact, goal, stop_condition, transcript, last_incoming_norm, curr_lines_bg, pending_file_options=(pending_file_options if (_dj.time.monotonic() - pending_file_ts) < 600.0 else []))
                    if plan_bg is None:
                        img_bg = _dj.capture_screen_jpeg_b64(max_dim=1152, quality=70, grid=True)
                        plan_bg = _dj._plan_chat_reply(
                            contact, goal, stop_condition, replies_sent, max_replies,
                            transcript, img_bg, curr_lines_bg, _dj._active_window_title(), last_incoming_norm,
                        )
                except Exception as exc:
                    print(f"[WATCH] background planner error: {type(exc).__name__}: {exc}", flush=True)
                    return True, False
                if _is_dead():
                    return True, False
                replied, should_stop = _execute_watch_action(plan_bg, is_bg=True)
                if replied:
                    _sleep(0.35)
                baseline_bg_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
                baseline_sig = baseline_bg_sig
                baseline_thumb = _dj._chat_thread_thumb()
                return True, should_stop
            finally:
                if prev_hwnd and prev_hwnd != int(getattr(bg_win, "_hWnd", 0) or 0):
                    _dj._activate_hwnd_safe(prev_hwnd)
                if prev_pos is not None:
                    try:
                        _dj.pyautogui.moveTo(prev_pos.x, prev_pos.y, duration=0.0)
                    except Exception:
                        pass
                _dj.nav.DESKTOP.release()
                if replied:
                    print(f"[WATCH] Returned focus to previous window after replying to {contact}.", flush=True)

        def _check_new_notification_for_contact() -> bool:
            nonlocal seen_notif_ids
            try:
                ev_list = [e for e in _dj._collect_notification_events() if e.get("id") and e.get("labels")]
                fresh_evs = [e for e in ev_list if str(e["id"]) not in seen_notif_ids]
                seen_notif_ids.update(str(e["id"]) for e in ev_list)
                if len(seen_notif_ids) > 500:
                    seen_notif_ids = {str(e["id"]) for e in ev_list}
                for ev in fresh_evs:
                    ev_labels = [lb for lb in (ev.get("labels") or []) if not _dj._is_wa_call_or_system_text(lb)]
                    if not ev_labels:
                        continue
                    if _dj.nav.notification_matches(f"message from {contact}", ev, _dj._semantic_name_score):
                        return True
            except Exception:
                pass
            return False

        def _check_sidebar_unread_for_contact() -> bool:
            """Detect new/unread messages for contact in the foreground WhatsApp sidebar (when toast alerts are suppressed)."""
            nonlocal baseline_row_text
            try:
                sw, sh = _dj.pyautogui.size()
                vis_row, _ = _dj._pick_unique_chat_candidate(contact, sw, sh)
                if vis_row is None:
                    return False
                row_txt = " ".join(str(vis_row.get("name") or "").split())
                if not row_txt:
                    return False
                if baseline_row_text is None:
                    baseline_row_text = row_txt
                    return "unread" in row_txt.lower()
                if row_txt != baseline_row_text:
                    prev_txt = baseline_row_text
                    baseline_row_text = row_txt
                    if "unread" in row_txt.lower():
                        return True
                    if _dj._norm_msg(row_txt) != _dj._norm_msg(prev_txt):
                        return True
            except Exception:
                pass
            return False

        while not _is_dead():
            if _dj.time.monotonic() >= deadline:
                _dj._emit_watch_notice(f"Stopped watching {contact} (time limit reached, {replies_sent} replies).")
                return
            if _sleep(poll_seconds):
                return
            if not _dj._is_chat_window_active(contact):
                was_in_background = True
                if not bg_notice_sent:
                    bg_notice_sent = True
                    print(f"[WATCH] Background monitoring active for {contact} (notification-only — zero focus stealing while idle).", flush=True)
                bg_win = _dj._find_chat_app_window(contact)
                if bg_win is None:
                    continue
                if _check_new_notification_for_contact():
                    pending_bg_trigger = "notification"
                    pending_bg_ts = _dj.time.monotonic()
                if pending_bg_trigger and (_dj.time.monotonic() - pending_bg_ts) > 120.0:
                    pending_bg_trigger = ""
                if pending_bg_trigger and (_dj.time.monotonic() - bg_last_switch_ts) >= 4.0:
                    if quiet_hours and _dj._in_quiet_hours(quiet_hours):
                        continue
                    attempted_bg, should_stop = _handle_background_event(bg_win, pending_bg_trigger, allow_open_chat=True)
                    if attempted_bg:
                        pending_bg_trigger = ""
                        deferred_notice_logged = False
                    if should_stop or (max_replies > 0 and replies_sent >= max_replies):
                        if not should_stop:
                            _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent}/{max_replies} replies).")
                        return
                continue

            if was_in_background:
                was_in_background = False
                bg_notice_sent = False
                baseline_row_text = None
                if pending_bg_trigger:
                    pending_bg_trigger = ""
                    recheck_on_fg = True
                else:
                    baseline_thumb = _dj._chat_thread_thumb()
                    baseline_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
                    baseline_bg_sig = baseline_sig
                print(f"[WATCH] Chat window back in foreground for {contact}.", flush=True)

            hdr_now, hdr_txt = _header_matches()
            if not hdr_now:
                with _dj._WATCH_LOCK:
                    multi_active = len(_dj._WATCH_JOBS) > 1
                if not paused_notice_sent and not multi_active:
                    paused_notice_sent = True
                    _dj._emit_watch_notice(f"Paused watching {contact} — '{hdr_txt or 'another chat'}' is open instead of {contact}.")
                if _check_new_notification_for_contact():
                    pending_bg_trigger = "notification_other_chat"
                    pending_bg_ts = _dj.time.monotonic()
                elif _check_sidebar_unread_for_contact():
                    pending_bg_trigger = "sidebar_unread"
                    pending_bg_ts = _dj.time.monotonic()
                if pending_bg_trigger and (_dj.time.monotonic() - pending_bg_ts) > 120.0:
                    pending_bg_trigger = ""
                if pending_bg_trigger and (_dj.time.monotonic() - bg_last_switch_ts) >= 4.0:
                    if quiet_hours and _dj._in_quiet_hours(quiet_hours):
                        continue
                    fg_win = _dj._find_chat_app_window(contact)
                    if fg_win is not None:
                        attempted_fg, should_stop = _handle_background_event(fg_win, pending_bg_trigger, allow_open_chat=True)
                        if attempted_fg:
                            pending_bg_trigger = ""
                            deferred_notice_logged = False
                            baseline_row_text = None
                        if should_stop or (max_replies > 0 and replies_sent >= max_replies):
                            if not should_stop:
                                _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent}/{max_replies} replies).")
                            return
                continue
            if paused_notice_sent:
                print(f"[WATCH] Resumed watching {contact}.", flush=True)
            paused_notice_sent = False

            curr_thumb = _dj._chat_thread_thumb()
            curr_lines = _dj._collect_chat_thread_lines()
            curr_sig = _dj._chat_text_signature(curr_lines)
            need_initial_now = (not did_initial_check and not opening_message.strip()) or recheck_on_fg
            if not need_initial_now and not (_dj._thumb_changed(baseline_thumb, curr_thumb) or (curr_sig and baseline_sig and curr_sig != baseline_sig)):
                continue
            recheck_on_fg = False

            if not need_initial_now:
                if _sleep(0.9):
                    return
                if not _dj._is_chat_window_active(contact):
                    continue
                hdr_now2, _ = _header_matches()
                if not hdr_now2:
                    continue
                curr_thumb = _dj._chat_thread_thumb()
                curr_lines = _dj._collect_chat_thread_lines()
                curr_sig = _dj._chat_text_signature(curr_lines)
                if not (_dj._thumb_changed(baseline_thumb, curr_thumb) or (curr_sig and baseline_sig and curr_sig != baseline_sig)):
                    continue
            else:
                did_initial_check = True

            try:
                plan = _dj._fast_plan_watch_reply(contact, goal, stop_condition, transcript, last_incoming_norm, curr_lines, pending_file_options=(pending_file_options if (_dj.time.monotonic() - pending_file_ts) < 600.0 else []))
                if plan is None:
                    img = _dj.capture_screen_jpeg_b64(max_dim=1152, quality=70, grid=True)
                    plan = _dj._plan_chat_reply(
                        contact, goal, stop_condition, replies_sent, max_replies,
                        transcript, img, curr_lines, _dj._active_window_title(), last_incoming_norm,
                    )
                consecutive_429 = 0
            except Exception as e:
                err_str = str(e)
                print(f"[WATCH] planner error: {err_str}", flush=True)
                if "404" in err_str:
                    print(f"[WATCH] Planner 404 for {contact} — backing off 30s and continuing to monitor.", flush=True)
                    _sleep(30.0)
                    continue
                if "429" in err_str:
                    consecutive_429 += 1
                    wait_429 = 10.0 if consecutive_429 == 1 else (15.0 if consecutive_429 == 2 else 30.0)
                    print(f"[WATCH] Rate-limited (429 #{consecutive_429}) for {contact} — retrying in {int(wait_429)}s.", flush=True)
                    _sleep(wait_429)
                    continue
                _sleep(3.0)
                continue

            if _is_dead():
                return

            did_send_fg, should_stop_fg = _execute_watch_action(plan, is_bg=False)
            if should_stop_fg:
                return
            if did_send_fg:
                if max_replies > 0 and replies_sent >= max_replies:
                    _dj._emit_watch_notice(f"Done watching {contact} ({replies_sent}/{max_replies} replies).")
                    return
                if _sleep(1.2):
                    return
            if str(plan.get("action") or "").strip().lower() == "wrong_chat":
                baseline_thumb = _dj._chat_thread_thumb()
                baseline_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
                baseline_bg_sig = baseline_sig
                continue

            baseline_thumb = _dj._chat_thread_thumb()
            baseline_sig = _dj._chat_text_signature(_dj._collect_chat_thread_lines())
            baseline_bg_sig = baseline_sig
    except Exception as exc:
        if not _is_dead():
            _dj._emit_watch_notice(f"Chat watch stopped: {exc}")
    finally:
        with _dj._WATCH_LOCK:
            if job_key and job_key in _dj._WATCH_JOBS and _dj._WATCH_JOBS[job_key]["gen"] == my_gen:
                _dj._WATCH_JOBS.pop(job_key, None)
            if _dj._WATCH_JOBS:
                first_j = next(iter(_dj._WATCH_JOBS.values()))
                _dj._WATCH_CONTACT = first_j["contact"]
                _dj._WATCH_GOAL = first_j["goal"]
                _dj.WATCH_ACTIVE.set()
            elif _dj._WATCH_GEN == my_gen or not job_key:
                _dj.WATCH_ACTIVE.clear()
                _dj._WATCH_CONTACT = ""
                _dj._WATCH_GOAL = ""
                _WATCH_STOP_EVENT = None
        print(f"[WATCH END] {contact} (gen={my_gen}, replies_sent={replies_sent})", flush=True)


def start_watch_chat(_dj, 
    contact: str,
    goal: str,
    stop_condition: str = "",
    opening_message: str = "",
    max_replies: int = 0,
    max_minutes: float = 15.0,
    poll_seconds: float = 1.0,
    tone: str = "",
    quiet_hours: str = "",
    replace_all: bool = False,
) -> dict:
    pass
    job_key = _dj._compact_name(contact) or contact.strip().lower()
    old_evs: list[_dj.threading.Event] = []
    old_ts: list[_dj.threading.Thread] = []
    with _dj._WATCH_LOCK:
        # Check if already watching the same contact with the same goal.
        existing = _dj._WATCH_JOBS.get(job_key)
        if (
            not replace_all
            and existing is not None
            and existing.get("thread") is not None
            and existing["thread"].is_alive()
            and (not goal or _dj._norm_msg(goal) == _dj._norm_msg(existing.get("goal", "")))
        ):
            return {
                "ok": True,
                "already_watching": True,
                "contact": existing["contact"],
                "active_contacts": [j["contact"] for j in _dj._WATCH_JOBS.values()],
                "note": f"Already actively watching '{existing['contact']}'; continuing seamlessly.",
            }
        if replace_all:
            for j in _dj._WATCH_JOBS.values():
                old_evs.append(j["stop_event"])
                if j.get("thread") is not None:
                    old_ts.append(j["thread"])
            _dj._WATCH_JOBS.clear()
            if _dj._WATCH_STOP_EVENT is not None:
                old_evs.append(_dj._WATCH_STOP_EVENT)
        elif existing is not None:
            old_evs.append(existing["stop_event"])
            if existing.get("thread") is not None:
                old_ts.append(existing["thread"])
        _dj._WATCH_GEN += 1
        my_gen = _dj._WATCH_GEN
        my_ev = _dj.threading.Event()
        _dj._WATCH_JOBS[job_key] = {
            "contact": contact,
            "goal": goal,
            "tone": str(tone or ""),
            "quiet_hours": str(quiet_hours or ""),
            "gen": my_gen,
            "stop_event": my_ev,
            "thread": None,
        }
        _dj._WATCH_STOP_EVENT = my_ev
        _dj._WATCH_CONTACT = contact
        _dj._WATCH_GOAL = goal
        _dj.WATCH_CANCEL.clear()
        _dj.WATCH_ACTIVE.set()
        active_list = [j["contact"] for j in _dj._WATCH_JOBS.values()]
    for ev in old_evs:
        ev.set()
    for ot in old_ts:
        if ot.is_alive():
            ot.join(timeout=1.0)
    t = _dj.threading.Thread(
        target=_dj._watch_chat_worker,
        args=(contact, goal, stop_condition, opening_message, max_replies, max_minutes, poll_seconds, my_ev, my_gen, tone, quiet_hours, job_key),
        name=f"JarvisWatchChat-{my_gen}",
        daemon=True,
    )
    with _dj._WATCH_LOCK:
        _dj._WATCH_THREAD = t
        if job_key in _dj._WATCH_JOBS and _dj._WATCH_JOBS[job_key]["gen"] == my_gen:
            _dj._WATCH_JOBS[job_key]["thread"] = t
    t.start()
    return {
        "ok": True,
        "status": "watching",
        "contact": contact,
        "goal": goal,
        "tone": tone,
        "quiet_hours": quiet_hours,
        "active_contacts": active_list,
        "max_replies": "unlimited" if int(max_replies or 0) <= 0 else int(max_replies),
        "max_minutes": max(1.0, min(60.0, float(max_minutes))),
        "note": f"Monitoring {', '.join(active_list)} in the background (0 API cost while idle). Say 'stop' or click 'Stop Active Task' to end.",
    }


_BROWSER_UI_NOISE = (
    "minimize", "restore", "maximize", "close", "install", "bookmark this tab",
    "extensions", "jarvis dom bridge", "new tab", "address and search bar",
    "https://web.whatsapp.com", "http://web.whatsapp.com",
)


def _is_browser_title(title: str) -> bool:
    low = str(title or "").lower()
    return any(b in low for b in ("google chrome", "microsoft edge", "brave", "firefox", "cốc cốc", "coc coc"))


def _header_bounds_from_doc_or_win(_dj, sw: int, sh: int, doc=None) -> tuple[int, int, int, int]:
    """Return (min_x, min_y, max_x, max_y) for the right-pane chat header inside the webpage doc (skips Chrome toolbar)."""
    if doc is not None:
        try:
            rc = doc.BoundingRectangle
            if rc and (rc.right - rc.left) >= 200 and (rc.bottom - rc.top) >= 180:
                dl, dt, dr, db = int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
                dw, dh = dr - dl, db - dt
                min_x = int(dl + dw * (0.29 if dw >= 900 else 0.08))
                max_y = min(db, int(dt + max(88, dh * 0.14)))
                return min_x, dt, int(dl + dw * 0.88), max_y
        except Exception:
            pass
    try:
        win_hdr = _dj.pyautogui.getActiveWindow()
    except Exception:
        win_hdr = None
    if win_hdr and win_hdr.width >= 200 and win_hdr.height >= 150:
        is_br = _is_browser_title(getattr(win_hdr, "title", ""))
        top_skip = max(110, int(win_hdr.height * 0.095)) if is_br else max(24, int(win_hdr.height * 0.025))
        min_x = int(win_hdr.left + win_hdr.width * (0.29 if win_hdr.width >= 900 else 0.08))
        min_y = int(win_hdr.top + top_skip)
        max_y = min(sh, int(min_y + max(90, win_hdr.height * 0.14)))
        return min_x, min_y, min(sw, int(win_hdr.left + win_hdr.width * 0.88)), max_y
    return int(sw * 0.29), 0, int(sw * 0.88), int(sh * 0.14)


def _is_browser_chrome_noise(name: str) -> bool:
    low = " ".join(str(name or "").split()).lower()
    if not low or low in ("x", "×", "✕", "o—", "—o"):
        return True
    return any(tok in low for tok in _BROWSER_UI_NOISE)


def _find_chat_header_blob_cached(_dj, sw: int, sh: int) -> list[str]:
    """Single-IPC cached UIA read of the right-pane chat header (reaches past node #455; skips Chrome toolbar)."""
    seen: list[str] = []
    fg_hwnd = _dj._uia_fg_hwnd()
    if _dj._uia_is_hwnd_slow(fg_hwnd):
        return seen
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            root = _dj._uia_root("active")
            if not root or not root.Exists(0, 0):
                return seen
            doc = _dj._browser_document_root(root)
            sr = doc if doc is not None else root
            hdr_min_x, hdr_min_y, hdr_max_x, hdr_max_y = _header_bounds_from_doc_or_win(_dj, sw, sh, doc=doc)
            pool = _dj._uia_find_all_cached(
                sr,
                ("ButtonControl", "TextControl", "HyperlinkControl"),
                budget=0.18,
                max_scan=900,
            ) or []
            for cname, _ctype, cx, cy in pool:
                if hdr_min_x <= cx <= hdr_max_x and hdr_min_y <= cy <= hdr_max_y:
                    nm = " ".join(str(cname or "").split())
                    if nm and not _is_browser_chrome_noise(nm) and nm not in seen:
                        seen.append(nm)
    except Exception:
        pass
    return seen


def _find_chat_sidebar_cached(_dj, sw: int, sh: int) -> list[dict]:
    """Single-IPC cached UIA read of left-sidebar chat rows (fast path before slow UIA walks / OCR)."""
    fg_hwnd = _dj._uia_fg_hwnd()
    if _dj._uia_is_hwnd_slow(fg_hwnd):
        return []
    out: list[dict] = []
    try:
        max_x = int(sw * 0.48)
        min_y = int(sh * 0.12)
        with _dj.auto.UIAutomationInitializerInThread():
            root = _dj._uia_root("active")
            if not root or not root.Exists(0, 0):
                return []
            doc = _dj._browser_document_root(root)
            sr = doc if doc is not None else root
            pool = _dj._uia_find_all_cached(
                sr,
                ("ListItemControl", "DataItemControl", "ButtonControl", "TextControl"),
                budget=0.22,
                max_scan=900,
            ) or []
            for cname, ctype, cx, cy in pool:
                if cx <= max_x and cy >= min_y:
                    nm = (cname or "").strip()
                    if nm:
                        out.append({"name": nm, "type": ctype.replace("Control", ""), "cx": cx, "cy": cy})
    except Exception:
        return []
    return out


def _verify_chat_header_matches(_dj, contact: str, sw: int, sh: int) -> tuple[bool, str]:
    """Verify the active right-pane chat header semantically matches contact (handles spaces, phonetics, synonyms)."""
    if not _dj._compact_name(contact):
        return False, ""

    hdr_prefixes = (
        "contact info ",
        "profile details ",
        "group info ",
        "view profile ",
        "open chat info ",
    )

    def _matches_text(blob: str) -> bool:
        if not blob or not blob.strip():
            return False
        pieces = [p.strip() for p in str(blob).replace("\n", "|").split("|") if p.strip()]
        for piece in pieces + [blob]:
            cleaned_piece = piece
            low_p = piece.lower()
            for pref in hdr_prefixes:
                if low_p.startswith(pref):
                    cleaned_piece = piece[len(pref):].strip()
                    break
            if _dj._semantic_name_score(contact, piece) >= 0.78:
                return True
            if cleaned_piece and cleaned_piece != piece and _dj._semantic_name_score(contact, cleaned_piece) >= 0.78:
                return True
        return False

    seen_hdr: list[str] = []
    cached_hdr = _dj._find_chat_header_blob_cached(sw, sh)
    if cached_hdr:
        cached_blob = " | ".join(cached_hdr)
        if _matches_text(cached_blob):
            return True, cached_blob[:160]
        # Definitive mismatch (e.g. 'Contact info Mummy' open while looking for 'Sai Teja') — skip slow walk & OCR!
        if any(s.lower().startswith(hdr_prefixes) for s in cached_hdr):
            return False, cached_blob[:160]
        seen_hdr.extend(cached_hdr)

    fg_hwnd = _dj._uia_fg_hwnd()
    doc_rect_bounds: tuple[int, int, int, int] | None = None
    if not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            doc_for_b = None
            try:
                with _dj.auto.UIAutomationInitializerInThread():
                    r_b = _dj._uia_root("active")
                    if r_b and r_b.Exists(0, 0):
                        doc_for_b = _dj._browser_document_root(r_b)
            except Exception:
                doc_for_b = None
            hdr_min_x, hdr_min_y, hdr_max_x, hdr_max_y = _header_bounds_from_doc_or_win(_dj, sw, sh, doc=doc_for_b)
            doc_rect_bounds = (hdr_min_x, hdr_min_y, hdr_max_x, hdr_max_y)
            # WhatsApp Desktop 2026 wraps Chrome_WidgetWin_1 inside WinUIDesktopWin32WindowClass,
            # placing 'Contact info <Name>' around node #455 (well past max_items=80).
            for e in _dj._collect_ui_elements("active", max_depth=24, max_items=280):
                if hdr_min_x <= e["cx"] <= hdr_max_x and hdr_min_y <= e["cy"] <= hdr_max_y:
                    nm = (e.get("name") or "").strip()
                    if nm and not _is_browser_chrome_noise(nm) and nm not in seen_hdr:
                        seen_hdr.append(nm)
            hdr_blob = " | ".join(seen_hdr)
            if _matches_text(hdr_blob):
                return True, hdr_blob[:160]
        except Exception:
            pass

    # Fast cropped top-header OCR (~0.1s): anchored inside document rect (skips Chrome tabs/omnibox)
    # so neither browser chrome nor lower sidebar chat previews false-match as the open chat header!
    try:
        win = _dj.pyautogui.getActiveWindow()
        if win and win.width > 200 and win.height > 150:
            if doc_rect_bounds is not None:
                _dx1, y1, x2, y2 = doc_rect_bounds
                doc_left_base = max(0, _dx1 - int(win.width * (0.29 if win.width >= 900 else 0.08)))
            else:
                _dx1, y1, x2, y2 = _header_bounds_from_doc_or_win(_dj, sw, sh, doc=None)
                doc_left_base = max(0, int(win.left))
            # Try right-pane header first when wide (maximized WhatsApp); fall back to 0.08 if sidebar is collapsed/cropped.
            frac_candidates = (0.29, 0.08) if win.width >= 900 else (0.08,)
            for hdr_frac_x in frac_candidates:
                x1 = max(0, int(doc_left_base + win.width * hdr_frac_x))
                if x2 - x1 <= 80 or y2 - y1 <= 30:
                    continue
                crop = _dj.ImageGrab.grab(bbox=(x1, y1, x2, y2))
                lines = _dj._ocr_extract_lines(img=crop, timeout=1.8)
                ocr_blob = " | ".join(
                    (ln.get("t") or "").strip()
                    for ln in lines
                    if ln.get("t") and not _is_browser_chrome_noise(ln.get("t"))
                )
                if _matches_text(ocr_blob):
                    return True, ocr_blob[:160]
                if ocr_blob:
                    seen_hdr.append(ocr_blob)
                    break
    except Exception:
        pass
    return False, " | ".join(seen_hdr)[:160]


def _pick_unique_chat_candidate(_dj, contact: str, sw: int, sh: int) -> tuple[dict | None, list[dict]]:
    """Find a unique clickable chat row in the left sidebar using semantic/phonetic/compact matching."""
    fg_hwnd = _dj._uia_fg_hwnd()
    pool: list[dict] = _dj._find_chat_sidebar_cached(sw, sh)

    def _score_pool(items: list[dict]) -> list[tuple[float, dict]]:
        scored_out: list[tuple[float, dict]] = []
        seen_pos: set[tuple[int, int]] = set()
        for e in items:
            etype = str(e.get("type") or "")
            nm = (e.get("name") or "").strip()
            nm_low = _dj._fold_ascii(nm).lower()
            if not nm or etype in ("Edit", "ComboBox"):
                continue
            if e["cx"] > int(sw * 0.48) or e["cy"] < int(sh * 0.12):
                continue
            if any(skip in nm_low for skip in ("search or start", "search messages", "ask meta ai", "type a message")):
                continue
            # Score against the first line (and strip WhatsApp unread prefix + timestamp/preview) first, then full text.
            first_line = nm.splitlines()[0].strip()
            cleaned_row = _dj._re.sub(r"^\d+\s+unread\s+messages?\s+", "", first_line, flags=_dj._re.I).strip()
            cleaned_row = _dj._re.split(r"\s+(?:\d{1,2}:\d{2}(?:\s*[ap]m)?|yesterday)\b", cleaned_row, maxsplit=1, flags=_dj._re.I)[0].strip()
            sc = _dj._semantic_name_score(contact, cleaned_row or first_line)
            if sc < 0.78 and cleaned_row != first_line:
                sc = max(sc, _dj._semantic_name_score(contact, first_line))
            if sc < 0.78 and first_line != nm:
                sc = _dj._semantic_name_score(contact, nm)
            if sc < 0.78:
                continue
            pk = (e["cx"] // 30, e["cy"] // 24)
            if pk in seen_pos:
                continue
            seen_pos.add(pk)
            scored_out.append((sc, e))
        return scored_out

    scored = _score_pool(pool)
    best_so_far = max((sc for sc, _ in scored), default=0.0)
    if best_so_far < 0.94 and not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            name_pool = _dj._find_ui_elements_by_name(contact, scope="active") or []
            if name_pool:
                scored_name = _score_pool(name_pool)
                if scored_name:
                    scored = scored + scored_name
                    best_so_far = max(sc for sc, _ in scored)
        except Exception:
            pass
    # Don't settle for a weak preview match (e.g. 'Sare Mummy...' at 0.78) — scan full UIA list & sidebar OCR!
    if best_so_far < 0.94 and not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            full_pool = _dj._collect_ui_elements("active", max_items=250) or []
            if full_pool:
                scored_full = _score_pool(full_pool)
                if scored_full:
                    scored = scored + scored_full
                    best_so_far = max(sc for sc, _ in scored)
        except Exception:
            pass
    if best_so_far < 0.94:
        try:
            win = _dj.pyautogui.getActiveWindow()
            if win and win.width > 200 and win.height > 150:
                sx1 = max(0, int(win.left))
                sy1 = max(0, int(win.top + win.height * 0.12))
                sx2 = min(sw, int(win.left + win.width * 0.46))
                sy2 = min(sh, int(win.top + win.height * 0.96))
                if sx2 - sx1 > 80 and sy2 - sy1 > 80:
                    crop = _dj.ImageGrab.grab(bbox=(sx1, sy1, sx2, sy2))
                    ocr_pool = [
                        {
                            "name": (ln.get("t") or "").strip(),
                            "type": "OCR",
                            "cx": int(ln["cx"]) + sx1,
                            "cy": int(ln["cy"]) + sy1,
                        }
                        for ln in _dj._ocr_extract_lines(img=crop, timeout=1.8)
                        if (ln.get("t") or "").strip()
                    ]
                    ocr_scored = _score_pool(ocr_pool)
                    if ocr_scored:
                        scored = scored + ocr_scored
        except Exception:
            pass

    if not scored:
        return None, []
    # Keep top match tier so exact/compact/phonetic/synonym contact titles beat message previews (e.g. 'Sare Mummy...').
    max_sc = max(sc for sc, _ in scored)
    tier_floor = max(0.78, max_sc - 0.08)
    best_tier = [(sc, e) for sc, e in scored if sc >= tier_floor]
    best_tier.sort(key=lambda item: (-item[0], item[1]["cy"], item[1]["cx"]))
    # Scale vertical row dedup with screen height (e.g. ~75px on 2880x1800) so one chat row's children don't look ambiguous.
    row_band = max(42, int(sh * 0.042))
    dedup_rows: list[dict] = []
    for _, e in best_tier:
        if any(abs(e["cy"] - r["cy"]) <= row_band for r in dedup_rows):
            continue
        dedup_rows.append(e)
    if len(dedup_rows) == 1:
        return dedup_rows[0], dedup_rows
    return None, dedup_rows[:5]


def _send_chat_message_fast(_dj, contact: str, message: str, app: str = "whatsapp", send: bool = True, open_only: bool = False) -> tuple[dict, str | None]:
    """Run focus/launch -> search contact -> verify header -> type -> optional Enter in one local tool call."""
    app_name = (app or "whatsapp").strip()
    sw, sh = _dj.pyautogui.size()

    def _fail(payload: dict) -> tuple[dict, str | None]:
        payload.setdefault("ok", False)
        payload["active_window"] = _dj._active_window_title()
        try:
            return payload, _dj.capture_screen_jpeg_b64(max_dim=1024, quality=65, grid=True, som=False)
        except Exception:
            return payload, None

    # 1. Focus existing desktop window, or launch native app and wait cleanly for its window.
    win = _dj._find_desktop_app_window(app_name)
    if win is None:
        exact_native = _dj._find_start_app(app_name, strict_exact=True, native_only=True)
        if exact_native:
            try:
                _dj._launch_start_app(*exact_native)
            except Exception as exc:
                return _fail({"error": f"Failed to launch {app_name}: {exc}"})
        else:
            matches = _dj._matching_windows(app_name, exclude_browsers=False)
            win = matches[0] if matches else None
        if win is None:
            deadline = _dj.time.monotonic() + 6.0
            while _dj.time.monotonic() < deadline:
                win = _dj._find_desktop_app_window(app_name)
                if win is not None:
                    break
                _dj.time.sleep(0.20)
    if win is None:
        return _fail({
            "error": f"'{app_name}' window did not appear yet. Wait a moment and retry, or pass browser='chrome' to open the web version.",
            "app_not_ready": True,
        })
    win_hwnd = int(getattr(win, "_hWnd", 0) or 0)
    if win_hwnd and win_hwnd == _dj._uia_fg_hwnd():
        _dj.time.sleep(0.02)
    else:
        _dj._activate_window(win)
        _dj.time.sleep(0.08)

    def _click_and_verify_row(row_obj: dict) -> tuple[bool, str]:
        before_open = _dj._screen_thumb()
        _dj.pyautogui.click(row_obj["cx"], row_obj["cy"])
        if before_open is not None:
            deadline = _dj.time.monotonic() + 0.85
            while _dj.time.monotonic() < deadline:
                _dj.time.sleep(0.05)
                cur_t = _dj._screen_thumb()
                if cur_t is not None and _dj._thumb_changed(before_open, cur_t):
                    _dj.time.sleep(0.10)
                    break
        else:
            _dj.time.sleep(0.20)
        return _dj._verify_chat_header_matches(contact, sw, sh)

    # 2. Screen-first: if the target chat is ALREADY open, skip sidebar & search entirely!
    t_chat0 = _dj.time.monotonic()
    hdr_ok, hdr_text = _dj._verify_chat_header_matches(contact, sw, sh)
    t_hdr1 = _dj.time.monotonic()
    t_pick = t_hdr1
    used_mode = "already_open"

    # 3. Screen-first: if NOT open, check if contact row is ALREADY visible in the sidebar (NO search bar!).
    if not hdr_ok:
        vis_row, vis_cands = _dj._pick_unique_chat_candidate(contact, sw, sh)
        if vis_row is None and not vis_cands:
            # Cold-loading chat apps (e.g. WhatsApp) briefly render an empty sidebar; wait briefly before searching.
            start_kseq_wa = int(getattr(_dj, "_KILL_SEQ", 0))
            wait_rows_dl = _dj.time.monotonic() + 2.5
            while (
                _dj.time.monotonic() < wait_rows_dl
                and int(getattr(_dj, "_KILL_SEQ", 0)) == start_kseq_wa
                and not (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())
                and not _dj.APP_EXIT.is_set()
            ):
                _dj.time.sleep(0.35)
                vis_row, vis_cands = _dj._pick_unique_chat_candidate(contact, sw, sh)
                if vis_row is not None or vis_cands:
                    break
        t_pick = _dj.time.monotonic()
        if vis_row is not None:
            print(f"[CHAT] visible_click '{vis_row['name']}' @ ({vis_row['cx']}, {vis_row['cy']}) (hdr={int((t_hdr1-t_chat0)*1000)}ms pick={int((t_pick-t_hdr1)*1000)}ms)", flush=True)
            hdr_ok, hdr_text = _click_and_verify_row(vis_row)
            if hdr_ok:
                used_mode = "visible_click"
        else:
            print(f"[CHAT] not uniquely visible (hdr={hdr_text!r}, cands={[c['name'] for c in vis_cands[:3]]}) -> using search", flush=True)
    else:
        print(f"[CHAT] already_open '{hdr_text}' (hdr={int((t_hdr1-t_chat0)*1000)}ms, skipped sidebar & search)", flush=True)

    # 4. ONLY if neither open nor visibly shown on screen, use the chat search bar.
    if not hdr_ok:
        used_mode = "search"
        before_search = _dj._screen_thumb()
        search_focused = False
        fg_hwnd = _dj._uia_fg_hwnd()
        if not _dj._uia_is_hwnd_slow(fg_hwnd):
            try:
                edits = _dj._find_search_edit(scope="active", split_sidebar=True)
                if edits:
                    _dj.pyautogui.click(edits[0]["cx"], edits[0]["cy"])
                    _dj.time.sleep(0.10)
                    search_focused = True
            except Exception:
                pass
        if not search_focused:
            _dj.pyautogui.hotkey("ctrl", "f")
            _dj.time.sleep(0.18)

        # Try the spoken query first, then compact (space-stripped) and semantic kinship synonyms if 0 rows match.
        search_queries = [contact]
        c_comp = _dj._compact_name(contact)
        if c_comp and c_comp != contact.lower().strip():
            search_queries.append(c_comp)
        for syn in _dj._contact_synonyms(contact)[:3]:
            if syn not in [q.lower() for q in search_queries]:
                search_queries.append(syn)

        row, cands = None, []
        for qi, q_try in enumerate(search_queries):
            if qi > 0:
                before_search = _dj._screen_thumb()
            _dj.pyautogui.hotkey("ctrl", "a")
            _dj.pyautogui.press("backspace")
            _dj.time.sleep(0.05)
            _dj._type_unicode_text(q_try, interval=0.010)
            if before_search is not None:
                deadline = _dj.time.monotonic() + 2.2
                while _dj.time.monotonic() < deadline:
                    _dj.time.sleep(0.08)
                    cur_t = _dj._screen_thumb()
                    if cur_t is not None and _dj._thumb_changed(before_search, cur_t):
                        _dj.time.sleep(0.22)
                        break
            else:
                _dj.time.sleep(0.45)
            row, cands = _dj._pick_unique_chat_candidate(contact, sw, sh)
            if row is not None or cands:
                break
        if row is None:
            if cands:
                return _fail({
                    "ambiguous": True,
                    "error": f"Multiple chats matched '{contact}'. Ask the user which one to message before sending.",
                    "matches": [c["name"] for c in cands],
                })
            return _fail({
                "not_found": True,
                "error": f"Could not find a chat row matching '{contact}' in '{win.title}'. Nothing was sent.",
            })

        hdr_ok, hdr_text = _click_and_verify_row(row)
        if not hdr_ok:
            return _fail({
                "header_mismatch": True,
                "error": f"Refused to send: active chat header did not verify as '{contact}' (seen: '{hdr_text}').",
                "clicked_candidate": row["name"],
            })

    if open_only:
        return {
            "ok": True,
            "app": win.title,
            "contact": contact,
            "header_verified": hdr_text,
            "navigation": used_mode,
        }, None

    # 6. Focus message composer (right pane bottom) via cached single-IPC lookup first.
    composer_clicked = False
    cached_comp = _dj._find_chat_composer_cached(int(sw * 0.28), int(sh * 0.72))
    if cached_comp is not None:
        _dj.pyautogui.click(cached_comp[0], cached_comp[1])
        composer_clicked = True
    fg_hwnd = _dj._uia_fg_hwnd()
    if not composer_clicked and not _dj._uia_is_hwnd_slow(fg_hwnd):
        try:
            for e in _dj._collect_ui_elements("active", max_items=90):
                nm_low = _dj._fold_ascii(e.get("name") or "").lower()
                if (
                    e.get("type") in ("Edit", "Document")
                    and e["cx"] >= int(sw * 0.28)
                    and e["cy"] >= int(sh * 0.72)
                    and any(k in nm_low for k in ("type a message", "write a message", "message", "reply"))
                    and "search" not in nm_low
                ):
                    _dj.pyautogui.click(e["cx"], e["cy"])
                    composer_clicked = True
                    break
        except Exception:
            pass
    if not composer_clicked:
        _dj.pyautogui.click(int(win.left + win.width * 0.60), int(win.top + win.height * 0.91))
    _dj.time.sleep(0.05)

    with _dj._CHAT_SEND_LOCK:
        hdr_ok2, hdr_text2 = _dj._verify_chat_header_matches(contact, sw, sh)
        if not hdr_ok2:
            return _fail({
                "header_mismatch": True,
                "error": f"Refused to send: chat switched away from '{contact}' before typing (seen: '{hdr_text2}').",
            })
        before_send = _dj._screen_thumb()
        _dj._type_unicode_text(message, interval=min(0.012, 2.0 / max(1, len(message))))
        if send:
            _dj.pyautogui.press("enter")

    result, image = _dj._verify_after_action(
        {
            "ok": True,
            "app": win.title,
            "contact": contact,
            "header_verified": hdr_text,
            "message": message,
            "sent": bool(send),
            "source": "fast_chat_send",
            "navigation": used_mode,
        },
        delay=0.20,
        before_thumb=before_send,
    )
    if send:
        # Enter was issued. Confirm the composer cleared before claiming the
        # note was submitted. An unknown UIA state stays unverified.
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                focused = _dj.auto.GetFocusedControl()
                name = (focused.Name or "").lower() if focused else ""
                value = focused.GetValuePattern() if focused else None
                empty = (value is not None and isinstance(value.Value, str)
                         and not value.Value.strip())
                same_chat, _ = _dj._verify_chat_header_matches(contact, sw, sh)
                result["submission_verified"] = bool(
                    same_chat and empty and any(word in name for word in
                                                ("message", "reply", "type")))
        except Exception:
            result["submission_verified"] = False
    return result, image


_WA_FAST_QUERY_HINT: tuple[str, bool] | tuple[str, bool, int] | None = None


def _wa_uia_find_all_cached(
    _dj,
    start_root,
    type_names: tuple[str, ...],
    allow_offscreen_in_view: bool = False,
    budget: float = 0.45,
    max_scan: int = 2400,
    include_unnamed: bool = False,
) -> list[tuple] | None:
    """Exact port of Downloads/Jarvis/jarvis_vision.py:_uia_find_all_cached (2-attempt retry, per-element guard, no slow-hwnd blackout)."""
    raw_el = getattr(start_root, "Element", None)
    if raw_el is None:
        kw_fb: dict = {"budget": budget, "max_scan": max_scan}
        if allow_offscreen_in_view:
            kw_fb["allow_offscreen_in_view"] = True
        if include_unnamed:
            kw_fb["include_unnamed"] = True
        return _dj._uia_find_all_cached(start_root, type_names, **kw_fb)
    try:
        import uiautomation.uiautomation as _u

        uia = (
            _u._AutomationClient.instance().IUIAutomation
            if hasattr(_u, "_AutomationClient")
            else (_dj._get_fast_uia() if hasattr(_dj, "_get_fast_uia") else None)
        )
        if uia is None:
            return None
        ct_ids = [getattr(_u.ControlType, t) for t in type_names if hasattr(_u.ControlType, t)]
        if not ct_ids:
            return None
        cond = (
            uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, ct_ids[0])
            if len(ct_ids) == 1
            else uia.CreateOrConditionFromArray([uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, cid) for cid in ct_ids])
        )
        cr = uia.CreateCacheRequest()
        cr.AddProperty(_u.PropertyId.NameProperty)
        cr.AddProperty(_u.PropertyId.ControlTypeProperty)
        cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
        cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
        arr = None
        for attempt_f in range(2):
            try:
                arr = raw_el.FindAllBuildCache(4, cond, cr)  # 4 = TreeScope_Descendants
                break
            except Exception:
                if attempt_f == 0:
                    _dj.time.sleep(0.025)
                else:
                    return None
        if not arr:
            return []
        sw, sh = _dj.pyautogui.size() if (allow_offscreen_in_view or include_unnamed) else (0, 0)
        clip_rc = None
        try:
            rr = start_root.BoundingRectangle
            if rr and (rr.right - rr.left) > 4 and (rr.bottom - rr.top) > 4:
                clip_rc = (int(rr.left), int(rr.top), int(rr.right), int(rr.bottom))
        except Exception:
            pass
        deadline = _dj.time.monotonic() + budget
        out: list[tuple] = []
        n_arr = int(arr.Length or 0)
        for i in range(n_arr):
            if (i & 63) == 63 and _dj.time.monotonic() > deadline:
                break
            try:
                el = arr.GetElement(i)
                offscreen = bool(el.CachedIsOffscreen)
                if offscreen and not allow_offscreen_in_view:
                    continue
                cname = (el.CachedName or "").strip()
                if not cname and not include_unnamed:
                    continue
                rc = el.CachedBoundingRectangle
            except Exception:
                continue
            if not rc or (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                continue
            if clip_rc is not None:
                vl = max(clip_rc[0], int(rc.left))
                vt = max(clip_rc[1], int(rc.top))
                vr = min(clip_rc[2], int(rc.right))
                vb = min(clip_rc[3], int(rc.bottom))
                if (vr - vl) > 2 and (vb - vt) > 2:
                    cx, cy = (vl + vr) // 2, (vt + vb) // 2
                elif allow_offscreen_in_view and offscreen:
                    cx, cy = (int(rc.left) + int(rc.right)) // 2, (int(rc.top) + int(rc.bottom)) // 2
                else:
                    continue
            else:
                cx, cy = (int(rc.left) + int(rc.right)) // 2, (int(rc.top) + int(rc.bottom)) // 2
            if include_unnamed and (rc.right - rc.left) > max(400, int(sw * 0.45)) and (rc.bottom - rc.top) > max(260, int(sh * 0.40)):
                continue
            if allow_offscreen_in_view and offscreen and not (0 <= cx < sw and 0 <= cy < sh and (rc.right - rc.left) > 4 and (rc.bottom - rc.top) > 4):
                continue
            try:
                ctype = _u.ControlTypeNames.get(el.CachedControlType, "")
            except Exception:
                continue
            out.append((cname, ctype, cx, cy))
            if len(out) >= max_scan:
                break
        return out
    except Exception:
        return None


def _webview2_child_hwnd(hwnd: int) -> tuple[int, bool]:
    """Fast (<0.25ms) Win32 scan returning (webview2_child_hwnd, has_modal_dialog) for WinUI/UWP WebView2 hosts."""
    if not hwnd:
        return 0, False
    try:
        import ctypes as _ct
        from ctypes import wintypes as _wt_wv

        u32 = _ct.windll.user32
        hits: list[tuple[int, int]] = []
        has_modal = False
        _CLS_PRIO = {"Chrome_WidgetWin_1": 0, "Chrome_WidgetWin_0": 1, "Chrome_RenderWidgetHostHWND": 3}
        EnumProc = _ct.WINFUNCTYPE(_wt_wv.BOOL, _wt_wv.HWND, _wt_wv.LPARAM)

        def _cb(ch, _lp):
            nonlocal has_modal
            try:
                if not u32.IsWindowVisible(ch):
                    return True
                buf = _ct.create_unicode_buffer(128)
                u32.GetClassNameW(ch, buf, 128)
                cls = buf.value
                if cls == "#32770":
                    has_modal = True
                    return False
                if cls in _CLS_PRIO or cls.startswith("Chrome_WidgetWin_"):
                    hits.append((_CLS_PRIO.get(cls, 2), int(ch)))
            except Exception:
                pass
            return True

        u32.EnumChildWindows(hwnd, EnumProc(_cb), 0)
        if has_modal:
            return 0, True
        if hits:
            hits.sort(key=lambda item: item[0])
            return hits[0][1], False
    except Exception:
        pass
    return 0, False


def _inspect_wa_message_bubbles(_dj, scope: str = "active") -> tuple[list[dict], int, int, int]:
    """Extract visible WhatsApp message rows with window-relative sizing, inner bubble boxes, media flags, and ownership."""
    sw, sh = _dj.pyautogui.size()
    pane_x = int(sw * 0.43)
    bubbles: list[dict] = []
    fast_hint = _WA_FAST_QUERY_HINT
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            import uiautomation.uiautomation as _u

            root = _dj._uia_root(scope)
            if not root or not root.Exists(0, 0):
                return bubbles, pane_x, sw, sh
            sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
            raw_sr = getattr(sr, "Element", None)
            if raw_sr is None:
                return bubbles, pane_x, sw, sh

            # Derive pane geometry from the actual window/document bounds so resized or split windows work cleanly.
            win_l, win_t, win_r, win_b = 0, 0, sw, sh
            try:
                sr_rc = sr.BoundingRectangle or root.BoundingRectangle
                if sr_rc and (sr_rc.right - sr_rc.left) >= 200 and (sr_rc.bottom - sr_rc.top) >= 200:
                    win_l = max(0, int(sr_rc.left))
                    win_t = max(0, int(sr_rc.top))
                    win_r = min(sw, int(sr_rc.right))
                    win_b = min(sh, int(sr_rc.bottom))
            except Exception:
                pass
            win_w = max(200, win_r - win_l)
            win_h = max(200, win_b - win_t)
            pane_x = win_l + int(win_w * 0.43)

            uia = (
                _u._AutomationClient.instance().IUIAutomation
                if hasattr(_u, "_AutomationClient")
                else (_dj._get_fast_uia() if hasattr(_dj, "_get_fast_uia") else None)
            )
            cond = uia.CreateOrConditionFromArray([
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.DataItemControl),
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.EditControl),
                uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.ButtonControl),
            ])
            cr = uia.CreateCacheRequest()
            cr.AddProperty(_u.PropertyId.NameProperty)
            cr.AddProperty(_u.PropertyId.ControlTypeProperty)
            cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
            cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
            arr = raw_sr.FindAllBuildCache(4, cond, cr)

            compose_left = None
            compose_right = None
            compose_top = None
            header_left = None
            raw_data_rows = []
            for i in range(arr.Length if arr else 0):
                try:
                    el = arr.GetElement(i)
                    if el.CachedIsOffscreen:
                        continue
                    rc = el.CachedBoundingRectangle
                    if not rc or (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                        continue
                    ct = el.CachedControlType
                    cn = (el.CachedName or "").strip()
                    low_cn = cn.lower()
                except Exception:
                    continue
                if ct == _u.ControlType.EditControl and any(w in low_cn for w in ("type a message", "write a message")):
                    compose_left, compose_right, compose_top = int(rc.left), int(rc.right), int(rc.top)
                elif ct == _u.ControlType.ButtonControl and low_cn.startswith("contact info "):
                    header_left = int(rc.left)
                elif ct == _u.ControlType.DataItemControl:
                    raw_data_rows.append((int(rc.left), int(rc.right), int(rc.top), int(rc.bottom), el))

            if header_left is not None and header_left >= win_l + 30:
                pane_x = header_left
            elif compose_left is not None:
                pane_x = max(win_l + 20, compose_left - max(90, int(win_w * 0.09)))
            else:
                pane_x = win_l + int(win_w * 0.43)
            min_row_w = max(160, int(win_w * 0.24))
            min_row_top = win_t + int(win_h * 0.08)
            max_row_bot = (compose_top - 4) if compose_top is not None else (win_b - max(52, int(win_h * 0.06)))
            chat_rows = [
                (t_v, b_v, l_v, r_v, el_v)
                for l_v, r_v, t_v, b_v, el_v in raw_data_rows
                if l_v >= pane_x - 24 and (r_v - l_v) >= min_row_w and t_v >= min_row_top and b_v <= max_row_bot
            ]
            chat_rows.sort(key=lambda x: x[0])
            pane_w = max(160, win_r - pane_x)
            _time_only_re = _dj._re.compile(r"^(?:today|yesterday|\d{1,2}:\d{2}(?:\s*(?:am|pm))?|\d{1,2}/\d{1,2}/\d{2,4})$")
            want_hint_n = max(1, int(fast_hint[2])) if (fast_hint is not None and len(fast_hint) >= 3) else 1
            row_limit = max(14, min(30, want_hint_n + 4)) if want_hint_n > 1 else 14
            recent_rows = chat_rows[-row_limit:]
            iter_rows = list(reversed(recent_rows)) if fast_hint is not None else recent_rows
            matched_hint_count = 0

            for top_v, bot_v, l_v, r_v, row_el in iter_rows:
                row_ctrl = _dj.auto.Control.CreateControlFromElement(row_el)
                is_out = False
                has_media = False
                texts: list[str] = []
                labels: list[str] = []
                inner_rects: list[tuple[int, int, int, int]] = []
                q = [(row_ctrl, 0)]
                while q:
                    c, d = q.pop(0)
                    try:
                        ct_n = c.ControlTypeName
                        nm = (c.Name or "").strip()
                        low_nm = nm.lower()
                        rc_c = c.BoundingRectangle
                    except Exception:
                        continue
                    w_c = (int(rc_c.right) - int(rc_c.left)) if rc_c else 0
                    h_c = (int(rc_c.bottom) - int(rc_c.top)) if rc_c else 0
                    if rc_c and w_c >= 18 and h_c >= 14 and not (w_c >= (r_v - l_v - 18) and ct_n == "DataItemControl"):
                        if not any(x in low_nm for x in ("forward media", "react", "open message options")):
                            inner_rects.append((int(rc_c.left), int(rc_c.top), int(rc_c.right), int(rc_c.bottom)))
                    if ct_n == "ImageControl":
                        if any(k in low_nm for k in ("read", "dblcheck", "check", "delivered", "sent")):
                            is_out = True
                        if w_c >= 55 and h_c >= 55:
                            has_media = True
                    elif ct_n == "ButtonControl" and nm:
                        if any(k in low_nm for k in (" read", " delivered", " sent", " pending")):
                            is_out = True
                        if any(k in low_nm for k in ("open picture", "forward media", "download", "play video", "media")):
                            has_media = True
                        if low_nm not in ("react", "react to message", "open message options"):
                            labels.append(nm)
                    elif ct_n == "GroupControl" and nm:
                        if low_nm == "you:" or low_nm.startswith(("you ", "you\xa0")):
                            is_out = True
                        if low_nm != "you:" and not _time_only_re.match(low_nm) and low_nm not in ("react", "open message options"):
                            labels.append(nm)
                        if rc_c and (compose_right is not None and int(rc_c.right) >= compose_right - 20) and int(rc_c.left) >= pane_x + int(pane_w * 0.28):
                            is_out = True
                    elif ct_n == "TextControl" and nm:
                        if not _time_only_re.match(low_nm) and low_nm not in ("read", "delivered", "sent", "pending", "you", "you:"):
                            texts.append(nm)
                            if _dj._re.search(r"\.(?:pdf|docx?|pptx?|xlsx?|csv|zip|rar|7z|png|jpe?g|mp4|mp3)\b", low_nm):
                                has_media = True
                    if d < 8:
                        try:
                            for ch in c.GetChildren():
                                q.append((ch, d + 1))
                        except Exception:
                            pass

                # Choose tight inner bubble box (prefer inner images/groups/text over outer row width)
                media_rects = [rc for rc in inner_rects if (rc[2] - rc[0]) >= 60 and (rc[3] - rc[1]) >= 45 and rc[0] >= pane_x]
                if media_rects:
                    compact = [rc for rc in media_rects if (rc[2] - rc[0]) < (r_v - l_v - 40)]
                    pick = max(compact, key=lambda rc: (rc[2] - rc[0]) * (rc[3] - rc[1])) if compact else media_rects[0]
                    bx1, by1, bx2, by2 = pick
                elif inner_rects:
                    narrow = [rc for rc in inner_rects if (rc[2] - rc[0]) < (r_v - l_v - 40)] or inner_rects
                    bx1 = min(rc[0] for rc in narrow)
                    by1 = min(rc[1] for rc in narrow)
                    bx2 = max(rc[2] for rc in narrow)
                    by2 = max(rc[3] for rc in narrow)
                else:
                    bx1 = (r_v - min(420, int(pane_w * 0.56))) if is_out else (l_v + 28)
                    bx2 = (r_v - 28) if is_out else (l_v + min(420, int(pane_w * 0.56)))
                    by1, by2 = top_v + 4, bot_v - 4

                if not is_out and bx1 >= pane_x + int(pane_w * 0.30):
                    is_out = True
                combined = " ".join(dict.fromkeys(texts + labels)).strip()
                if combined.lower() in ("", "today", "yesterday"):
                    if not has_media:
                        continue
                bubble_item = {
                    "texts": texts,
                    "labels": labels,
                    "combined": combined,
                    "is_out": is_out,
                    "has_media": has_media,
                    "box": (bx1, max(top_v, by1), bx2, min(bot_v, by2)),
                    "row_box": (l_v, top_v, r_v, bot_v),
                    "cx": (bx1 + bx2) // 2,
                    "cy": (by1 + by2) // 2,
                }
                bubbles.append(bubble_item)
                if fast_hint is not None:
                    q_hint, for_ev_hint = fast_hint[0], fast_hint[1]
                    if (not for_ev_hint or bubble_item["is_out"]) and _select_target_wa_bubble(_dj, [bubble_item], q_hint, for_everyone=for_ev_hint) is not None:
                        matched_hint_count += 1
                        if matched_hint_count >= want_hint_n:
                            bubbles.reverse()
                            return bubbles, pane_x, sw, sh
            if fast_hint is not None:
                bubbles.reverse()
    except Exception:
        pass
    return bubbles, pane_x, sw, sh


def _select_target_wa_bubbles(_dj, bubbles: list[dict], message_query: str = "", for_everyone: bool = True, count: int = 1) -> list[dict]:
    """Pick the newest N matching live message bubbles (skipping deleted placeholders)."""
    if not bubbles:
        return []
    want_n = max(1, min(20, int(count or 1)))
    live_bubbles = [
        b for b in bubbles
        if "you deleted this message" not in b.get("combined", "").lower()
        and "this message was deleted" not in b.get("combined", "").lower()
    ]
    if not live_bubbles:
        return []

    q_raw = " ".join(str(message_query or "").strip().lower().split())
    media_words = {"photo", "pic", "picture", "image", "img", "screenshot", "media", "video", "gif", "sticker", "file", "document", "doc", "pdf", "ppt", "zip", "audio", "voice"}
    noise_words = {
        "the", "my", "that", "this", "last", "latest", "recent", "just", "sent", "send",
        "message", "msg", "messages", "msgs", "whatsapp", "for", "everyone", "me", "delete", "remove", "unsend",
    }
    toks = _dj._re.findall(r"[a-z0-9\u0c00-\u0c7f._-]+", q_raw)
    wants_media = any(t in media_words for t in toks)
    content_toks = [t for t in toks if t not in noise_words and t not in media_words and len(t) >= 2]
    fold_fn = _dj._fold_ascii if hasattr(_dj, "_fold_ascii") else (lambda s: str(s or "").lower())

    # 1. Exact/token content match (newest first, preferring own outgoing when for_everyone)
    if content_toks:
        content_matches = [
            b for b in reversed(live_bubbles)
            if all(t in fold_fn(b.get("combined", "")) for t in content_toks)
        ]
        if content_matches:
            if for_everyone:
                own = [b for b in content_matches if b.get("is_out")]
                if own:
                    return own[:want_n]
            return content_matches[:want_n]

    # 2. Media/photo/file match (WhatsApp photo bubbles often omit original disk filename like 'cave')
    if wants_media:
        media_hits = [b for b in reversed(live_bubbles) if b.get("has_media")]
        if media_hits:
            if for_everyone:
                own_m = [b for b in media_hits if b.get("is_out")]
                if own_m:
                    return own_m[:want_n]
            return media_hits[:want_n]

    # 3. Default / "last message(s)": newest outgoing message(s) if for_everyone, else newest message(s)
    if not content_toks:
        if for_everyone:
            own_all = [b for b in reversed(live_bubbles) if b.get("is_out")]
            if own_all:
                return own_all[:want_n]
        return list(reversed(live_bubbles))[:want_n]
    return []


def _select_target_wa_bubble(_dj, bubbles: list[dict], message_query: str = "", for_everyone: bool = True) -> dict | None:
    """Pick the exact target message bubble (newest matching text/filename/media/last sent message)."""
    hits = _select_target_wa_bubbles(_dj, bubbles, message_query=message_query, for_everyone=for_everyone, count=1)
    return hits[0] if hits else None


def _click_popup_menu_delete(_dj, timeout: float = 1.05, pane_x: int = 0, abort_fn=None) -> tuple[bool, str]:
    """Wait for the message options popup menu to finish its slide animation and click Delete/Unsend."""
    dl = _dj.time.monotonic() + timeout
    t_first_seen: float | None = None
    prev_xy: tuple[int, int] | None = None
    fg_h0 = int(_dj._uia_fg_hwnd() or 0) if hasattr(_dj, "_uia_fg_hwnd") else 0
    is_wv2_host = bool(fg_h0 and _webview2_child_hwnd(fg_h0)[0] != 0)
    while _dj.time.monotonic() < dl:
        if abort_fn is not None and abort_fn():
            return False, "cancelled"
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root = _dj._uia_root("active")
                if root and root.Exists(0, 0):
                    sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
                    # Query MenuItemControl first (~15ms, never truncated by message timestamp Buttons in long chats).
                    cands = list(_wa_uia_find_all_cached(_dj, sr, ("MenuItemControl",), budget=0.10, max_scan=80) or [])
                    if not any(
                        "delete" in cn.lower() or "unsend" in cn.lower()
                        for cn, _, _, _ in cands
                    ):
                        cands.extend(_wa_uia_find_all_cached(_dj, sr, ("ButtonControl", "ListItemControl"), budget=0.10, max_scan=260) or [])
                        # Never scan outer WinUIDesktopWin32WindowClass root via FindAllBuildCache (freezes 6-9s in C++ UIA).
                        if root is not sr and not is_wv2_host:
                            cands.extend(_wa_uia_find_all_cached(_dj, root, ("MenuItemControl", "ButtonControl", "ListItemControl"), budget=0.08, max_scan=100) or [])
                    scored_del = []
                    for cn, ct, cx, cy in cands:
                        cl = " ".join(cn.lower().split())
                        if not cl or any(bad in cl for bad in ("delete chat", "clear chat", "delete group", "delete all", "cancel delete")):
                            continue
                        if cl in ("delete for everyone", "delete for me", "unsend for everyone"):
                            return True, "confirm_already_open"
                        if ct == "ListItemControl" and pane_x and cx < pane_x:
                            continue
                        is_exact = cl in ("delete", "delete message", "unsend", "unsend message")
                        is_pref = (cl.startswith("delete") or cl.startswith("unsend")) and len(cl) <= 20
                        if not (is_exact or is_pref):
                            continue
                        type_rank = 0 if ct == "MenuItemControl" else (1 if ct == "ButtonControl" else 2)
                        scored_del.append((type_rank, 0 if is_exact else 1, cx, cy, cn))
                    if scored_del:
                        scored_del.sort(key=lambda item: (item[0], item[1]))
                        type_rk, _, best_x, best_y, best_cn = scored_del[0]
                        now_m = _dj.time.monotonic()
                        if t_first_seen is None or prev_xy is None or abs(best_x - prev_xy[0]) > 2 or abs(best_y - prev_xy[1]) > 2:
                            t_first_seen = now_m
                            prev_xy = (best_x, best_y)
                        elif (now_m - t_first_seen) >= (0.11 if type_rk == 0 else 0.04):
                            if abort_fn is not None and abort_fn():
                                return False, "cancelled"
                            _dj.pyautogui.moveTo(best_x, best_y, duration=0.012)
                            if abort_fn is not None and abort_fn():
                                return False, "cancelled"
                            _dj.pyautogui.click(best_x, best_y, button="left")
                            _dj.time.sleep(0.06)
                            return True, best_cn
                    else:
                        t_first_seen = None
                        prev_xy = None
        except Exception:
            pass
        _dj.time.sleep(0.03)
    return False, ""


def _confirm_wa_delete_dialog(_dj, for_everyone: bool = True, timeout: float = 1.65, abort_fn=None) -> tuple[bool, str]:
    """Handle WhatsApp Web's Selection Bar ('Cancel delete' / 'Cancel selection' + 'Delete') and confirm the final Delete modal."""
    _sw, sh = _dj.pyautogui.size()
    dl = _dj.time.monotonic() + timeout
    clicked_selection_trash = False

    def _scan_visible_btns() -> tuple[list[tuple[str, str, int, int]], int]:
        bar_min_y = int(sh * 0.72)
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root = _dj._uia_root("active")
                if not root or not root.Exists(0, 0):
                    return [], bar_min_y
                sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
                try:
                    sr_rc = sr.BoundingRectangle or root.BoundingRectangle
                    if sr_rc and (sr_rc.bottom - sr_rc.top) >= 200:
                        bar_min_y = int(sr_rc.bottom) - max(90, int((sr_rc.bottom - sr_rc.top) * 0.28))
                except Exception:
                    pass
                return (_wa_uia_find_all_cached(_dj, sr, ("ButtonControl", "MenuItemControl"), budget=0.12, max_scan=320) or []), bar_min_y
        except Exception:
            return [], bar_min_y

    while _dj.time.monotonic() < dl:
        if abort_fn is not None and abort_fn():
            return False, "cancelled"
        raw_btns, bar_min_y = _scan_visible_btns()
        choices: dict[str, dict] = {}
        has_cancel_modal = False
        has_cancel_sel = False
        trash_btns: list[dict] = []

        for bn, bt, bx, by in raw_btns:
            bl = " ".join(bn.lower().split())
            if not bl or "chat" in bl:
                continue
            if bl in ("cancel delete", "cancel selection"):
                has_cancel_sel = True
                continue
            if bl == "cancel":
                has_cancel_modal = True
                continue
            item = {"name": bn, "type": bt.replace("Control", ""), "cx": bx, "cy": by}
            if "delete for everyone" in bl or "unsend for everyone" in bl:
                choices["everyone"] = item
            elif "delete for me" in bl:
                choices["me"] = item
            else:
                if (bl == "delete" or (bl.startswith("delete ") and "delete for " not in bl and "chat" not in bl)) and bt in ("ButtonControl", "MenuItemControl") and by >= bar_min_y:
                    trash_btns.append(item)
                if bl == "unsend" and "generic" not in choices:
                    choices["generic"] = item
                elif bl in ("delete", "remove", "confirm") and bt in ("ButtonControl", "MenuItemControl") and "generic" not in choices:
                    choices["generic"] = item

        # Only treat bare 'Delete' as modal confirmation when a modal 'Cancel' is ALSO visible (never Selection Bar).
        if not ("everyone" in choices or "me" in choices or (has_cancel_modal and not has_cancel_sel and "generic" in choices)):
            if has_cancel_sel and trash_btns and not clicked_selection_trash:
                tb = trash_btns[-1]
                if abort_fn is not None and abort_fn():
                    return False, "cancelled"
                _dj.pyautogui.moveTo(tb["cx"], tb["cy"], duration=0.012)
                if abort_fn is not None and abort_fn():
                    return False, "cancelled"
                _dj.pyautogui.click(tb["cx"], tb["cy"], button="left")
                clicked_selection_trash = True
                dl = max(dl, _dj.time.monotonic() + 1.0)
                _dj.time.sleep(0.06)
                continue
            _dj.time.sleep(0.03)
            continue

        chosen_key = None
        if for_everyone:
            if "everyone" in choices:
                chosen_key = "everyone"
            elif "generic" in choices and has_cancel_modal and not has_cancel_sel and "me" not in choices:
                chosen_key = "generic"
            elif "me" in choices:
                # Safety guard: refuse silent downgrade when caller asked for Delete for everyone.
                after_btns, _ = _scan_visible_btns()
                for bn, _, bx, by in after_btns:
                    if bn.strip().lower() in ("cancel", "cancel delete", "cancel selection"):
                        _dj.pyautogui.click(bx, by, button="left")
                        _dj.time.sleep(0.04)
                        break
                return False, "scope_unavailable"
        else:
            for k in ("me", "generic", "everyone"):
                if k in choices:
                    chosen_key = k
                    break

        if chosen_key is not None:
            btn = choices[chosen_key]
            btn_low = " ".join(str(btn.get("name") or "").lower().split())
            if abort_fn is not None and abort_fn():
                return False, "cancelled"
            _dj.pyautogui.moveTo(btn["cx"], btn["cy"], duration=0.012)
            if abort_fn is not None and abort_fn():
                return False, "cancelled"
            _dj.pyautogui.click(btn["cx"], btn["cy"], button="left")
            # Confirm dialog closes cleanly before claiming ok=True
            dl_close = _dj.time.monotonic() + 0.45
            still_open = False
            while _dj.time.monotonic() < dl_close:
                if abort_fn is not None and abort_fn():
                    return False, "cancelled"
                _dj.time.sleep(0.04)
                after, _ = _scan_visible_btns()
                still_open = any(
                    (al := " ".join(an.lower().split())) in ("delete for everyone", "delete for me", "unsend for everyone")
                    or (bool(btn_low) and al == btn_low)
                    for an, _, _, _ in after
                )
                if not still_open:
                    break
            if still_open:
                return False, "dialog_still_open"
            mode_lbl = {
                "everyone": "delete_for_everyone",
                "me": "delete_for_me",
                "generic": "delete_confirmed",
            }[chosen_key]
            return True, mode_lbl
        _dj.time.sleep(0.03)

    # Clean up stuck Selection Mode if dialog never appeared
    after_btns, _ = _scan_visible_btns()
    print(f"[DEL] confirm_miss clicked_trash={clicked_selection_trash} seen={[(b[0][:24], b[1].replace('Control',''), b[3]) for b in after_btns[:18]]}", flush=True)
    if clicked_selection_trash:
        for bn, _, bx, by in after_btns:
            if bn.strip().lower() in ("cancel", "cancel delete", "cancel selection"):
                _dj.pyautogui.click(bx, by, button="left")
                _dj.time.sleep(0.04)
                break
    return False, ""


def _try_wa_select_messages_multi(_dj, targets: list[dict], pane_x: int, abort_fn=None) -> tuple[int, list[dict], str]:
    """Batch multi-select in WhatsApp: Header 'Menu' -> 'Select messages' -> check all target row CheckBoxes -> Selection Bar."""
    valid_targets = [t for t in (targets or []) if t.get("row_box")]
    if not valid_targets:
        return 0, [], ""
    hdr_max_y = 260
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            root = _dj._uia_root("active")
            if not root or not root.Exists(0, 0):
                return 0, [], ""
            sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
            try:
                sr_rc = sr.BoundingRectangle or root.BoundingRectangle
                if sr_rc and (sr_rc.bottom - sr_rc.top) >= 200:
                    hdr_max_y = int(sr_rc.top) + max(130, int((sr_rc.bottom - sr_rc.top) * 0.24))
            except Exception:
                pass
            btns = _wa_uia_find_all_cached(_dj, sr, ("ButtonControl",), budget=0.14, max_scan=260) or []
            hdr_menus = [
                b for b in btns
                if b[0].strip().lower() in ("menu", "more options")
                and b[2] >= pane_x - 20
                and b[3] <= hdr_max_y
            ]
            if not hdr_menus:
                return 0, [], ""
            hm = max(hdr_menus, key=lambda b: b[2])
    except Exception:
        return 0, [], ""

    if abort_fn is not None and abort_fn():
        return 0, [], "cancelled"
    _dj.pyautogui.moveTo(hm[2], hm[3], duration=0.012)
    _dj.pyautogui.click(hm[2], hm[3], button="left")

    sm_hit = None
    dl_sm = _dj.time.monotonic() + 0.70
    while _dj.time.monotonic() < dl_sm and sm_hit is None:
        if abort_fn is not None and abort_fn():
            return 0, [], "cancelled"
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root = _dj._uia_root("active")
                if root and root.Exists(0, 0):
                    sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
                    mi = _wa_uia_find_all_cached(_dj, sr, ("MenuItemControl", "ButtonControl"), budget=0.12, max_scan=100) or []
                    for mn, _mt, mx, my in mi:
                        if mn.strip().lower() == "select messages":
                            sm_hit = (mx, my)
                            break
        except Exception:
            pass
        if sm_hit is None:
            _dj.time.sleep(0.03)
    if sm_hit is None:
        _dj.pyautogui.press("escape")
        _dj.time.sleep(0.04)
        return 0, [], ""

    if abort_fn is not None and abort_fn():
        return 0, [], "cancelled"
    _dj.pyautogui.moveTo(sm_hit[0], sm_hit[1], duration=0.012)
    _dj.pyautogui.click(sm_hit[0], sm_hit[1], button="left")

    cbs: list[tuple] = []
    dl_cb = _dj.time.monotonic() + 0.85
    while _dj.time.monotonic() < dl_cb and not cbs:
        if abort_fn is not None and abort_fn():
            return 0, [], "cancelled"
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root = _dj._uia_root("active")
                if root and root.Exists(0, 0):
                    sr = (_dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None) or root
                    raw_cbs = _wa_uia_find_all_cached(_dj, sr, ("CheckBoxControl",), budget=0.14, max_scan=160, include_unnamed=True) or []
                    cbs = [cb for cb in raw_cbs if cb[2] >= pane_x - 30]
                    if cbs:
                        break
        except Exception:
            pass
        _dj.time.sleep(0.03)

    used_xy: set[tuple[int, int]] = set()
    selected: list[dict] = []
    for tgt in valid_targets:
        if abort_fn is not None and abort_fn():
            return len(selected), selected, "cancelled"
        row_top, row_bot = tgt["row_box"][1], tgt["row_box"][3]
        row_cy = (row_top + row_bot) // 2
        avail = [cb for cb in cbs if (cb[2], cb[3]) not in used_xy]
        in_band = [cb for cb in avail if (row_top - 10) <= cb[3] <= (row_bot + 10)]
        if not in_band:
            in_band = [cb for cb in avail if abs(cb[3] - row_cy) <= 45]
        if not in_band:
            continue
        cb_hit = min(in_band, key=lambda cb: abs(cb[3] - row_cy))
        used_xy.add((cb_hit[2], cb_hit[3]))
        _dj.pyautogui.moveTo(cb_hit[2], cb_hit[3], duration=0.012)
        _dj.pyautogui.click(cb_hit[2], cb_hit[3], button="left")
        selected.append(tgt)
        _dj.time.sleep(0.035)

    if not selected:
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                r_ex = _dj._uia_root("active")
                sr_ex = ((_dj._browser_document_root(r_ex) if hasattr(_dj, "_browser_document_root") else None) or r_ex) if (r_ex and r_ex.Exists(0, 0)) else None
                if sr_ex is not None:
                    for bn, _bt, bx, by in (_wa_uia_find_all_cached(_dj, sr_ex, ("ButtonControl",), budget=0.10, max_scan=260) or []):
                        if bn.strip().lower() in ("cancel selection", "cancel delete"):
                            _dj.pyautogui.click(bx, by, button="left")
                            _dj.time.sleep(0.04)
                            break
        except Exception:
            pass
        return 0, [], ""

    _dj.time.sleep(0.06)
    return len(selected), selected, "select_messages_checkbox"


def _try_wa_select_messages_delete(_dj, target: dict, pane_x: int, abort_fn=None) -> tuple[bool, str]:
    """Hover-free WhatsApp fallback: Header 'Menu' -> 'Select messages' -> target row CheckBox -> Selection Bar 'Delete'."""
    cnt, _sel, lbl = _try_wa_select_messages_multi(_dj, [target], pane_x, abort_fn=abort_fn)
    if lbl == "cancelled":
        return False, "cancelled"
    return (cnt >= 1), (lbl if cnt >= 1 else "")


def _inspect_wa_message_bubbles_fast(
    _dj,
    message_query: str = "",
    for_everyone: bool = True,
    scope: str = "active",
) -> tuple[dict | None, int, bool]:
    """Compat wrapper returning (target_dict_or_None, pane_x, scan_available) via _inspect_wa_message_bubbles."""
    global _WA_FAST_QUERY_HINT
    _WA_FAST_QUERY_HINT = (message_query, for_everyone)
    try:
        bubbles, pane_x, _sw, _sh = _inspect_wa_message_bubbles(_dj, scope=scope)
    finally:
        _WA_FAST_QUERY_HINT = None
    if not bubbles:
        return None, pane_x, False
    picked = _select_target_wa_bubble(_dj, bubbles, message_query=message_query, for_everyone=for_everyone)
    if picked is None:
        return None, pane_x, True
    picked = dict(picked)
    picked["text"] = picked.get("combined") or ("media/photo message" if picked.get("has_media") else "message")
    picked["norm"] = _dj._norm_msg(picked["text"]) if hasattr(_dj, "_norm_msg") else picked["text"].lower()
    picked["source"] = "fast_uia"
    return picked, pane_x, True


def _find_chat_bubble_candidates(_dj, message: str, sw: int, sh: int, scope: str = "me") -> list[dict]:
    """Find visible chat message bubbles inside the right-hand message thread pane (excluding sidebar/header/composer)."""
    raw_query = (message or "").strip()
    want_last = (not raw_query) or raw_query.lower() in ("last", "latest", "recent", "previous", "last message", "that message")
    needle = _dj._norm_msg(raw_query) if not want_last else ""
    min_x = int(sw * 0.30)
    min_y = int(sh * 0.14)
    max_y = int(sh * 0.86)
    noise_re = _dj._re.compile(
        r"^(?:type a message|write a message|search.*|chats?|calls?|updates?|status|channels?|communities|"
        r"today|yesterday|forwarded|edited|you deleted this message|this message was deleted|"
        r"channel watermark|forward media|react|reply|voice message|open|save as\.{0,3}|read more|"
        r"quoted message|checkbox.*|resize the chat list panel|cancel selection|cancel delete|copy|star|forward|"
        r"use whatsapp.*|end-to-end encrypted.*|download.*|\d{1,2}:\d{2}(?:\s*[ap]m)?)$",
        _dj._re.IGNORECASE,
    )
    status_re = _dj._re.compile(r"\b(?:read|delivered|sent)\b", _dj._re.IGNORECASE)

    items: list[dict] = []
    try:
        for e in _dj._collect_ui_elements("active", max_depth=24, max_items=200):
            txt = " ".join(str(e.get("name") or "").split())
            cx, cy = int(e.get("cx") or 0), int(e.get("cy") or 0)
            if not txt or len(txt) > 260 or cx < min_x or not (min_y <= cy <= max_y):
                continue
            if e.get("type") in ("Edit", "ScrollBar"):
                continue
            if noise_re.match(txt):
                continue
            items.append({"text": txt, "norm": _dj._norm_msg(txt), "cx": cx, "cy": cy, "source": "uia"})
    except Exception:
        pass

    if not items or (needle and not any(needle in it["norm"] for it in items)):
        try:
            for ln in _dj._ocr_extract_lines(timeout=2.0):
                txt = " ".join(str(ln.get("t") or "").split())
                cx, cy = int(ln.get("cx") or 0), int(ln.get("cy") or 0)
                if not txt or len(txt) > 260 or cx < min_x or not (min_y <= cy <= max_y):
                    continue
                if noise_re.match(txt):
                    continue
                items.append({"text": txt, "norm": _dj._norm_msg(txt), "cx": cx, "cy": cy, "source": "ocr"})
        except Exception:
            pass

    if not items:
        return []
    # Deduplicate overlapping UIA + OCR entries sitting at nearly the same bubble location.
    items.sort(key=lambda d: (0 if d["source"] == "uia" else 1, -d["cy"]))
    dedup: list[dict] = []
    for it in items:
        if any(abs(it["cy"] - ex["cy"]) <= 22 and it["norm"] == ex["norm"] for ex in dedup):
            continue
        dedup.append(it)

    if want_last:
        outgoing = [d for d in dedup if d["cx"] >= int(sw * 0.50)] if scope == "everyone" else []
        pool = outgoing or dedup
        status_pool = [d for d in pool if status_re.search(d["text"]) and len(d["text"]) <= 30]
        return sorted(status_pool or pool, key=lambda d: d["cy"], reverse=True)

    exact = [d for d in dedup if d["norm"] == needle]
    if exact:
        return sorted(exact, key=lambda d: d["cy"], reverse=True)
    partial = [d for d in dedup if needle in d["norm"] or (len(d["norm"]) >= 4 and d["norm"] in needle)]
    return sorted(partial, key=lambda d: d["cy"], reverse=True)


def _find_menu_or_dialog_item(_dj, labels: tuple[str, ...], exact_only: bool = False, use_ocr: bool = True, max_y: int | None = None) -> dict | None:
    """Locate a context-menu entry or dialog button by label (UIA MenuItem/Button first, optional OCR fallback)."""
    want = [lbl.lower() for lbl in labels]
    candidates: list[dict] = []
    # Prefer targeted query lookup first so long chat threads never truncate menu/dialog items at max_items.
    seen_xy: set[tuple[int, int]] = set()
    raw_items: list[dict] = []
    for q in want:
        try:
            for e in _dj._collect_ui_elements("active", max_depth=24, max_items=40, query=q):
                key = (int(e.get("cx") or 0), int(e.get("cy") or 0))
                if key not in seen_xy:
                    seen_xy.add(key)
                    raw_items.append(e)
        except Exception:
            pass
    if not raw_items:
        try:
            raw_items = _dj._collect_ui_elements("active", max_depth=24, max_items=180)
        except Exception:
            raw_items = []
    for e in raw_items:
        txt = " ".join(str(e.get("name") or "").split())
        if not txt or len(txt) > 56:
            continue
        cy_e = int(e.get("cy") or 0)
        if max_y is not None and cy_e > max_y:
            continue
        etype = str(e.get("type") or "")
        if etype in ("Edit", "Document", "DataItem"):
            continue
        low = txt.lower().strip(" .…")
        type_rank = 0 if etype in ("MenuItem", "Button") else (1 if etype in ("ListItem", "Hyperlink") else 2)
        for idx, w in enumerate(want):
            if low == w or (not exact_only and w in low):
                candidates.append({"name": txt, "type": etype, "cx": int(e["cx"]), "cy": cy_e, "rank": (0 if low == w else 1, type_rank, idx)})
                break
    if candidates:
        candidates.sort(key=lambda d: d["rank"])
        return candidates[0]
    if not use_ocr:
        return None
    try:
        _, sh_ocr = _dj.pyautogui.size()
        min_ocr_y = int(sh_ocr * 0.11)  # Never click Jarvis's own floating caption bubble near the top edge.
        for ln in _dj._ocr_extract_lines(timeout=1.6):
            txt = " ".join(str(ln.get("t") or "").split())
            if not txt or len(txt) > 28:
                continue
            cy_l = int(ln.get("cy") or 0)
            if cy_l < min_ocr_y:
                continue
            if max_y is not None and cy_l > max_y:
                continue
            low = txt.lower().strip(" .…")
            for idx, w in enumerate(want):
                # Never treat a full sentence containing the word as a menu button/option.
                if low == w or (not exact_only and w in low and len(low) <= len(w) + 8):
                    candidates.append({"name": txt, "type": "OCR", "cx": int(ln["cx"]), "cy": cy_l, "rank": (0 if low == w else 1, 3, idx)})
                    break
    except Exception:
        pass
    if candidates:
        candidates.sort(key=lambda d: d["rank"])
        return candidates[0]
    return None


def _delete_chat_message_fast(_dj, 
    message: str = "last",
    scope: str = "me",
    contact: str = "",
    app: str = "whatsapp",
    count: int = 1,
) -> tuple[dict, str | None]:
    """Delete one or multiple messages in WhatsApp/chat apps via single-pass multi-select or fast right-click/hover menu."""
    global _WA_FAST_QUERY_HINT
    app_name = (app or "whatsapp").strip()
    want_scope = "everyone" if "every" in str(scope or "").lower() or "unsend" in str(scope or "").lower() else "me"
    try:
        want_count = max(1, min(20, int(count or 1)))
    except (TypeError, ValueError):
        want_count = 1
    sw, sh = _dj.pyautogui.size()

    def _fail(payload: dict) -> tuple[dict, str | None]:
        payload.setdefault("ok", False)
        payload["active_window"] = _dj._active_window_title()
        try:
            return payload, _dj.capture_screen_jpeg_b64(max_dim=1024, quality=65, grid=True, som=False)
        except Exception:
            return payload, None

    win = _dj._find_desktop_app_window(app_name)
    if win is None:
        matches = _dj._matching_windows(app_name, exclude_browsers=False)
        win = matches[0] if matches else None
    if win is None and app_name.lower() == "whatsapp" and hasattr(_dj, "cdp") and _dj.cdp.is_connected(timeout=0.15):
        hit_wa = _dj.cdp.focus_tab(url="https://web.whatsapp.com", query="WhatsApp")
        if hit_wa.get("ok") and hit_wa.get("focused_existing"):
            matches = _dj._matching_windows(app_name, exclude_browsers=False)
            win = matches[0] if matches else _dj._find_app_window("google chrome", exclude_browsers=False)
    if win is None and contact.strip():
        open_res, _ = _send_chat_message_fast(_dj, contact=contact.strip(), message="", app=app_name, send=False, open_only=True)
        if not (isinstance(open_res, dict) and open_res.get("ok")):
            return _fail({"error": (open_res or {}).get("error") or f"'{app_name}' window is not open. Open the chat first."})
        win = _dj._find_desktop_app_window(app_name) or (next(iter(_dj._matching_windows(app_name, exclude_browsers=False)), None))
    if win is None:
        return _fail({"error": f"'{app_name}' window is not open. Open the chat first."})
    t0 = _dj.time.monotonic()
    start_kseq = int(getattr(_dj, "_KILL_SEQ", 0))
    _dj._activate_window(win)
    if str(getattr(win, "title", "") or "") not in str(_dj._active_window_title() or ""):
        _dj.time.sleep(0.06)

    if contact.strip():
        hdr_ok, hdr_text = _dj._verify_chat_header_matches(contact.strip(), sw, sh)
        if not hdr_ok:
            # Automatically open/switch to contact's chat (matches friend's _ensure_whatsapp_ready_and_chat)
            # and re-verify strictly before deleting anything!
            open_res, _ = _send_chat_message_fast(_dj, contact=contact.strip(), message="", app=app_name, send=False, open_only=True)
            if isinstance(open_res, dict) and open_res.get("ok"):
                win = _dj._find_desktop_app_window(app_name) or next(iter(_dj._matching_windows(app_name, exclude_browsers=False)), win)
                hdr_ok, hdr_text = _dj._verify_chat_header_matches(contact.strip(), sw, sh)
        if not hdr_ok:
            return _fail({
                "header_mismatch": True,
                "error": f"Refused to delete: active chat header did not verify as '{contact}' (seen: '{hdr_text}').",
            })

    def _exit_selection_safely():
        # Prefer clicking 'Cancel delete' / 'Cancel selection' over Escape because bare Escape closes the active chat in WhatsApp Desktop.
        cs = _dj._find_menu_or_dialog_item(("cancel delete", "cancel selection", "clear selection", "exit selection"), exact_only=True)
        if cs is not None:
            _dj.pyautogui.click(cs["cx"], cs["cy"], button="left")
        else:
            _dj.pyautogui.press("escape")

    def _aborted() -> bool:
        return bool(
            getattr(_dj, "_KILL_SEQ", 0) != start_kseq
            or (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())
            or _dj.APP_EXIT.is_set()
        )

    def _safe_click(px: int, py: int, button: str = "left") -> bool:
        if _aborted():
            return False
        _dj.pyautogui.moveTo(int(px), int(py), duration=0.012)
        if _aborted():
            return False
        _dj.pyautogui.click(int(px), int(py), button=button)
        return True

    def _win_bounds() -> tuple[int, int, int, int]:
        try:
            wl = int(getattr(win, "left", 0) or 0)
            wt = int(getattr(win, "top", 0) or 0)
            ww = int(getattr(win, "width", 0) or 0)
            wh = int(getattr(win, "height", 0) or 0)
            if ww >= 200 and wh >= 200:
                return wl, wt, wl + ww, wt + wh
        except Exception:
            pass
        return 0, 0, sw, sh

    def _is_cancel_sel_label(nm: str) -> bool:
        low = " ".join(str(nm or "").split()).lower()
        return any(k in low for k in ("cancel selection", "cancel delete", "clear selection", "exit selection"))

    def _is_dustbin_label(nm: str) -> bool:
        low = " ".join(str(nm or "").split()).lower()
        if not low or "delete for " in low or "cancel" in low or "chat" in low:
            return False
        if low in ("delete", "trash", "remove", "delete message", "delete messages", "delete selected"):
            return True
        return low.startswith(("delete ", "trash ", "remove "))

    def _pick_rightmost_dustbin(cands: list[dict], wl: int, wr: int, bar_min_y: int) -> dict | None:
        hits = []
        for e in cands:
            nm = str(e.get("name") or "")
            et = str(e.get("type") or "").replace("Control", "")
            bx = int(e.get("cx") or 0)
            by = int(e.get("cy") or 0)
            if (
                et in ("Button", "MenuItem", "Hyperlink", "")
                and by >= bar_min_y
                and wl <= bx <= wr
                and _is_dustbin_label(nm)
            ):
                hits.append({"name": nm, "cx": bx, "cy": by})
        if not hits:
            return None
        # Match friend's trash_btns[-1]: pick rightmost dustbin inside the window's selection bar.
        hits.sort(key=lambda item: (item["cx"], item["cy"]))
        return hits[-1]

    def _fast_uia_scan(type_names: tuple[str, ...], budget: float = 0.08, max_scan: int = 80) -> tuple[list[tuple], int, int, int] | None:
        """Single-IPC cached C++ UIA scan scoped to document root (~15ms; never scans outer WV2 root)."""
        if not all(hasattr(_dj, fn) for fn in ("_uia_root", "_uia_find_all_cached", "auto")):
            return None
        wl, wt, wr, wb = _win_bounds()
        try:
            with _dj.auto.UIAutomationInitializerInThread():
                root_d = _dj._uia_root("active")
                if not root_d or not root_d.Exists(0, 0):
                    return None
                sr_d = _dj._browser_document_root(root_d) if hasattr(_dj, "_browser_document_root") else None
                sr_d = sr_d or root_d
                try:
                    sr_rc = sr_d.BoundingRectangle or root_d.BoundingRectangle
                    if sr_rc and (sr_rc.bottom - sr_rc.top) >= 200:
                        wl, wt, wr, wb = int(sr_rc.left), int(sr_rc.top), int(sr_rc.right), int(sr_rc.bottom)
                except Exception:
                    pass
                rows = _dj._uia_find_all_cached(sr_d, type_names, budget=budget, max_scan=max_scan)
                if not isinstance(rows, list):
                    return None
                return rows, wl, wt, wb
        except Exception:
            return None

    def _fast_find_menu_delete(timeout_s: float = 0.65, settle_s: float = 0.08) -> dict | None:
        """Fast ~15ms MenuItemControl-first popup lookup, widening to Button/ListItem like friend's scanner."""
        dl_m = _dj.time.monotonic() + timeout_s
        first_seen: float | None = None
        prev_xy: tuple[int, int] | None = None
        while not _aborted():
            pack = _fast_uia_scan(("MenuItemControl",), budget=0.08, max_scan=80)
            if pack is None:
                return None
            rows, _wl, _wt, _wb = pack
            if not any(
                "delete" in str(cn or "").lower() or "unsend" in str(cn or "").lower()
                for cn, _, _, _ in rows
            ):
                extra = _fast_uia_scan(("ButtonControl", "ListItemControl"), budget=0.09, max_scan=260)
                if extra is not None:
                    rows = list(rows) + list(extra[0])
            scored = []
            for cn, ct, cx, cy in rows:
                cl = " ".join(str(cn or "").lower().split())
                if not cl or any(bad in cl for bad in ("delete chat", "clear chat", "delete group", "delete all", "cancel delete")):
                    continue
                if cl in ("delete for everyone", "delete for me", "unsend for everyone"):
                    continue
                is_exact = cl in ("delete", "delete message", "unsend", "unsend message")
                is_pref = (cl.startswith("delete") or cl.startswith("unsend")) and len(cl) <= 20 and "delete for " not in cl
                if is_exact or is_pref:
                    ct_low = str(ct or "")
                    tr = 0 if "MenuItem" in ct_low else (1 if "Button" in ct_low else 2)
                    scored.append((tr, 0 if is_exact else 1, int(cx), int(cy), str(cn), ct_low.replace("Control", "") or "MenuItem"))
            if scored:
                scored.sort(key=lambda it: (it[0], it[1]))
                tr, _, bx, by, bn, bt = scored[0]
                eff_settle = settle_s if tr == 0 else min(settle_s, 0.04)
                if eff_settle <= 0.0:
                    return {"name": bn, "cx": bx, "cy": by, "type": bt}
                now_m = _dj.time.monotonic()
                if first_seen is None or prev_xy is None or abs(bx - prev_xy[0]) > 2 or abs(by - prev_xy[1]) > 2:
                    first_seen = now_m
                    prev_xy = (bx, by)
                elif (now_m - first_seen) >= eff_settle:
                    return {"name": bn, "cx": bx, "cy": by, "type": bt}
            else:
                first_seen = None
                prev_xy = None
            if _dj.time.monotonic() >= dl_m:
                break
            _dj.time.sleep(0.025)
        return None

    def _fast_scan_confirm_and_dustbin() -> tuple[dict | None, dict | None]:
        """One cached UIA call returning (confirm_btn, dustbin_btn) together (~20-35ms)."""
        pack = _fast_uia_scan(("ButtonControl", "MenuItemControl"), budget=0.10, max_scan=360)
        if pack is None:
            return None, None
        rows, wl, wt, wb = pack
        wr_est = _win_bounds()[2]
        win_h = max(200, wb - wt)
        bar_min_y = wb - max(110, int(win_h * 0.28))
        dlg_max_y = int(wt + win_h * 0.84)
        has_sel = False
        has_cancel_modal = False
        c_hit: dict | None = None
        g_hit: dict | None = None
        parsed_btns = []
        for bn, bt, bx, by in rows:
            bl = " ".join(str(bn or "").lower().split())
            if not bl or "chat" in bl:
                continue
            bx_i, by_i = int(bx), int(by)
            if _is_cancel_sel_label(bl) and by_i >= bar_min_y:
                has_sel = True
                continue
            if bl == "cancel" and by_i <= dlg_max_y:
                has_cancel_modal = True
                continue
            parsed_btns.append({"name": str(bn), "type": str(bt), "cx": bx_i, "cy": by_i})
            if by_i <= dlg_max_y:
                if any(lbl in bl for lbl in confirm_labels):
                    c_hit = {"name": str(bn), "cx": bx_i, "cy": by_i, "type": str(bt).replace("Control", "")}
                elif bl in ("delete", "remove") and g_hit is None:
                    g_hit = {"name": str(bn), "cx": bx_i, "cy": by_i, "type": str(bt).replace("Control", "")}
        if c_hit is not None:
            return c_hit, None
        if has_cancel_modal and not has_sel and want_scope != "everyone" and g_hit is not None:
            return g_hit, None
        if has_sel:
            return None, _pick_rightmost_dustbin(parsed_btns, wl, wr_est, bar_min_y)
        return None, None

    def _find_multiselect_dustbin() -> dict | None:
        wl, wt, wr, wb = _win_bounds()
        win_h = max(200, wb - wt)
        # Window-relative bottom 28% (matches friend's bar_min_y; works on resized/left-half/DPI-scaled windows).
        bar_min_y = wb - max(110, int(win_h * 0.28))

        # 1. Fast single-pass direct UIA scan FIRST (~15-35ms, matches friend's _confirm_wa_delete_dialog).
        pack = _fast_uia_scan(("ButtonControl", "MenuItemControl"), budget=0.12, max_scan=360)
        if pack is not None:
            rows, p_wl, p_wt, p_wb = pack
            p_bar_min_y = p_wb - max(110, int(max(200, p_wb - p_wt) * 0.28))
            has_sel = any(
                int(by) >= p_bar_min_y and p_wl <= int(bx) <= wr and _is_cancel_sel_label(bn)
                for bn, _bt, bx, by in rows
            )
            if has_sel:
                parsed = [{"name": bn, "type": bt, "cx": bx, "cy": by} for bn, bt, bx, by in rows]
                picked = _pick_rightmost_dustbin(parsed, p_wl, wr, p_bar_min_y)
                if picked is not None:
                    return picked

        # 2. Higher-limit targeted UIA queries (fallback + unit-test mocks).
        try:
            cancel_hits = _dj._collect_ui_elements("active", max_depth=24, max_items=120, query="cancel")
            has_sel_bar = any(
                int(e.get("cy") or 0) >= bar_min_y
                and wl <= int(e.get("cx") or 0) <= wr
                and _is_cancel_sel_label(e.get("name"))
                for e in cancel_hits
            )
            if has_sel_bar:
                del_hits = _dj._collect_ui_elements("active", max_depth=24, max_items=120, query="delete")
                picked = _pick_rightmost_dustbin(del_hits, wl, wr, bar_min_y)
                if picked is not None:
                    return picked
        except Exception:
            pass

        # 3. Fallback: reuse confirmation-popup detector with window-relative bounds (no screen-half restriction).
        try:
            pop = _dj._detect_open_confirmation_popup()
            prompt_low = str((pop or {}).get("prompt") or "").lower()
            if pop and any(k in prompt_low for k in ("cancel selection", "cancel delete", "clear selection", "exit selection")):
                btns = []
                for b in pop.get("buttons") or []:
                    bx = int(round(float(b.get("x") or 0) / 1000.0 * max(1, sw - 1)))
                    by = int(round(float(b.get("y") or 0) / 1000.0 * max(1, sh - 1)))
                    btns.append({"name": b.get("name") or "", "type": "Button", "cx": bx, "cy": by})
                picked = _pick_rightmost_dustbin(btns, wl, wr, bar_min_y)
                if picked is not None:
                    return picked
        except Exception:
            pass
        return None

    def _try_select_messages_fallback(tgt: dict, pane_x: int) -> bool:
        """Universal hover-free fallback: Header 'Menu' -> 'Select messages' -> row CheckBoxControl -> Selection Bar."""
        rb = tgt.get("row_box")
        if not rb or _aborted():
            return False
        row_top, row_bot = int(rb[1]), int(rb[3])
        row_cy = (row_top + row_bot) // 2
        pack = _fast_uia_scan(("ButtonControl",), budget=0.12, max_scan=260)
        if pack is None:
            return False
        btns, _wl_s, wt_s, wb_s = pack
        hdr_max_y = wt_s + max(130, int(max(200, wb_s - wt_s) * 0.24))
        hdr_menus = [
            b for b in btns
            if str(b[0] or "").strip().lower() in ("menu", "more options")
            and int(b[2]) >= pane_x - 20 and int(b[3]) <= hdr_max_y
        ]
        if not hdr_menus:
            return False
        hm = max(hdr_menus, key=lambda b: int(b[2]))
        if not _safe_click(int(hm[2]), int(hm[3]), button="left"):
            return False
        sm_hit = None
        dl_sm = _dj.time.monotonic() + 0.70
        while _dj.time.monotonic() < dl_sm and sm_hit is None and not _aborted():
            mp = _fast_uia_scan(("MenuItemControl", "ButtonControl"), budget=0.10, max_scan=100)
            if mp is not None:
                for mn, _mt, mx, my in mp[0]:
                    if str(mn or "").strip().lower() == "select messages":
                        sm_hit = (int(mx), int(my))
                        break
            if sm_hit is None:
                _dj.time.sleep(0.03)
        if sm_hit is None:
            _dj.pyautogui.press("escape")
            return False
        if not _safe_click(sm_hit[0], sm_hit[1], button="left"):
            return False
        cb_hit = None
        dl_cb = _dj.time.monotonic() + 0.85
        while _dj.time.monotonic() < dl_cb and cb_hit is None and not _aborted():
            try:
                if all(hasattr(_dj, fn) for fn in ("_uia_root", "_uia_find_all_cached", "auto")):
                    with _dj.auto.UIAutomationInitializerInThread():
                        r_cb = _dj._uia_root("active")
                        sr_cb = (_dj._browser_document_root(r_cb) or r_cb) if (r_cb and r_cb.Exists(0, 0) and hasattr(_dj, "_browser_document_root")) else r_cb
                        if sr_cb is not None:
                            cbs = _dj._uia_find_all_cached(sr_cb, ("CheckBoxControl",), budget=0.12, max_scan=120, include_unnamed=True) or []
                            in_band = [cb for cb in cbs if int(cb[2]) >= pane_x - 30 and (row_top - 10) <= int(cb[3]) <= (row_bot + 10)]
                            if not in_band:
                                in_band = [cb for cb in cbs if int(cb[2]) >= pane_x - 30 and abs(int(cb[3]) - row_cy) <= 45]
                            if in_band:
                                cb_hit = min(in_band, key=lambda cb: abs(int(cb[3]) - row_cy))
                                break
            except Exception:
                pass
            _dj.time.sleep(0.03)
        if cb_hit is None:
            _exit_selection_safely()
            return False
        if not _safe_click(int(cb_hit[2]), int(cb_hit[3]), button="left"):
            return False
        _dj.time.sleep(0.06)
        return True

    def _wait_settled_hover_options(box: tuple[int, int, int, int], pane_x: int) -> dict | None:
        bx1, by1, bx2, by2 = box
        hx, hy = (bx1 + bx2) // 2, (by1 + by2) // 2
        alt_hx, alt_hy = max(bx1 + 14, bx2 - 26), min(by2 - 12, by1 + 20)
        nudge_x = max(pane_x + 20, bx1 - 36)
        for idx_h, (px_h, py_h) in enumerate(((hx, hy), (nudge_x, hy), (alt_hx, alt_hy))):
            if _aborted():
                return None
            if idx_h == 1:
                _dj.pyautogui.moveTo(int(px_h), int(py_h), duration=0.01)
                _dj.time.sleep(0.03)
                continue
            _dj.pyautogui.moveTo(int(px_h), int(py_h), duration=0.015)
            dl_h = _dj.time.monotonic() + 0.34
            t_seen_h: float | None = None
            prev_xy_h: tuple[int, int] | None = None
            while _dj.time.monotonic() < dl_h and not _aborted():
                pk = _fast_uia_scan(("ButtonControl", "MenuItemControl"), budget=0.09, max_scan=320)
                cand = None
                if pk is not None:
                    near = []
                    for bn_o, bt_o, bx_o, by_o in pk[0]:
                        bl_o = " ".join(str(bn_o or "").lower().split())
                        if bl_o in ("open message options", "message options", "more options") or "open message options" in bl_o:
                            if int(bx_o) >= pane_x - 20 and (by1 - 36) <= int(by_o) <= (by2 + 36):
                                near.append({"name": str(bn_o), "cx": int(bx_o), "cy": int(by_o)})
                    if near:
                        near.sort(key=lambda o: abs(o["cy"] - hy))
                        cand = near[0]
                if cand is not None:
                    now_h = _dj.time.monotonic()
                    cur_xy_h = (cand["cx"], cand["cy"])
                    if t_seen_h is None:
                        t_seen_h, prev_xy_h = now_h, cur_xy_h
                    elif (now_h - t_seen_h) >= 0.08 and prev_xy_h == cur_xy_h:
                        return cand
                    else:
                        prev_xy_h = cur_xy_h
                _dj.time.sleep(0.025)
        return None

    in_browser_wa = _is_browser_title(getattr(win, "title", ""))
    clicked_dustbin = False
    target = {"text": message or "selected message"}
    pane_x_est = int(sw * 0.43)
    via_select_messages = False

    # Fast path: if WhatsApp is ALREADY in multi-select mode ('Cancel selection' + bottom dustbin),
    # go straight to clicking the dustbin for single-message deletes, or exit selection mode cleanly for sequential count > 1.
    existing_dustbin = _find_multiselect_dustbin()
    if existing_dustbin is not None and want_count == 1:
        print(f"[DEL] already in multi-select; clicking dustbin {existing_dustbin}", flush=True)
        _safe_click(existing_dustbin["cx"], existing_dustbin["cy"])
        clicked_dustbin = True
        _dj.time.sleep(0.06)
    else:
        if existing_dustbin is not None and want_count > 1:
            print("[DEL] exiting stale multi-select mode before sequential deletes", flush=True)
            _exit_selection_safely()
            _dj.time.sleep(0.08)

        for_everyone = (want_scope == "everyone")
        is_wa_win = "whatsapp" in str(getattr(win, "title", "") or "").lower()

        def _delete_one_fast_target(tgt_item: dict, pane_px: int, *, allow_select_messages: bool = True) -> tuple[dict, str | None]:
            # Exact execution flow ported from Downloads/Jarvis/jarvis_monitors.py:_delete_chat_message_fast
            bx1, by1, bx2, by2 = tgt_item["box"]
            hx, hy = tgt_item["cx"], tgt_item["cy"]
            alt_hx = max(bx1 + 14, bx2 - 26)
            alt_hy = min(by2 - 12, by1 + 20)
            fg_hwnd_now = int(_dj._uia_fg_hwnd() or 0) if hasattr(_dj, "_uia_fg_hwnd") else 0
            is_wv2_desktop = (not in_browser_wa) and bool(fg_hwnd_now and _webview2_child_hwnd(fg_hwnd_now)[0] != 0)
            print(f"[DEL] target={tgt_item['text']!r} xy=({alt_hx},{alt_hy}) scope={want_scope} wv2={is_wv2_desktop}", flush=True)

            def _find_hover_options_btn() -> dict | None:
                near_opts: list[dict] = []
                try:
                    with _dj.auto.UIAutomationInitializerInThread():
                        root_o = _dj._uia_root("active")
                        if root_o and root_o.Exists(0, 0):
                            sr_o = (_dj._browser_document_root(root_o) if hasattr(_dj, "_browser_document_root") else None) or root_o
                            btns_o = _wa_uia_find_all_cached(_dj, sr_o, ("ButtonControl", "MenuItemControl"), budget=0.10, max_scan=360) or []
                            for bn_o, bt_o, bx_o, by_o in btns_o:
                                bl_o = " ".join(bn_o.lower().split())
                                if bl_o in ("open message options", "message options", "more options") or "open message options" in bl_o:
                                    if bx_o >= pane_px - 20 and (by1 - 36) <= by_o <= (by2 + 36):
                                        near_opts.append({"name": bn_o, "type": bt_o.replace("Control", ""), "cx": bx_o, "cy": by_o})
                except Exception:
                    pass
                if not near_opts and not is_wv2_desktop and hasattr(_dj, "_find_any_ui_elements"):
                    try:
                        cands_o = _dj._find_any_ui_elements(("open message options", "message options", "more options"), scope="active") or []
                    except Exception:
                        cands_o = []
                    for c_o in cands_o:
                        cx_o, cy_o = int(c_o.get("cx", 0)), int(c_o.get("cy", 0))
                        if cx_o >= pane_px - 20 and (by1 - 36) <= cy_o <= (by2 + 36):
                            near_opts.append(c_o)
                if near_opts:
                    near_opts.sort(key=lambda o: abs(o["cy"] - hy))
                    return near_opts[0]
                return None

            def _wait_settled_hover_options_exact() -> dict | None:
                nudge_x = max(pane_px + 20, bx1 - 36)
                for idx_h, (px_h, py_h) in enumerate(((hx, hy), (nudge_x, hy), (alt_hx, alt_hy))):
                    if _aborted():
                        return None
                    if idx_h == 1:
                        _dj.pyautogui.moveTo(px_h, py_h, duration=0.01)
                        _dj.time.sleep(0.03)
                        continue
                    _dj.pyautogui.moveTo(px_h, py_h, duration=0.015)
                    dl_h = _dj.time.monotonic() + 0.34
                    t_seen_h: float | None = None
                    prev_xy_h: tuple[int, int] | None = None
                    while _dj.time.monotonic() < dl_h and not _aborted():
                        cand = _find_hover_options_btn()
                        if cand is not None:
                            now_h = _dj.time.monotonic()
                            cur_xy_h = (cand["cx"], cand["cy"])
                            if t_seen_h is None or prev_xy_h != cur_xy_h:
                                t_seen_h = now_h
                                prev_xy_h = cur_xy_h
                            elif (now_h - t_seen_h) >= 0.08:
                                return cand
                        _dj.time.sleep(0.025)
                    if (cand_final := _find_hover_options_btn()) is not None:
                        return cand_final
                return None

            ok_del = False
            del_lbl = ""
            opt_btn = None
            via_method = "open_message_options"

            if is_wv2_desktop:
                via_method = "right_click_bubble"
                if not _safe_click(alt_hx, alt_hy, button="right"):
                    return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                ok_del, del_lbl = _click_popup_menu_delete(_dj, timeout=1.05, pane_x=pane_px, abort_fn=_aborted)
                if del_lbl == "cancelled" or _aborted():
                    return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None

            if not ok_del:
                opt_btn = _wait_settled_hover_options_exact()
                if opt_btn is None and not _aborted():
                    # Recover if Selection Bar ('Cancel delete' / 'Cancel selection') was left open
                    try:
                        with _dj.auto.UIAutomationInitializerInThread():
                            r_cd = _dj._uia_root("active")
                            if r_cd and r_cd.Exists(0, 0):
                                sr_cd = (_dj._browser_document_root(r_cd) if hasattr(_dj, "_browser_document_root") else None) or r_cd
                                for bn_c, _bt_c, bx_c, by_c in (_wa_uia_find_all_cached(_dj, sr_cd, ("ButtonControl",), budget=0.10, max_scan=260) or []):
                                    if bn_c.strip().lower() in ("cancel delete", "cancel selection"):
                                        _safe_click(bx_c, by_c, button="left")
                                        _dj.time.sleep(0.08)
                                        opt_btn = _wait_settled_hover_options_exact()
                                        break
                    except Exception:
                        pass
                if _aborted():
                    return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                if opt_btn is not None:
                    via_method = "open_message_options"
                    if not _safe_click(opt_btn["cx"], opt_btn["cy"], button="left"):
                        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                    ok_del, del_lbl = _click_popup_menu_delete(_dj, timeout=1.05, pane_x=pane_px, abort_fn=_aborted)
                    if del_lbl == "cancelled" or _aborted():
                        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                    if not ok_del and not in_browser_wa and not is_wv2_desktop:
                        _dj.pyautogui.moveTo(alt_hx, alt_hy, duration=0.02)
                        _dj.pyautogui.click(alt_hx, alt_hy, button="right")
                        via_method = "right_click_fallback"
                        ok_del, del_lbl = _click_popup_menu_delete(_dj, timeout=0.75, pane_x=pane_px, abort_fn=_aborted)
                elif not in_browser_wa and not is_wv2_desktop:
                    via_method = "right_click_bubble"
                    if not _safe_click(alt_hx, alt_hy, button="right"):
                        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                    ok_del, del_lbl = _click_popup_menu_delete(_dj, timeout=0.85, pane_x=pane_px, abort_fn=_aborted)
                if del_lbl == "cancelled" or _aborted():
                    return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None

            if not ok_del and allow_select_messages:
                if opt_btn is not None or not in_browser_wa:
                    _dj.pyautogui.press("escape")
                    _dj.time.sleep(0.04)
                ok_sm, sm_lbl = _try_wa_select_messages_delete(_dj, tgt_item, pane_px, abort_fn=_aborted)
                if sm_lbl == "cancelled" or _aborted():
                    return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
                if ok_sm:
                    ok_del = True
                    del_lbl = sm_lbl
                    via_method = "select_messages_fallback"

            if not ok_del:
                return _fail({
                    "error": "Could not open message options or locate 'Delete' item for that message.",
                    "target_preview": tgt_item.get("combined") or ("media/photo" if tgt_item.get("has_media") else ""),
                })

            print(f"[DEL] menu_clicked ok={ok_del} lbl={del_lbl!r} via={via_method}", flush=True)
            ok_conf, mode_lbl = _confirm_wa_delete_dialog(_dj, for_everyone=for_everyone, timeout=1.65, abort_fn=_aborted)
            if mode_lbl == "cancelled" or _aborted():
                return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
            if mode_lbl == "scope_unavailable":
                return _fail({
                    "scope_unavailable": True,
                    "error": "'Delete for everyone' is not available for this message (only 'Delete for me' exists). Cancelled safely — nothing deleted.",
                    "target_message": tgt_item["text"],
                })
            if mode_lbl == "dialog_still_open":
                return _fail({
                    "deleted": False,
                    "confirmation_popup_open": True,
                    "action_completed": False,
                    "target_message": tgt_item["text"],
                    "error": "Clicked delete confirm, but confirmation modal stayed open.",
                })
            if not ok_conf and del_lbl != "confirm_already_open":
                return _fail({
                    "error": "Clicked Delete, but could not confirm deletion ('Delete for everyone' / 'Delete for me').",
                    "target_message": tgt_item["text"],
                })

            desc = tgt_item.get("combined") or ("photo/media message" if tgt_item.get("has_media") else "message")
            elapsed_sec = round(_dj.time.monotonic() - t0, 2)
            print(f"[DEL] deleted in {elapsed_sec:.2f}s via {via_method} ({mode_lbl or 'deleted'})", flush=True)
            return {
                "ok": True,
                "deleted": desc[:80],
                "scope": want_scope,
                "mode": mode_lbl or "deleted",
                "confirm_clicked": mode_lbl or "deleted",
                "via": via_method,
                "elapsed_sec": elapsed_sec,
            }, None

        if is_wa_win and want_count > 1:
            # Sequential one-after-the-other fast delete (NEVER uses Selection Mode checkboxes).
            deleted_items: list[str] = []
            last_err: dict | None = None
            last_del_text = ""
            last_del_row_box: tuple[int, int, int, int] | None = None
            for i_seq in range(want_count):
                if _aborted():
                    return {
                        "ok": False,
                        "cancelled": True,
                        "deleted_count": len(deleted_items),
                        "requested_count": want_count,
                        "deleted": deleted_items[:10],
                        "error": "Stopped by user (Esc×2).",
                    }, None
                seq_tgt = None
                seq_pane_x = pane_x_est
                seq_scan_ok = False
                for retry_fade in range(4):
                    if _aborted():
                        return {
                            "ok": False,
                            "cancelled": True,
                            "deleted_count": len(deleted_items),
                            "requested_count": want_count,
                            "deleted": deleted_items[:10],
                            "error": "Stopped by user (Esc×2).",
                        }, None
                    seq_tgt, seq_pane_x, seq_scan_ok = _inspect_wa_message_bubbles_fast(
                        _dj, message_query=message, for_everyone=for_everyone
                    )
                    if not seq_scan_ok or seq_tgt is None:
                        break
                    rb_cur = seq_tgt.get("row_box")
                    same_fading_row = (
                        i_seq > 0
                        and last_del_row_box is not None
                        and rb_cur is not None
                        and seq_tgt.get("text") == last_del_text
                        and abs(int(rb_cur[1]) - int(last_del_row_box[1])) <= 6
                        and abs(int(rb_cur[3]) - int(last_del_row_box[3])) <= 6
                    )
                    if not same_fading_row or retry_fade >= 3:
                        break
                    _dj.time.sleep(0.14)
                if not seq_scan_ok or seq_tgt is None:
                    if not deleted_items:
                        return _fail({
                            "error": f"Could not find matching visible message '{message or 'last message'}' in the active WhatsApp chat.",
                        })
                    break
                r_one, img_one = _delete_one_fast_target(seq_tgt, seq_pane_x, allow_select_messages=False)
                if r_one.get("ok"):
                    deleted_items.append(str(r_one.get("deleted") or seq_tgt.get("text") or "message")[:80])
                    last_del_text = str(seq_tgt.get("text") or "")
                    last_del_row_box = seq_tgt.get("row_box")
                    print(f"[DEL] seq {len(deleted_items)}/{want_count} deleted", flush=True)
                    if i_seq + 1 < want_count:
                        _dj.time.sleep(0.08)
                else:
                    last_err = r_one
                    if r_one.get("cancelled"):
                        return {
                            "ok": False,
                            "cancelled": True,
                            "deleted_count": len(deleted_items),
                            "requested_count": want_count,
                            "deleted": deleted_items[:10],
                            "error": r_one.get("error") or "Stopped by user (Esc×2).",
                        }, None
                    if not deleted_items:
                        return r_one, img_one
                    break
            elapsed_sec = round(_dj.time.monotonic() - t0, 2)
            out_seq = {
                "ok": len(deleted_items) > 0,
                "deleted_count": len(deleted_items),
                "requested_count": want_count,
                "deleted": deleted_items[:10],
                "scope": want_scope,
                "via": "sequential_fast_delete",
                "elapsed_sec": elapsed_sec,
            }
            if len(deleted_items) < want_count:
                out_seq["partial"] = True
                if last_err:
                    out_seq["stop_reason"] = last_err.get("error")
            return out_seq, None

        fast_tgt, pane_x_est, fast_scan_ok = (
            _inspect_wa_message_bubbles_fast(_dj, message_query=message, for_everyone=for_everyone)
            if is_wa_win
            else (None, pane_x_est, False)
        )
        if fast_scan_ok and fast_tgt is not None:
            return _delete_one_fast_target(fast_tgt, pane_x_est, allow_select_messages=True)

        if fast_scan_ok and fast_tgt is None:
            return _fail({
                "error": f"Could not find matching visible message '{message or 'last message'}' in the active WhatsApp chat.",
            })
        else:
            cands = _dj._find_chat_bubble_candidates(message, sw, sh, scope=want_scope)
            if not cands:
                return _fail({
                    "error": f"Could not find a visible message matching {message!r} in '{win.title}'. Scroll to the message and retry.",
                })
            distinct_norms = {c["norm"] for c in cands}
            raw_q = (message or "").strip().lower()
            want_last = (not raw_q) or raw_q in ("last", "latest", "recent", "previous", "last message", "that message")
            if not want_last and len(distinct_norms) > 1:
                return _fail({
                    "ambiguous": True,
                    "error": f"Multiple different messages match {message!r}. Be more specific before deleting.",
                    "candidates": [c["text"][:80] for c in cands[:5]],
                })
            target = cands[0]

        t_box = target.get("box")
        if t_box:
            bx1, by1, bx2, by2 = t_box
            cx, cy = max(bx1 + 14, bx2 - 26), min(by2 - 12, by1 + 20)
        else:
            cx, cy = target["cx"], target["cy"]
        print(f"[DEL] target={target['text']!r} xy=({cx},{cy}) scope={want_scope}", flush=True)

        del_item = None
        # Host-specific fast path: WhatsApp Web uses hover chevron first; Desktop WV2 uses direct right-click!
        if in_browser_wa and t_box:
            opt_btn = _wait_settled_hover_options(t_box, pane_x_est)
            if opt_btn is not None and _safe_click(opt_btn["cx"], opt_btn["cy"], button="left"):
                del_item = _fast_find_menu_delete(timeout_s=0.65)
        if del_item is None and not _aborted():
            if not _safe_click(cx, cy, button="right"):
                return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
            del_item = _fast_find_menu_delete(timeout_s=0.65)
        if _aborted():
            return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
        if del_item is None:
            del_item = _dj._wait_for_menu_or_dialog_item(("delete", "delete message", "unsend", "remove"), timeout=0.9, exact_only=False)
        if _aborted():
            return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None

        # 2. Fallback: hover bubble and click the revealed chevron dropdown menu button.
        if del_item is None:
            _dj.pyautogui.press("escape")
            _dj.time.sleep(0.06)
            _dj.pyautogui.moveTo(cx, cy, duration=0.02)
            _dj.time.sleep(0.14)
            chev = None
            try:
                for e in _dj._collect_ui_elements("active", max_depth=24, max_items=180):
                    nm = (e.get("name") or "").lower()
                    if abs(int(e["cy"]) - cy) <= 55 and int(e["cx"]) >= cx - 25 and any(
                        k in nm for k in ("message menu", "context menu", "more options", "options", "menu", "down")
                    ):
                        chev = {"name": e["name"], "cx": int(e["cx"]), "cy": int(e["cy"])}
                        break
            except Exception:
                pass
            if chev is not None:
                _safe_click(chev["cx"], chev["cy"])
                del_item = _fast_find_menu_delete(timeout_s=0.65) or _dj._wait_for_menu_or_dialog_item(("delete", "delete message", "unsend", "remove"), timeout=0.9, exact_only=False)

        # 3. Universal hover-free fallback: Header 'Menu' -> 'Select messages' -> CheckBoxControl -> Selection Bar 'Delete'.
        if del_item is None and target.get("row_box") and _try_select_messages_fallback(target, pane_x_est):
            via_select_messages = True

        if del_item is None and not via_select_messages:
            _dj.pyautogui.press("escape")
            return _fail({
                "error": "Opened message menu, but no 'Delete' / 'Unsend' option appeared.",
                "target_message": target["text"],
            })

        if del_item is not None:
            print(f"[DEL] menu_delete={del_item}", flush=True)
            _safe_click(del_item["cx"], del_item["cy"])
            _dj.time.sleep(0.06)
            # If an animated context menu ate the click (still showing MenuItem 'Delete'), re-read settled coords and click once more.
            retry_del = _fast_find_menu_delete(timeout_s=0.0, settle_s=0.0) or _dj._find_menu_or_dialog_item(("delete", "delete message", "unsend", "remove"), exact_only=True, use_ocr=False)
            if retry_del is not None and retry_del.get("type") == "MenuItem":
                print(f"[DEL] menu_delete still open; clicking settled {retry_del}", flush=True)
                _safe_click(retry_del["cx"], retry_del["cy"])
                _dj.time.sleep(0.06)

    # 3. Poll WITHOUT slow OCR inside the loop (single-IPC C++ UIA pass first, 30ms poll) for EITHER:
    #    (a) Direct confirmation modal ('Delete for everyone' / 'Delete for me' / 'Unsend')
    #    (b) Multi-select mode (WhatsApp Desktop 2026: 'Cancel selection' + bottom dustbin -> popup!)
    confirm_labels = ("delete for everyone", "unsend") if want_scope == "everyone" else ("delete for me", "unsend")
    _wl_d, wt_d, _wr_d, wb_d = _win_bounds()
    dialog_max_y = int(wt_d + max(200, wb_d - wt_d) * 0.84)
    deadline = _dj.time.monotonic() + 1.8
    confirm = None
    confirm_from_fast_uia = False
    dustbin_clicks = 1 if clicked_dustbin else 0
    while _dj.time.monotonic() < deadline:
        if _aborted():
            return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
        fast_confirm, fast_dustbin = _fast_scan_confirm_and_dustbin()
        if fast_confirm is not None:
            confirm = fast_confirm
            confirm_from_fast_uia = True
            break
        confirm = _dj._find_menu_or_dialog_item(confirm_labels, exact_only=False, use_ocr=False, max_y=dialog_max_y)
        if confirm is not None:
            break
        if dustbin_clicks < 3:
            dustbin = fast_dustbin if fast_dustbin is not None else _find_multiselect_dustbin()
            if dustbin is not None:
                print(f"[DEL] clicking dustbin (#{dustbin_clicks + 1}): {dustbin}", flush=True)
                _safe_click(dustbin["cx"], dustbin["cy"])
                clicked_dustbin = True
                dustbin_clicks += 1
                deadline = _dj.time.monotonic() + 1.6
                _dj.time.sleep(0.06)
                continue
        _dj.time.sleep(0.03)

    # Single OCR fallback ONLY after UIA polling completes.
    if confirm is None:
        confirm = _dj._find_menu_or_dialog_item(confirm_labels, exact_only=False, use_ocr=True, max_y=dialog_max_y)

    # Only accept bare 'Delete'/'Remove' inside a real dialog (NEVER the bottom-right dustbin!) with a visible 'Cancel' button.
    if confirm is None and want_scope != "everyone":
        cancel_in_dlg = _dj._find_menu_or_dialog_item(("cancel",), exact_only=True, use_ocr=False, max_y=dialog_max_y)
        if cancel_in_dlg is not None:
            confirm = _dj._find_menu_or_dialog_item(("delete", "remove"), exact_only=True, use_ocr=True, max_y=dialog_max_y)

    if confirm is None:
        has_delete_for_me = _dj._find_menu_or_dialog_item(("delete for me",), exact_only=False, use_ocr=True, max_y=dialog_max_y) is not None
        cancel_btn = _dj._find_menu_or_dialog_item(("cancel",), exact_only=True, use_ocr=False, max_y=dialog_max_y)
        if cancel_btn is not None:
            _safe_click(cancel_btn["cx"], cancel_btn["cy"])
            _dj.time.sleep(0.18)
        _exit_selection_safely()
        if want_scope == "everyone" and has_delete_for_me:
            return _fail({
                "scope_unavailable": True,
                "error": "'Delete for everyone' is not available for this message (only 'Delete for me' exists). Cancelled safely — nothing deleted.",
                "target_message": target["text"],
            })
        return _fail({
            "popup_not_reached": True,
            "error": (
                f"Confirmation dialog did not show {'Delete for everyone' if want_scope == 'everyone' else 'Delete for me'} "
                f"(clicked_dustbin={clicked_dustbin}). Cancelled safely — nothing deleted."
            ),
            "target_message": target["text"],
        })

    print(f"[DEL] clicking confirm={confirm}", flush=True)
    # Wait briefly for dialog slide animation to settle only if coords didn't come from the live cached UIA scan.
    if not confirm_from_fast_uia:
        settled = _dj._find_menu_or_dialog_item((confirm["name"],), exact_only=True, use_ocr=False, max_y=dialog_max_y)
        if settled is not None:
            confirm = settled
    if _aborted():
        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
    if not _safe_click(confirm["cx"], confirm["cy"]):
        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None
    _dj.time.sleep(0.06)
    if _aborted():
        return {"ok": False, "cancelled": True, "error": "Stopped by user (Esc×2)."}, None

    # 4. Post-confirm close check: poll up to 0.45s via cached UIA (zero screenshot encode on ok=True!).
    if confirm_from_fast_uia:
        confirm_low = " ".join(str(confirm.get("name") or "").lower().split())
        dl_close = _dj.time.monotonic() + 0.45
        still_modal = False
        while _dj.time.monotonic() < dl_close and not _aborted():
            pk_c = _fast_uia_scan(("ButtonControl", "MenuItemControl"), budget=0.08, max_scan=260)
            if pk_c is None:
                break
            still_modal = any(
                (bl := " ".join(str(an or "").lower().split())) in ("delete for everyone", "delete for me", "unsend for everyone")
                or (bool(confirm_low) and bl == confirm_low)
                for an, _, _, _ in pk_c[0]
            )
            if not still_modal:
                break
            _dj.time.sleep(0.04)
        if still_modal:
            return _fail({
                "deleted": False,
                "confirmation_popup_open": True,
                "action_completed": False,
                "confirm_clicked": confirm["name"],
                "target_message": target["text"],
                "error": f"Clicked '{confirm['name']}', but confirmation modal stayed open.",
            })
    else:
        still_open = _dj._detect_open_confirmation_popup()
        if still_open is not None:
            print(f"[DEL] STILL_OPEN after confirm: {still_open}", flush=True)
            return _fail({
                "deleted": False,
                "confirmation_popup_open": True,
                "action_completed": False,
                "popup_prompt": still_open["prompt"],
                "popup_buttons": still_open["buttons"],
                "confirm_clicked": confirm["name"],
                "target_message": target["text"],
                "error": f"Clicked '{confirm['name']}', but a confirmation popup/bar is still open ({still_open['prompt']}). Finish clicking the remaining button before claiming deleted.",
            })

    elapsed_sec = round(_dj.time.monotonic() - t0, 2)
    print(f"[DEL] deleted in {elapsed_sec:.2f}s via fast UIA ({confirm['name']})", flush=True)
    # Zero follow-up screenshot encode on ok=True (matches friend's jarvis_tools.py:1090-1096).
    return {
        "ok": True,
        "deleted": True,
        "scope": want_scope,
        "confirm_clicked": confirm["name"],
        "target_message": target["text"],
        "app": win.title,
        "via": "select_messages_fallback" if via_select_messages else ("hover_options" if in_browser_wa else "right_click_fast"),
        "elapsed_sec": elapsed_sec,
    }, None


_UNREAD_COUNT_ROW_RE = __import__("re").compile(
    r"^(\d+)\s+unread\s+messages?\s+(.*?)\s+(\d{1,2}:\d{2}(?:\s*[ap]m)?|yesterday)(?:\s+(.*))?$",
    __import__("re").I,
)
_UNREAD_PLAIN_ROW_RE = __import__("re").compile(
    r"^unread\s+(.*?)\s+(\d{1,2}:\d{2}(?:\s*[ap]m)?|yesterday)(?:\s+(.*))?$",
    __import__("re").I,
)


def parse_unread_sidebar_rows(
    rows: list[dict],
    *,
    filter_file_requests: bool = False,
    max_items: int = 20,
    downloads_mod=None,
    file_index=None,
) -> list[dict]:
    """Parse WhatsApp sidebar UIA rows into structured, redacted unread chat items."""
    cap = max(1, min(50, int(max_items or 20)))
    seen: set[tuple[str, str]] = set()
    items: list[dict] = []
    for row in rows or []:
        raw_txt = " ".join(str(row.get("name") or "").split())
        if not raw_txt or "unread" not in raw_txt.lower():
            continue
        m = _UNREAD_COUNT_ROW_RE.match(raw_txt)
        if m:
            unread_count = int(m.group(1))
            sender = m.group(2).strip()
            when = m.group(3).strip()
            preview_raw = (m.group(4) or "").strip()
        else:
            m2 = _UNREAD_PLAIN_ROW_RE.match(raw_txt)
            if not m2:
                continue
            unread_count = 1
            sender = m2.group(1).strip()
            when = m2.group(2).strip()
            preview_raw = (m2.group(3) or "").strip()
        if not sender:
            continue
        key = (sender.lower(), when.lower())
        if key in seen:
            continue
        seen.add(key)

        safe_preview = preview_raw
        if file_index is not None and hasattr(file_index, "mask_sensitive_text"):
            safe_preview = file_index.mask_sensitive_text(safe_preview)
        safe_sender = sender
        if file_index is not None and hasattr(file_index, "mask_sensitive_text"):
            safe_sender = file_index.mask_sensitive_text(safe_sender)

        file_req = None
        if downloads_mod is not None and hasattr(downloads_mod, "extract_wa_file_request") and preview_raw:
            try:
                file_req = downloads_mod.extract_wa_file_request(preview_raw)
            except Exception:
                file_req = None
        asked_for_file = file_req is not None
        if filter_file_requests and not asked_for_file:
            continue

        entry = {
            "sender": safe_sender[:80],
            "unread_count": unread_count,
            "time": when,
            "preview": safe_preview[:200],
            "asked_for_file": asked_for_file,
        }
        if file_req is not None:
            entry["file_request"] = file_req
        items.append(entry)
        if len(items) >= cap:
            break
    return items


def get_unread_whatsapp_digest(_dj, filter_file_requests: bool = False, max_items: int = 20) -> dict:
    """Fast screenshot-free unread WhatsApp digest using the DocumentControl sidebar reader."""
    t0 = _dj.time.monotonic()
    win = _dj._find_desktop_app_window("whatsapp")
    if win is None:
        return {
            "ok": False,
            "error": "WhatsApp Desktop is not open. Open WhatsApp first to read unread chats.",
            "unread_chats": [],
            "count": 0,
        }
    win_hwnd = int(getattr(win, "_hWnd", 0) or 0)
    if win_hwnd and win_hwnd != _dj._uia_fg_hwnd():
        try:
            _dj._activate_window(win)
            _dj.time.sleep(0.08)
        except Exception:
            pass
    sw, sh = _dj.pyautogui.size()
    rows = _dj._find_chat_sidebar_cached(sw, sh) or []
    items = parse_unread_sidebar_rows(
        rows,
        filter_file_requests=bool(filter_file_requests),
        max_items=int(max_items or 20),
        downloads_mod=getattr(_dj, "downloads_mod", None),
        file_index=getattr(_dj, "file_index", None),
    )
    elapsed_ms = round((_dj.time.monotonic() - t0) * 1000.0, 1)
    if not items:
        summary = (
            "No unread WhatsApp chats asking for a file right now."
            if filter_file_requests
            else "No unread WhatsApp chats visible in the sidebar right now."
        )
    else:
        total_msgs = sum(int(it.get("unread_count") or 0) for it in items)
        file_hits = sum(1 for it in items if it.get("asked_for_file"))
        top = "; ".join(
            f"{it['sender']} ({it['unread_count']}): {it['preview'][:60]}"
            for it in items[:5]
        )
        summary = f"{len(items)} unread chat(s) ({total_msgs} msg, {file_hits} file request(s)) — {top}"
    return {
        "ok": True,
        "count": len(items),
        "filter_file_requests": bool(filter_file_requests),
        "summary": summary,
        "unread_chats": items,
        "elapsed_ms": elapsed_ms,
        "via": "uia_sidebar_cached",
    }
