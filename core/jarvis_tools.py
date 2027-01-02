"""Extracted tool dispatcher and shortcut helpers from desktop_jarvis.py."""
from __future__ import annotations

import re as _re
import time as _time
from difflib import SequenceMatcher as _SeqMatcher

_SPOTIFY_PLAY_CACHE: dict[str, tuple[float, str, dict]] = {}
_SPOTIFY_PLAY_CACHE_TTL = 15.0
_SENT_SPLIT_RE = _re.compile(r"(?<=[.!?।])\s+")
_VERTICAL_SKIP_VIDEO_HINTS = ("instagram", "reel", "short", "spotify")


def _auto_fullscreen_video_if_needed(_dj, win_title: str = "", scope: str = "active") -> bool:
    """Enter fullscreen after a video play/resume action on horizontal video sites/players (never Spotify/Reels/Shorts)."""
    if scope != "active":
        return False
    title = str(win_title or _dj._active_window_title() or "")
    win_low = title.lower()
    if any(sk in win_low for sk in _VERTICAL_SKIP_VIDEO_HINTS):
        return False
    hints = getattr(_dj, "_VIDEO_SITE_HINTS", ())
    if not any(v in win_low for v in hints if v not in ("instagram", "reel")):
        return False
    if hasattr(_dj, "modes_mod") and getattr(_dj.modes_mod, "get_mode", lambda: "drive")() == "background":
        return False
    if _dj._is_browser_fullscreen(scope=scope):
        return False
    # Check native desktop player window size so we don't toggle off an already-fullscreen player.
    is_desktop_player = any(p in win_low for p in ("vlc", "media player", "mpv", "potplayer"))
    if is_desktop_player:
        try:
            aw = _dj.pyautogui.getActiveWindow()
            sw_f, sh_f = _dj.pyautogui.size()
            if aw and aw.width >= sw_f - 20 and aw.height >= sh_f - 20:
                return False
        except Exception:
            pass
    else:
        try:
            if hasattr(_dj, "cdp") and _dj.cdp.is_connected(timeout=0.08):
                u_low = str((_dj.cdp.snapshot() or {}).get("url") or "").lower()
                if any(tok in u_low for tok in ("/shorts/", "/reels/", "/reel/")):
                    return False
        except Exception:
            pass
    _dj.pyautogui.press("f")
    return True
_UI_MUTATION_CACHE_TOOLS = frozenset({
    "open_app", "click_ui_element", "click_tag", "click_screen",
    "type_text", "press_hotkey", "scroll_screen", "focus_window", "manage_tabs",
})


def _dedupe_spatial_candidates(items: list[dict], radius_px: int = 32, limit: int | None = None) -> list[dict]:
    """Collapse duplicate same-label UI hits within radius_px while keeping distinct adjacent controls."""
    r2 = radius_px * radius_px
    out: list[dict] = []
    for it in items:
        nm_low = " ".join(str(it.get("name") or "").strip().lower().split())
        cx = int(it.get("cx") or 0)
        cy = int(it.get("cy") or 0)
        if nm_low and any(
            nm_low == " ".join(str(prev.get("name") or "").strip().lower().split())
            and (cx - int(prev.get("cx") or 0)) ** 2 + (cy - int(prev.get("cy") or 0)) ** 2 <= r2
            for prev in out
        ):
            continue
        out.append(it)
        if limit is not None and len(out) >= limit:
            break
    return out


def _spotify_norm_title(s: str) -> str:
    return "".join(_re.findall(r"[a-z0-9\u0c00-\u0c7f]+", str(s or "").replace("\xa0", " ").lower()))


def _store_spotify_button_cache(win_title: str, nm: str, cx: int, cy: int, hover_only: bool = False) -> None:
    """Store top-leftmost coordinate for a Spotify Play/Pause button keyed by normalized label."""
    now_sp = _time.monotonic()
    if len(_SPOTIFY_PLAY_CACHE) > 64:
        for k in [k for k, (ts, _w, _it) in _SPOTIFY_PLAY_CACHE.items() if (now_sp - ts) > _SPOTIFY_PLAY_CACHE_TTL]:
            _SPOTIFY_PLAY_CACHE.pop(k, None)
    key = " ".join(str(nm or "").replace("\xa0", " ").strip().lower().split())
    if not key:
        return
    prev = _SPOTIFY_PLAY_CACHE.get(key)
    if prev is not None and (now_sp - prev[0]) <= 1.0 and prev[1].strip().lower() == win_title.strip().lower():
        if (prev[2]["cy"], prev[2]["cx"]) <= (int(cy), int(cx)):
            return
    entry = {"name": str(nm or "").strip(), "type": "Button", "cx": int(cx), "cy": int(cy)}
    if hover_only:
        entry["_hover_only"] = True
    _SPOTIFY_PLAY_CACHE[key] = (now_sp, win_title, entry)


def _lookup_spotify_exact_button(_dj, target: str, win_title: str, scope: str = "active") -> dict | None:
    """Fast direct lookup for Spotify 'Play <title>' / 'Pause <title>' (15s cache, then IsOffscreen=False FindAllBuildCache)."""
    t_key = " ".join(str(target or "").replace("\xa0", " ").strip().lower().split())
    if not t_key.startswith(("play ", "pause ")) or "spotify" not in str(win_title or "").lower():
        return None
    now_sp = _time.monotonic()
    win_norm = str(win_title or "").strip().lower()
    fresh_after_search = bool(getattr(_dj, "_LAST_SEARCH_TYPED_TS", 0.0) and (now_sp - _dj._LAST_SEARCH_TYPED_TS) < 3.0)
    cached = None if fresh_after_search else _SPOTIFY_PLAY_CACHE.get(t_key)
    if cached is not None:
        c_ts, c_win, c_item = cached
        if (now_sp - c_ts) <= _SPOTIFY_PLAY_CACHE_TTL and (str(c_win or "").strip().lower() == win_norm or "spotify" in str(c_win or "").lower()):
            return dict(c_item)
    prefix, rest = t_key.split(" ", 1)
    target_norm = _spotify_norm_title(rest)
    exact_hits: list[dict] = []
    norm_hits: list[dict] = []
    core_hits: list[dict] = []
    exact_bar_hits: list[dict] = []
    norm_bar_hits: list[dict] = []
    try:
        _sw_sp, sh_sp = _dj.pyautogui.size()
        with _dj.auto.UIAutomationInitializerInThread():
            import uiautomation.uiautomation as _u_sp
            root = _dj._uia_root(scope)
            if not root or not root.Exists(0, 0):
                return None
            doc = _dj._browser_document_root(root)
            sr = doc if doc is not None else root
            raw_el = getattr(sr, "Element", None)
            if raw_el is None or not hasattr(raw_el, "FindAllBuildCache"):
                return None
            uia_sp = _u_sp._AutomationClient.instance().IUIAutomation
            cond = uia_sp.CreateAndCondition(
                uia_sp.CreatePropertyCondition(_u_sp.PropertyId.ControlTypeProperty, _u_sp.ControlType.ButtonControl),
                uia_sp.CreatePropertyCondition(_u_sp.PropertyId.IsOffscreenProperty, False),
            )
            cr = uia_sp.CreateCacheRequest()
            cr.AddProperty(_u_sp.PropertyId.NameProperty)
            cr.AddProperty(_u_sp.PropertyId.BoundingRectangleProperty)
            arr = raw_el.FindAllBuildCache(4, cond, cr)
            for i in range(arr.Length if arr else 0):
                el = arr.GetElement(i)
                try:
                    rc = el.CachedBoundingRectangle
                    if not rc or (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                        continue
                    raw_nm = (el.CachedName or "").strip()
                except Exception:
                    continue
                ln = " ".join(raw_nm.replace("\xa0", " ").lower().split())
                if not ln.startswith(prefix + " "):
                    continue
                in_main = rc.top < int(sh_sp * 0.81)
                cx_i = (int(rc.left) + int(rc.right)) // 2
                cy_i = (int(rc.top) + int(rc.bottom)) // 2
                item = {"name": raw_nm, "type": "Button", "cx": cx_i, "cy": cy_i}
                cand_rest = ln[len(prefix) + 1:].strip()
                cand_core = _re.split(r"\s*[\(\[]|\s+-\s+", cand_rest, maxsplit=1)[0].strip()
                if ln == t_key:
                    (exact_hits if in_main else exact_bar_hits).append(item)
                elif target_norm and _spotify_norm_title(cand_rest) == target_norm:
                    (norm_hits if in_main else norm_bar_hits).append(item)
                elif in_main and target_norm and _spotify_norm_title(cand_core) == target_norm:
                    core_hits.append(item)
    except Exception:
        return None
    pool = exact_hits or norm_hits or core_hits or (exact_bar_hits if prefix == "pause" else []) or (norm_bar_hits if prefix == "pause" else [])
    if not pool:
        return None
    picked = min(pool, key=lambda c: (c["cy"], c["cx"]))
    _store_spotify_button_cache(win_title, picked["name"], picked["cx"], picked["cy"])
    _SPOTIFY_PLAY_CACHE[t_key] = (now_sp, win_title, dict(picked))
    return dict(picked)


def check_turn_ui_cache(name: str, args: dict, turn_ui_cache: dict | None, active_win: str) -> dict | None:
    """Short-circuit redundant list_ui_elements and fresh see_screen calls within the same turn."""
    if turn_ui_cache is None:
        return None
    if name == "list_ui_elements":
        l_scope = "taskbar" if str(args.get("scope") or "active").lower() == "taskbar" else "active"
        l_query = " ".join(str(args.get("query") or "").strip().lower().split())
        l_sig = (l_scope, l_query)
        if turn_ui_cache.get("last_list_sig") == l_sig:
            return {
                "ok": False,
                "loop_blocked": True,
                "error": (
                    f"Blocked repeating identical list_ui_elements(scope='{l_scope}', query='{args.get('query', '')}') "
                    "with no UI action in between. Use elements already returned, inspect the 0..1000 screenshot grid "
                    "for click_screen(x, y) if this is a visual <canvas> layout, or take an action first."
                ),
            }
        if not l_query and l_scope == "active":
            if int(turn_ui_cache.get("empty_list_count", 0)) >= 2 and turn_ui_cache.get("last_list_win") == active_win:
                return {
                    "ok": False,
                    "loop_blocked": True,
                    "error": (
                        "Already scanned active UI elements repeatedly without clicking/scrolling. "
                        "Inspect the screenshot's 0..1000 coordinate grid directly (e.g. for <canvas> seat maps, dates, or visual tiles) "
                        "and click_screen(x, y), or click a known button."
                    ),
                }
    if name == "see_screen":
        req_scope = str(args.get("scope") or "").strip().lower()
        req_reg = str(args.get("region") or "").strip()
        if not req_scope and not req_reg and turn_ui_cache.get("had_tags_and_elems"):
            age_ss = _time.monotonic() - float(turn_ui_cache.get("fresh_ready_ts") or 0.0)
            if age_ss <= 1.45 and turn_ui_cache.get("fresh_ready_win") == active_win:
                return {
                    "ok": True,
                    "reused_fresh_screen": True,
                    "active_window": active_win,
                    "note": "Screen image with tags and visible_elements is already fresh (<1.45s old) for this window; act directly.",
                }
    return None


def record_turn_ui_cache(name: str, args: dict, res: object, img_b64: str | None, turn_ui_cache: dict | None) -> None:
    """Update per-turn UI cache and seat-map navigation guard after tool execution."""
    if turn_ui_cache is None or not isinstance(res, dict):
        return
    if name == "list_ui_elements" and res.get("ok"):
        ls = "taskbar" if str(args.get("scope") or "active").lower() == "taskbar" else "active"
        lq = " ".join(str(args.get("query") or "").strip().lower().split())
        turn_ui_cache["last_list_sig"] = (ls, lq)
        turn_ui_cache["last_list_win"] = str(res.get("active_window") or "")
        if not lq and ls == "active":
            turn_ui_cache["empty_list_count"] = int(turn_ui_cache.get("empty_list_count", 0)) + 1
    elif name == "see_screen":
        turn_ui_cache["last_list_sig"] = None
        turn_ui_cache["empty_list_count"] = 0
        if img_b64 and res.get("ok"):
            turn_ui_cache["fresh_ready_ts"] = _time.monotonic()
            turn_ui_cache["fresh_ready_win"] = str(res.get("active_window") or "")
            turn_ui_cache["had_tags_and_elems"] = bool(res.get("tags") and res.get("visible_elements") is not None)
    elif name in _UI_MUTATION_CACHE_TOOLS:
        turn_ui_cache["last_list_sig"] = None
        turn_ui_cache["empty_list_count"] = 0
        if res.get("ok") and img_b64 and not res.get("still_opening"):
            turn_ui_cache["fresh_ready_ts"] = _time.monotonic()
            turn_ui_cache["fresh_ready_win"] = str(res.get("active_window") or "")
            turn_ui_cache["had_tags_and_elems"] = bool(res.get("tags") and res.get("visible_elements") is not None)
        if name == "click_ui_element" and res.get("ok") and (res.get("seat_map_canvas_ready") or res.get("waited_for_canvas")):
            turn_ui_cache["seat_nav_ts"] = _time.monotonic()


def _is_dup_sentence(s_norm: str, seen_history: list[tuple[str, float]], now_t: float, window_s: float) -> bool:
    for prev_norm, ts in seen_history:
        if (now_t - ts) >= window_s:
            continue
        if s_norm == prev_norm or (len(s_norm) >= 12 and prev_norm.startswith(s_norm)):
            return True
        if len(s_norm) >= 24 and len(prev_norm) >= 24 and _SeqMatcher(None, s_norm, prev_norm).ratio() >= 0.88:
            return True
    return False


def dedupe_reply_sentences(
    text: str,
    recent_replies: list[tuple[str, float]] | None = None,
    now_t: float | None = None,
    window_s: float = 15.0,
    *,
    is_final: bool = False,
    stream_started: bool = False,
) -> tuple[str, str]:
    """Remove duplicate sentences within a reply or repeated from recent_replies; return (kept_text, visible_text)."""
    t_now = _time.monotonic() if now_t is None else float(now_t)
    raw = (text or "").strip()
    if not raw:
        return "", ""
    parts = [p.strip() for p in _SENT_SPLIT_RE.split(raw) if p.strip()]
    ends_sent = raw[-1] in ".!?।"
    completed = parts if ends_sent else parts[:-1]
    tail = "" if ends_sent else (parts[-1] if parts else "")
    seen_history: list[tuple[str, float]] = [(n, t) for n, t in (recent_replies or ()) if (t_now - t) < window_s]
    kept: list[str] = []
    for idx, sent in enumerate(completed):
        s_norm = " ".join(sent.split()).lower()
        if not s_norm:
            continue
        protect_live_first = idx == 0 and stream_started and not is_final and not tail and len(completed) == 1
        if not protect_live_first and (kept or not stream_started):
            if _is_dup_sentence(s_norm, seen_history, t_now, window_s):
                continue
        kept.append(sent)
        seen_history.append((s_norm, t_now))
    kept_text = " ".join(kept + ([tail] if tail else [])).strip()
    if kept and tail and not is_final:
        tail_c = " ".join(tail.replace("i've", "i have").replace("it's", "it is").split()).lower()
        if len(tail_c) >= 2 and any(
            " ".join(str(pn or "").replace("i've", "i have").replace("it's", "it is").split()).lower().startswith(tail_c)
            for pn, _ in seen_history
        ):
            return kept_text, " ".join(kept).strip()
    return kept_text, kept_text

def _resolve_youtube_shortcut(_dj, 
    action: str,
    seconds: float | None = None,
    percent: float | None = None,
    steps: int | None = None,
) -> tuple[list[str], int] | None:
    """Map a YouTube playback/navigation action to (keys, repeat)."""
    act = str(action or "").strip().lower().replace(" ", "_").replace("-", "_")
    if act in ("forward", "skip_forward", "fast_forward", "seek_forward", "jump_forward", "skip_ahead", "jump_ahead", "move_forward", "go_forward"):
        secs = 10.0 if seconds is None else max(5.0, float(seconds))
        if abs(secs - 5.0) < 0.5:
            return ["right"], 1
        return ["l"], max(1, min(60, int(round(secs / 10.0))))
    if act in ("rewind", "skip_back", "back", "seek_back", "backward", "jump_back", "jump_backward", "skip_backward", "move_back", "go_back"):
        secs = 10.0 if seconds is None else max(5.0, float(seconds))
        if abs(secs - 5.0) < 0.5:
            return ["left"], 1
        return ["j"], max(1, min(60, int(round(secs / 10.0))))
    if act == "jump_percent":
        pct = 0 if percent is None else max(0, min(90, int(percent)))
        digit = str(pct // 10)
        return [digit], 1
    keys = _dj._YOUTUBE_SIMPLE_SHORTCUTS.get(act)
    if not keys:
        return None
    if act in ("volume_up", "volume_down"):
        rep = max(1, min(20, int(steps or 2)))
    elif act in ("speed_up", "faster", "slow_down", "slower"):
        rep = max(1, min(8, int(steps or 1)))
    else:
        rep = 1
    return list(keys), rep


def _collect_smart_snip_uia_boxes(_dj) -> list[dict]:
    """Collect visible UIA element bounding boxes in the active window/document for target snipping."""
    out: list[dict] = []
    seen: set[tuple[str, int, int, int, int]] = set()
    try:
        with _dj.auto.UIAutomationInitializerInThread():
            import uiautomation.uiautomation as _u

            root = _dj._uia_root("active")
            if not root or not root.Exists(0, 0):
                return out
            doc = _dj._browser_document_root(root) if hasattr(_dj, "_browser_document_root") else None
            sr = doc if doc is not None else root
            raw_el = getattr(sr, "Element", None)
            if raw_el is None or not hasattr(raw_el, "FindAllBuildCache"):
                return out
            uia = _u._AutomationClient.instance().IUIAutomation
            ct_names = (
                "ImageControl",
                "HyperlinkControl",
                "ButtonControl",
                "TextControl",
                "ListItemControl",
                "DataItemControl",
                "GroupControl",
            )
            ct_ids = [getattr(_u.ControlType, t) for t in ct_names if hasattr(_u.ControlType, t)]
            if not ct_ids:
                return out
            cond_ct = uia.CreateOrConditionFromArray(
                [uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, cid) for cid in ct_ids]
            )
            cond = uia.CreateAndCondition(
                cond_ct,
                uia.CreatePropertyCondition(_u.PropertyId.IsOffscreenProperty, False),
            )
            cr = uia.CreateCacheRequest()
            cr.AddProperty(_u.PropertyId.NameProperty)
            cr.AddProperty(_u.PropertyId.ControlTypeProperty)
            cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
            arr = raw_el.FindAllBuildCache(4, cond, cr)
            n = min(int(arr.Length or 0), 1200) if arr else 0
            for i in range(n):
                try:
                    el = arr.GetElement(i)
                    rc = el.CachedBoundingRectangle
                    if not rc or (rc.right - rc.left) <= 4 or (rc.bottom - rc.top) <= 4:
                        continue
                    ct = _u.ControlTypeNames.get(el.CachedControlType, "").replace("Control", "")
                    nm = " ".join((el.CachedName or "").split())
                    if not nm and ct not in ("Image", "Hyperlink", "Group", "Custom"):
                        continue
                    box_t = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                    key = (ct, box_t[0] // 4, box_t[1] // 4, box_t[2] // 4, box_t[3] // 4)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({"name": nm, "type": ct, "box": box_t})
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _infer_snip_params_from_utterance(mode: str, target: str, utterance: str) -> tuple[str, str]:
    """Safely fill missing target or thumbnail mode when user named an explicit thumbnail/card in utterance."""
    import re as _re_sn

    utt = " ".join(str(utterance or "").strip().split())
    utt_low = utt.lower()
    m_out = mode
    t_out = target
    wants_thumb = bool(_re_sn.search(r"\b(?:thumbnail|thumb|image|photo|pic|picture|poster|cover|avatar)\b", utt_low))
    if wants_thumb and m_out in ("auto", "card"):
        m_out = "thumbnail"
    if not t_out and utt_low:
        m = _re_sn.search(
            r"\b(?:crop|snip|cut|capture)\s+(?:out\s+)?(?:only\s+)?(?:the\s+)?(.+?)\s+(?:thumbnail|thumb|image|photo|pic|picture|card|poster|chart|video)\b",
            utt_low,
        )
        if m:
            cand = _re_sn.sub(r"^(?:this|that|my|the)\s+", "", m.group(1).strip(" ,.!?\"'")).strip()
            if cand and cand not in ("screen", "window", "page", "current", "whole", "entire", "full"):
                t_out = cand
    return m_out, t_out


def _dispatch_tool(_dj, name, args):
    """Execute a desktop tool safely. Returns (response_dict, optional_jpeg_b64)."""
    pass
    if name not in ("list_open_windows", "list_ui_elements", "see_screen", "click_tag"):
        _dj._invalidate_som_tags()
    if name == "youtube_control":
        return _dj._youtube_control(
            action=str(args.get("action") or ""),
            seconds=args.get("seconds"),
            percent=args.get("percent"),
            steps=args.get("steps"),
        )
    if name == "set_operating_mode":
        return _dj.set_operating_mode(str(args.get("mode") or "")), None
    if name == "pause_goal":
        if not _dj.GOAL_ACTIVE.is_set():
            return {"ok": False, "error": "No active goal to pause."}, None
        return _dj.pause_active_goal(str(args.get("reason") or "paused on request")), None
    if name == "resume_goal":
        return _dj.resume_active_goal(), None
    if name == "set_auto_next":
        return _dj.set_auto_next_reels(bool(args.get("enabled", True))), None
    if name == "get_operating_mode":
        cur_m = _dj.get_operating_mode()
        return {
            "ok": True,
            "mode": cur_m,
            "label": _dj.modes_mod.MODE_LABELS.get(cur_m, cur_m),
            "description": _dj.modes_mod.MODE_DESCRIPTIONS.get(cur_m, ""),
        }, None
    if name == "quit_jarvis":
        _dj.APP_EXIT.set()
        return {"ok": True, "terminating": True}, None
    if name == "watch_chat":
        contact = str(args.get("contact") or "").strip()
        goal = str(args.get("goal") or "").strip()
        if not contact or not goal:
            return {"ok": False, "error": "Both 'contact' and 'goal' are required."}, None
        wres = _dj.start_watch_chat(
            contact=contact,
            goal=goal,
            stop_condition=str(args.get("stop_condition") or ""),
            opening_message=str(args.get("opening_message") or ""),
            max_replies=int(args["max_replies"]) if args.get("max_replies") is not None else 0,
            max_minutes=float(args.get("max_minutes") or 15.0),
            poll_seconds=float(args.get("poll_seconds") or 1.0),
            tone=str(args.get("tone") or ""),
            quiet_hours=str(args.get("quiet_hours") or ""),
            replace_all=bool(args.get("replace_all", False)),
        )
        return wres, None
    if name == "stop_watching":
        target_c = str(args.get("contact") or "").strip()
        was_active = _dj.WATCH_ACTIVE.is_set()
        stopped = _dj.cancel_watch_chat("User called stop_watching", contact=target_c)
        return {"ok": True, "status": "stopped" if (was_active or stopped) else "idle", "stopped": stopped, "remaining": [j["contact"] for j in _dj.active_watch_contacts()]}, None
    if name == "send_chat_message":
        contact = str(args.get("contact") or "").strip()
        message = str(args.get("message") or "")
        if not contact or not message:
            return {"ok": False, "error": "Both 'contact' and 'message' are required."}, None
        return _dj._send_chat_message_fast(
            contact=contact,
            message=message,
            app=str(args.get("app") or "whatsapp"),
            send=bool(args.get("send", True)),
        )
    if name == "delete_chat_message":
        try:
            del_count = max(1, min(20, int(args.get("count") or 1)))
        except (TypeError, ValueError):
            del_count = 1
        return _dj._delete_chat_message_fast(
            message=str(args.get("message") or "last"),
            scope=str(args.get("scope") or "me"),
            contact=str(args.get("contact") or ""),
            app=str(args.get("app") or "whatsapp"),
            count=del_count,
        )
    if name == "whatsapp_digest":
        return _dj.get_unread_whatsapp_digest(
            filter_file_requests=bool(args.get("filter_file_requests", False)),
            max_items=int(args.get("max_items") or 20),
        ), None
    if name == "app_audio":
        import audio_mixer
        return audio_mixer.run_app_audio(args), None
    if name == "memory_vault":
        import memory_graph
        try:
            keys_mv = _dj.load_gemini_keys()
        except Exception:
            keys_mv = []
        models_mv = list(dict.fromkeys(list(_dj._get_fast_models()) + list(_dj._get_planner_models())))
        return (
            memory_graph.run_memory_vault(
                args,
                gemini_keys=keys_mv,
                gemini_models=models_mv,
                status_cb=lambda m, **_kw: print(f"[MEMORY] {m}", flush=True),
            ),
            None,
        )
    if name == "smart_snip":
        import smart_snip
        snip_mode = str(args.get("mode") or "auto").strip().lower()
        snip_target = str(args.get("target") or "").strip()
        snip_box = args.get("box") if args.get("box") is not None else args.get("region")
        if not snip_box:
            snip_mode, snip_target = _infer_snip_params_from_utterance(
                snip_mode, snip_target, getattr(_dj, "_LAST_USER_TEXT", "")
            )
        snip_folder = str(args.get("folder") or "").strip()
        snip_file = str(args.get("filename") or "").strip()
        snip_clip = bool(args.get("copy_clipboard", True))

        def _snip_ocr_lines(im):
            try:
                _dj._ensure_ocr_worker(ready_timeout=3.5)
            except Exception:
                pass
            return _dj._ocr_extract_lines(img=im, timeout=2.5)

        snip_res, snip_img = smart_snip.snip_region(
            mode=snip_mode,
            folder=snip_folder,
            filename=snip_file,
            copy_clipboard=snip_clip,
            target=snip_target,
            box=snip_box,
            uia_boxes_fn=lambda: _collect_smart_snip_uia_boxes(_dj),
            ocr_lines_fn=_snip_ocr_lines,
        )
        if not snip_res.get("ok"):
            return snip_res, None
        snipped_path = str(snip_res.get("path") or "")
        dest_app = str(args.get("app") or args.get("destination") or "").strip()
        dest_contact = str(args.get("contact") or "").strip()
        if not dest_app and dest_contact:
            dest_app = "whatsapp"
        want_open = bool(args.get("open", False)) and not dest_app
        if want_open and snipped_path:
            op_snip = _dj.file_index.INDEX.open_file(snipped_path)
            merged_op = dict(snip_res)
            if isinstance(op_snip, dict):
                merged_op["opened"] = bool(op_snip.get("ok"))
                merged_op["open_result"] = op_snip
                if not op_snip.get("ok"):
                    merged_op["ok"] = False
                    merged_op["error"] = op_snip.get("error", f"Could not open cropped image '{snipped_path}'.")
            return merged_op, snip_img
        if dest_app and snipped_path:
            send_res, send_img = _dj._share_file_verified(
                raw_path=snipped_path,
                contact=dest_contact,
                app=dest_app if dest_app.lower() != "active" else "whatsapp",
                caption=str(args.get("caption") or "").strip(),
                send=bool(args.get("send", True)),
            )
            merged = dict(snip_res)
            if isinstance(send_res, dict):
                merged["send_result"] = send_res
                merged["sent"] = bool(send_res.get("ok"))
                if not send_res.get("ok"):
                    merged["ok"] = False
                    merged["error"] = send_res.get("error", "Could not send snipped image.")
                    merged["snipped_path"] = snipped_path
            return merged, (send_img or snip_img)
        return snip_res, snip_img
    if name == "smart_write":
        import smart_writer
        sw_inst = str(args.get("instruction") or "").strip()
        sw_text = str(args.get("text") or "")
        sw_source = str(args.get("source") or "auto").strip().lower()
        sw_mode = str(args.get("mode") or "auto").strip().lower()
        sw_tone = str(args.get("tone") or "").strip()
        sw_dest = str(args.get("destination") or "active").strip().lower()
        sw_replace = args.get("replace")
        sw_screen = bool(args.get("include_screen", False))
        try:
            keys_sw = _dj.load_gemini_keys()
        except Exception:
            keys_sw = []
        models_sw = list(dict.fromkeys(list(_dj._get_planner_models()) + list(_dj._get_fast_models())))
        return (
            smart_writer.smart_write(
                instruction=sw_inst,
                text=sw_text,
                source=sw_source,
                mode=sw_mode,
                tone=sw_tone,
                destination=sw_dest,
                replace=bool(sw_replace) if sw_replace is not None else None,
                include_screen=sw_screen,
                active_title_fn=_dj._active_window_title,
                capture_screen_fn=lambda: _dj.capture_screen_jpeg_b64(grid=False),
                gemini_keys=keys_sw,
                gemini_models=models_sw,
                status_cb=lambda m, **_kw: print(f"[WRITER] {m}", flush=True),
                cancel_fn=lambda: bool(_dj.APP_EXIT.is_set() or (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())),
            ),
            None,
        )
    if name == "recall_screen_history":
        import screen_recall
        q_rec = str(args.get("query") or "").strip() or (getattr(_dj, "_LAST_USER_TEXT", "") or "recent screen activity")
        t_ago = args.get("time_ago_minutes")
        w_min = args.get("window_minutes")
        try:
            keys_rec = _dj.load_gemini_keys()
        except Exception:
            keys_rec = []
        models_rec = list(dict.fromkeys(list(_dj._get_fast_models()) + list(_dj._get_planner_models())))

        def _rec_ocr(im, timeout: float = 1.6):
            try:
                _dj._ensure_ocr_worker(ready_timeout=3.0)
            except Exception:
                pass
            lines = _dj._ocr_extract_lines(img=im, timeout=timeout)
            return "\n".join(str(ln.get("t") or "") for ln in (lines or []) if ln.get("t"))

        return screen_recall.recall_screen_history(
            query=q_rec,
            time_ago_minutes=float(t_ago) if t_ago is not None else None,
            window_minutes=float(w_min) if w_min is not None else None,
            app_filter=str(args.get("app") or "").strip(),
            reopen=bool(args.get("reopen", False)),
            local_ocr_fn=_rec_ocr,
            gemini_keys=keys_rec,
            model_names=models_rec,
            open_url_fn=lambda u: _dj.run_tool("open_app", {"name": u})[0],
            focus_window_fn=lambda t: _dj.run_tool("focus_window", {"title": t})[0],
        )
    if name == "xray_screen":
        import screen_xray
        q_xr = str(args.get("query") or "").strip() or (getattr(_dj, "_LAST_USER_TEXT", "") or "")
        try:
            keys_xr = _dj.load_gemini_keys()
        except Exception:
            keys_xr = []
        models_xr = list(dict.fromkeys(list(_dj._get_planner_models()) + list(_dj._get_fast_models())))

        def _xr_ocr(im):
            try:
                _dj._ensure_ocr_worker(ready_timeout=3.0)
            except Exception:
                pass
            lines = _dj._ocr_extract_lines(img=im, timeout=1.6)
            return "\n".join(str(ln.get("t") or "") for ln in (lines or []) if ln.get("t"))

        return (
            screen_xray.xray_screen(
                query=q_xr,
                focus=str(args.get("focus") or "").strip(),
                local_ocr_fn=_xr_ocr,
                gemini_keys=keys_xr,
                gemini_models=models_xr,
                status_cb=lambda m, **_kw: print(f"[XRAY] {m}", flush=True),
                total_budget_secs=23.0,
                cancel_fn=lambda: bool(_dj.APP_EXIT.is_set() or (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())),
            ),
            None,
        )
    if name == "transform_and_send_file":
        import os as _os_ft
        import disk_assistant as _da_ft
        import file_transform

        p_t = str(args.get("path") or "").strip()
        fq_t = str(args.get("file_query") or "").strip()
        ft_t = str(args.get("file_type") or "").strip()
        tf_t = str(args.get("time_filter") or "").strip()
        fld_t = str(args.get("folder") or "").strip()
        if p_t and _os_ft.path.isfile(p_t):
            src_best = {"path": p_t, "name": _os_ft.path.basename(p_t)}
        else:
            if not fq_t and not ft_t:
                return {"ok": False, "error": "Specify file_query, file_type, or path to transform."}, None
            src_best, hits_t = _da_ft.find_best_file(query=fq_t, file_type=ft_t, time_filter=tf_t, folder=fld_t)
            if src_best is None:
                return {"ok": False, "error": f"File '{fq_t or ft_t}' not found in allowed folders."}, None
        src_path_t = str(src_best["path"])
        if _da_ft.is_sensitive_file(src_path_t):
            return {"ok": False, "error": "Refused to transform or share a protected sensitive/secret file."}, None
        tr_res = file_transform.transform_file(
            src_path_t,
            target_format=str(args.get("target_format") or "").strip(),
            max_kb=float(args["max_kb"]) if args.get("max_kb") is not None else None,
            pages=str(args.get("pages") or "").strip(),
            max_width=int(args["max_width"]) if args.get("max_width") is not None else None,
            max_height=int(args["max_height"]) if args.get("max_height") is not None else None,
            trim_margins=bool(args.get("trim_margins", False)),
            status_cb=lambda m, **_kw: print(f"[TRANSFORM] {m}", flush=True),
        )
        if not tr_res.get("ok"):
            return tr_res, None
        out_path_t = str(tr_res["output_path"])
        dest_clean = str(args.get("destination") or args.get("app") or "").strip()
        contact_v = str(args.get("contact") or "").strip()
        if not dest_clean and not contact_v:
            return tr_res, None
        if dest_clean.lower() == "active" and not contact_v:
            paste_res, p_img = _dj.run_tool("upload_file", {"path": out_path_t})
            merged_ft = dict(tr_res)
            merged_ft["upload_result"] = paste_res
            return merged_ft, p_img
        s_res, s_img = _dj._share_file_verified(
            raw_path=out_path_t,
            contact=contact_v,
            app=dest_clean or "whatsapp",
            caption=str(args.get("caption") or "").strip(),
            send=bool(args.get("send", True)),
        )
        merged_ft = dict(tr_res)
        if isinstance(s_res, dict):
            merged_ft["send_result"] = s_res
            merged_ft["sent"] = bool(s_res.get("ok"))
            if not s_res.get("ok"):
                merged_ft["ok"] = False
                merged_ft["error"] = s_res.get("error", "Could not send transformed file.")
        return merged_ft, s_img
    if name == "compare_disk_files":
        import folder_qa
        q_qa = str(args.get("question") or "").strip() or (getattr(_dj, "_LAST_USER_TEXT", "") or "")
        files_qa = [str(f).strip() for f in (args.get("files") or []) if str(f).strip()]
        try:
            keys_qa = _dj.load_gemini_keys()
        except Exception:
            keys_qa = []
        models_qa = list(dict.fromkeys(list(_dj._get_fast_models()) + list(_dj._get_planner_models())))

        def _qa_ocr(im, timeout: float = 2.0):
            try:
                _dj._ensure_ocr_worker(ready_timeout=3.0)
            except Exception:
                pass
            lines = _dj._ocr_extract_lines(img=im, timeout=timeout)
            return "\n".join(str(ln.get("t") or "") for ln in (lines or []) if ln.get("t"))

        return (
            folder_qa.answer_multi_doc(
                question=q_qa,
                files=files_qa or None,
                query=str(args.get("query") or "").strip(),
                file_type=str(args.get("file_type") or "").strip(),
                folder=str(args.get("folder") or "").strip(),
                time_filter=str(args.get("time_filter") or "").strip(),
                mode=str(args.get("mode") or "auto").strip().lower(),
                max_files=int(args["max_files"]) if args.get("max_files") is not None else 6,
                local_ocr_fn=_qa_ocr,
                gemini_keys=keys_qa,
                gemini_models=models_qa,
                status_cb=lambda m, **_kw: print(f"[FOLDER_QA] {m}", flush=True),
                cancel_fn=lambda: bool(_dj.APP_EXIT.is_set() or (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())),
            ),
            None,
        )
    if name == "list_installed_apps":
        import re as _re_la
        q_raw = str(args.get("query") or "").strip()
        q_low = " ".join(q_raw.lower().split())
        q_alnum = _re_la.sub(r"[^a-z0-9]+", "", q_low)
        do_refresh = True if args.get("refresh") is None else bool(args.get("refresh"))
        items = _dj._get_start_apps(force_refresh=do_refresh) if do_refresh else _dj._get_start_apps()
        native_apps: list[dict[str, str]] = []
        browser_pwa_apps: list[dict[str, str]] = []
        seen_nat: set[str] = set()
        for app_n, app_t in items:
            low_n = " ".join(str(app_n or "").lower().split())
            if not low_n or low_n.startswith("ms-resource:"):
                continue
            low_alnum = _re_la.sub(r"[^a-z0-9]+", "", low_n)
            if q_low and (q_low not in low_n and (not q_alnum or q_alnum not in low_alnum)):
                continue
            t_low = str(app_t or "").lower()
            is_pwa = any(k in t_low for k in ("chrome._crx", "msedge._crx", "brave._crx", "--app-id="))
            if is_pwa:
                browser_pwa_apps.append({"name": str(app_n), "target": str(app_t)})
            else:
                if low_n in seen_nat:
                    continue
                seen_nat.add(low_n)
                native_apps.append({"name": str(app_n), "target": str(app_t)})
        return {
            "ok": True,
            "query": q_raw,
            "refreshed": do_refresh,
            "native_installed": bool(native_apps),
            "native_apps": native_apps[:40],
            "browser_pwa_apps": browser_pwa_apps[:20],
        }, None
    if name == "create_document":
        import doc_maker
        from PIL import ImageGrab as _IG_dm

        dm_inst = str(args.get("instruction") or "").strip() or (getattr(_dj, "_LAST_USER_TEXT", "") or "")
        dm_fmt = str(args.get("format_type") or "auto").strip().lower()
        dm_send_to = str(args.get("send_to") or "").strip()
        dm_app = str(args.get("app") or "").strip()
        dm_open_raw = args.get("open_file")
        dm_open = bool(dm_open_raw) if dm_open_raw is not None else (not bool(dm_send_to or dm_app))
        try:
            keys_dm = _dj.load_gemini_keys()
        except Exception:
            keys_dm = []
        models_dm = list(dict.fromkeys(list(_dj._get_fast_models()) + list(_dj._get_planner_models())))

        def _dm_screen_ocr() -> list[str]:
            try:
                im_dm = _IG_dm.grab()
                lines_dm = _dj._ocr_extract_lines(img=im_dm, timeout=2.5)
                return [str(ln.get("t") or "").strip() for ln in lines_dm if str(ln.get("t") or "").strip()]
            except Exception:
                return []

        def _dm_file_ocr(im, timeout: float = 2.0) -> str:
            try:
                _dj._ensure_ocr_worker(ready_timeout=3.0)
            except Exception:
                pass
            lines = _dj._ocr_extract_lines(img=im, timeout=timeout)
            return "\n".join(str(ln.get("t") or "") for ln in (lines or []) if ln.get("t"))

        res_dm = doc_maker.create_document(
            instruction=dm_inst,
            format_type=dm_fmt,
            source=str(args.get("source") or "auto").strip().lower(),
            source_query=str(args.get("source_query") or "").strip(),
            source_path=str(args.get("source_path") or "").strip(),
            files=[str(f).strip() for f in (args.get("files") or []) if str(f).strip()] or None,
            folder=str(args.get("folder") or "").strip(),
            time_filter=str(args.get("time_filter") or "").strip(),
            include_screen=bool(args.get("include_screen", False)),
            use_web_search=bool(args.get("use_web_search", False)),
            title=str(args.get("title") or "").strip(),
            theme=str(args.get("theme") or "auto").strip(),
            slide_count=int(args["slide_count"]) if args.get("slide_count") is not None else None,
            tone=str(args.get("tone") or "").strip(),
            output_dir=str(args.get("output_dir") or "").strip(),
            local_ocr_fn=_dm_file_ocr,
            screen_ocr_fn=_dm_screen_ocr,
            capture_screen_fn=lambda: _dj.capture_screen_jpeg_b64(grid=False),
            gemini_keys=keys_dm,
            gemini_models=models_dm,
            open_file=dm_open,
            status_cb=lambda m, **_kw: print(f"[DOC_MAKER] {m}", flush=True) if m else None,
            cancel_fn=lambda: bool(_dj.APP_EXIT.is_set() or (_dj.GOAL_ACTIVE.is_set() and _dj.GOAL_CANCEL.is_set())),
        )
        if res_dm.get("ok") and res_dm.get("path") and (dm_send_to or dm_app):
            s_res, s_img = _dj._share_file_verified(
                raw_path=str(res_dm["path"]),
                contact=dm_send_to,
                app=dm_app or "whatsapp",
                caption="",
                send=True,
            )
            res_dm["shared"] = s_res
            return res_dm, s_img
        return res_dm, None
    if name == "reminder":
        import reminders

        def _rem_ctx_url() -> str:
            try:
                import screen_recall
                return screen_recall._read_foreground_browser_url(_dj._uia_fg_hwnd(), _dj._active_window_title())
            except Exception:
                return ""

        return (
            reminders.run_reminder_tool(
                args,
                context_title_fn=_dj._active_window_title,
                context_url_fn=_rem_ctx_url,
                status_cb=lambda m, **_kw: print(f"[REMINDER] {m}", flush=True) if m else None,
            ),
            None,
        )
    if name == "hologram_files":
        import disk_assistant as _da_h
        import hologram_host

        act_h = str(args.get("action") or "show").strip().lower()
        if act_h in ("close", "hide"):
            return {"ok": True, "action": "close", "closed": hologram_host.close_hologram()}, None
        if act_h in ("next", "right"):
            return {"ok": True, "action": "next", "moved": hologram_host.step_hologram(1)}, None
        if act_h in ("prev", "previous", "left"):
            return {"ok": True, "action": "prev", "moved": hologram_host.step_hologram(-1)}, None
        if act_h == "focus":
            idx_h = max(1, int(args.get("index") or 1))
            return {"ok": True, "action": "focus", "index": idx_h, "moved": hologram_host.focus_hologram(idx_h)}, None
        hq = str(args.get("query") or "").strip()
        hft = str(args.get("file_type") or "").strip()
        htf = str(args.get("time_filter") or "recent").strip()
        hfld = str(args.get("folder") or "").strip()
        hlim = max(1, min(8, int(args.get("limit") or 8)))
        hits_h = _da_h.search_files(query=hq, file_type=hft, time_filter=htf, folder=hfld, limit=hlim)
        if not hits_h and htf == "recent":
            hits_h = _da_h.search_files(query=hq, file_type=hft, time_filter="", folder=hfld, limit=hlim)
        shown_h = hologram_host.show_hologram(
            {
                "action": "show",
                "query": hq,
                "file_type": hft,
                "time_filter": htf,
                "folder": hfld,
                "limit": hlim,
                "matches": [dict(x) for x in hits_h],
            },
            dj=_dj,
        )
        numbered_h = [{"choice": i, "name": x.get("name"), "path": x.get("path"), "ext": x.get("ext")} for i, x in enumerate(hits_h, 1)]
        return {
            "ok": shown_h,
            "action": "show",
            "count": len(numbered_h),
            "hologram_shown": shown_h,
            "matches": numbered_h,
        }, None
    if name == "wait_for_screen":
        return _dj._wait_for_screen_settle(
            max_seconds=float(args.get("max_seconds") or 8.0),
            cancel_event=_dj.GOAL_CANCEL if _dj.GOAL_ACTIVE.is_set() else None,
            kill_seq=int(getattr(_dj, "_KILL_SEQ", 0)),
        )
    if name == "execute_goal":
        goal = str(args.get("goal") or "").strip()
        if not goal:
            return {"ok": False, "error": "Goal description is required."}, None
        raw_ms = args.get("max_steps")
        ms_val = None if raw_ms in (None, "") else int(raw_ms)
        return _dj.execute_goal_loop(goal, max_steps=ms_val)
    if name == "manage_tabs":
        return _dj._run_manage_tabs(args)
    if name == "list_ui_elements":
        scope = "taskbar" if str(args.get("scope") or "active").lower() == "taskbar" else "active"
        query = str(args.get("query") or "").strip()
        items = _dj._collect_ui_elements(scope=scope, max_depth=14, max_items=40 if query else 250, query=query)
        if scope == "active" and "search" in query.lower():
            for se in _dj._find_search_edit(scope="active"):
                if not any(abs(se["cx"] - it["cx"]) <= 35 and abs(se["cy"] - it["cy"]) <= 20 for it in items):
                    items.insert(0, se)
        via = "uia"
        q_low_arg = query.strip().lower()
        skip_query_ocr = q_low_arg in ("search", "close", "pause", "play", "resume", "fullscreen", "full screen", "audio", "mute", "unmute", "volume")
        if query and not items and scope == "active" and not skip_query_ocr:
            ocr_items = _dj._find_ocr_matches(query)[:40]
            if ocr_items:
                items = ocr_items
                via = "ocr"
        res = {
            "ok": True,
            "scope": scope,
            "query": query,
            "active_window": _dj._active_window_title(),
            "count": len(items := _dedupe_spatial_candidates(items, radius_px=32)),
            "elements": _dj._format_ui_items(items),
        }
        if via == "ocr":
            res["via"] = "ocr"
        return res, None

    if name == "click_ui_element":
        target = str(args.get("name") or "").strip().lower()
        scope = "taskbar" if str(args.get("scope") or "active").lower() == "taskbar" else "active"
        if not target:
            return {"ok": False, "error": "Element name is required."}, None

        # Direct native Windows #32770 File Open dialog resolver (WhatsApp, Gmail, Discord, Chrome, PowerPoint, etc.).
        if scope == "active" and not args.get("_explore_exact"):
            dlg_out = _dj._try_submit_file_open_dialog(
                str(args.get("name") or ""),
                verify_fn=lambda res: _dj._verify_after_action(res, delay=0.28),
            )
            if dlg_out is not None:
                return dlg_out

        sp_fast_hit = None
        if (
            scope == "active"
            and not args.get("_explore_exact")
            and str(args.get("button", "left")).lower() == "left"
            and not args.get("double")
            and target.startswith(("play ", "pause "))
        ):
            _win_pre = _dj._active_window_title()
            if "spotify" in _win_pre.lower():
                sp_fast_hit = _lookup_spotify_exact_button(_dj, target, _win_pre, scope=scope)
        candidates = [sp_fast_hit] if sp_fast_hit is not None else _dj._find_ui_elements_by_name(target, scope=scope)
        if args.get("_explore_exact"):
            candidates = [e for e in candidates if e["name"].casefold().strip() == target.casefold()
                          and e["type"] in ("Button","MenuItem")]
            if len(candidates) != 1:
                return {"ok":False, "error":"Menu trigger changed or is ambiguous."}, None
            item = candidates[0]
            return _dj._perform_xy_click(item["cx"], item["cy"], extra={
                "via":"explore", "clicked":item["name"], "label":item["name"], "type":item["type"]})
        win_low = _dj._active_window_title().lower()
        is_wa = scope == "active" and "whatsapp" in win_low
        is_split_chat = scope == "active" and any(k in win_low for k in _dj._SPLIT_CHAT_APP_HINTS)
        is_spotify = scope == "active" and "spotify" in win_low
        cleared_search_fallback = False

        def _is_non_compose_search_edit(c: dict, sw_v: int, sh_v: int) -> bool:
            if c["type"] not in ("Edit", "ComboBox"):
                return False
            low_c = c["name"].lower()
            if any(w in low_c for w in _dj._COMPOSE_INPUT_EXCLUDE_WORDS) or low_c == "message":
                return False
            if is_split_chat and not (0 < c["cx"] < sw_v * 0.48 and 0 < c["cy"] < sh_v * 0.45):
                return False
            return True

        if scope == "active" and (target in _dj._SEARCH_BOX_EXPLICIT_TARGETS or target in ("search", "search box", "search bar") or is_split_chat):
            sw_s, sh_s = _dj.pyautogui.size()
            search_aliases = {
                "status": ("updates",),
                "updates": ("status",),
                "communities": ("community",),
                "search or start a new chat": ("search input textbox", "search name or number"),
                "search name or number": ("search input textbox", "search or start a new chat"),
                "search name, number or @username": ("search or start a new chat", "search input textbox", "search name or number"),
                "search messages": ("search", "search conversations", "search people"),
                "search": (
                    ("what do you want to play?", "what do you want to play", "search input textbox")
                    if is_spotify
                    else ("search or start a new chat", "search input textbox", "search name or number", "search messages", "movies, shows and more")
                ),
            }.get(target, ())
            if target in _dj._SEARCH_BOX_EXPLICIT_TARGETS or target in ("search", "search box", "search bar"):
                matching_edits = [c for c in candidates if _is_non_compose_search_edit(c, sw_s, sh_s)]
                if not matching_edits and search_aliases:
                    alias_hits = _dj._find_any_ui_elements(search_aliases, scope=scope, pref_types=("Edit", "ComboBox"))
                    matching_edits = [c for c in alias_hits if _is_non_compose_search_edit(c, sw_s, sh_s)]
                if matching_edits:
                    matching_edits.sort(
                        key=lambda h: (
                            0 if h["name"].lower() == target else (1 if target in h["name"].lower() else 2),
                            0 if (is_split_chat and h["cx"] < sw_s * 0.38 and h["cy"] >= sh_s * 0.11) else (1 if is_split_chat else 0),
                            h["cy"],
                            h["cx"],
                        )
                    )
                    candidates = matching_edits[:1]
                else:
                    # On search pages (e.g. Hotstar Search), prefer an already-open Edit search box over clicking a sidebar Search tab/button again.
                    page_edits = _dj._find_search_edit(scope=scope, split_sidebar=is_wa or is_split_chat)
                    if page_edits:
                        candidates = page_edits
            elif not candidates:
                candidates = _dj._find_any_ui_elements(search_aliases, scope=scope, pref_types=("Edit", "ComboBox", "TabItem", "Button"))
                if not candidates and is_split_chat and target == "search":
                    candidates = _dj._find_search_edit(scope=scope, split_sidebar=True)

        if not candidates and scope == "active" and target in _dj._CLEAR_SEARCH_TARGETS:
            candidates = _dj._find_search_edit(scope=scope, split_sidebar=is_wa or is_split_chat)
            cleared_search_fallback = bool(candidates)

        is_chrome_or_action = (
            target in _dj._NON_ITEM_CHROME_TARGETS
            or any(k in target for k in _dj._SEARCH_INPUT_HINTS)
            or any(w in target for w in _dj._COMPOSE_INPUT_EXCLUDE_WORDS)
            or target == "message"
            or target.startswith("message...")
        )
        if candidates and scope == "active" and not is_chrome_or_action:
            sw_f, sh_f = _dj.pyautogui.size()

            def _is_search_echo(c: dict) -> bool:
                low_c = c["name"].lower()
                if c["type"] in ("Edit", "ComboBox"):
                    if any(k in low_c for k in _dj._SEARCH_INPUT_HINTS) or is_split_chat:
                        return True
                    if _dj._LAST_SEARCH_TYPED and (_dj._LAST_SEARCH_TYPED in low_c or low_c in _dj._LAST_SEARCH_TYPED):
                        return True
                if (
                    _dj._LAST_SEARCH_TYPED
                    and c["cy"] < int(sh_f * 0.21)
                    and (_dj._LAST_SEARCH_TYPED in target or target in _dj._LAST_SEARCH_TYPED)
                    and (_dj._LAST_SEARCH_TYPED in low_c or low_c in _dj._LAST_SEARCH_TYPED)
                ):
                    return True
                return False

            non_echo = [c for c in candidates if not _is_search_echo(c)]
            if is_split_chat:
                if non_echo:
                    sidebar_hits = [
                        c for c in non_echo
                        if 0 < c["cx"] < int(sw_f * 0.48) and c["cy"] >= int(sh_f * 0.20)
                    ]
                    if sidebar_hits:
                        candidates = sidebar_hits
                    else:
                        candidates = [
                            c for c in non_echo
                            if not (0 < c["cx"] < int(sw_f * 0.48) and c["cy"] < int(sh_f * 0.20))
                        ]
                else:
                    candidates = []
            elif len(non_echo) != len(candidates):
                candidates = non_echo
        bare_play_targets = {"play", "play song", "play track", "play music", "play top result"}
        recent_sp_query = (
            _dj._LAST_SEARCH_TYPED
            if (is_spotify and target in bare_play_targets and _dj._LAST_SEARCH_TYPED and (_dj.time.monotonic() - _dj._LAST_SEARCH_TYPED_TS) < 25.0)
            else ""
        )
        play_query_target = recent_sp_query or target
        if (
            is_spotify
            and str(args.get("button", "left")).lower() == "left"
            and not args.get("double")
            and (
                bool(recent_sp_query)
                or (
                    not is_chrome_or_action
                    and not target.startswith(("play ", "pause", "stop", "open ", "view ", "show ", "like", "save", "add ", "follow", "share", "copy"))
                    and (not candidates or not any(c["type"] == "Button" for c in candidates))
                )
            )
        ):
            _, sh_sp = _dj.pyautogui.size()
            play_hits = _dj._find_ui_elements_by_name(f"play {play_query_target}", scope=scope)
            valid_play = [
                h for h in play_hits
                if h["name"].lower().startswith(("play ", "play\xa0"))
                and _dj._spotify_tokens_match(play_query_target, h["name"])
            ]
            main_play = [h for h in valid_play if h["cy"] < int(sh_sp * 0.80)]
            if main_play:
                valid_play = main_play
            play_btns = _dj._sort_ui_reading_order([h for h in valid_play if h["type"] == "Button"])
            play_rows = _dj._sort_ui_reading_order([h for h in valid_play if h["type"] in ("DataItem", "ListItem", "TableItem")])
            if not play_btns and not play_rows and candidates and not recent_sp_query:
                try:
                    sw_c, sh_c = _dj.pyautogui.size()
                    card_cand = next(
                        (c for c in candidates if 0.16 * sw_c < c["cx"] < 0.90 * sw_c and 0.14 * sh_c < c["cy"] < 0.80 * sh_c),
                        None,
                    )
                    if card_cand is not None:
                        with _dj.auto.UIAutomationInitializerInThread():
                            r_sp = _dj._uia_root(scope)
                            if r_sp and r_sp.Exists(0, 0):
                                d_sp = _dj._browser_document_root(r_sp) or r_sp
                                h_btns = _dj._uia_find_all_cached(d_sp, ("ButtonControl",), allow_offscreen_in_view=True) or []
                                near_btns = [
                                    {"name": cn, "type": "Button", "cx": bx, "cy": by, "_hover_only": True}
                                    for cn, _, bx, by in h_btns
                                    if cn.lower().startswith(("play ", "play\xa0"))
                                    and by < int(sh_c * 0.80)
                                    and abs(bx - card_cand["cx"]) <= 320
                                    and abs(by - card_cand["cy"]) <= 150
                                ]
                                if near_btns:
                                    play_btns = _dj._sort_ui_reading_order(near_btns)
                except Exception:
                    pass
            if play_btns:
                if args.get("index") is not None:
                    try:
                        idx_p = int(float(args["index"]))
                    except (TypeError, ValueError):
                        idx_p = 1
                    candidates = [play_btns[idx_p - 1] if 1 <= idx_p <= len(play_btns) else play_btns[0]]
                else:
                    candidates = play_btns
            elif play_rows:
                if args.get("index") is not None:
                    try:
                        idx_r = int(float(args["index"]))
                    except (TypeError, ValueError):
                        idx_r = 1
                    candidates = [play_rows[idx_r - 1] if 1 <= idx_r <= len(play_rows) else play_rows[0]]
                else:
                    candidates = play_rows[:1]
        is_close_req = (
            target in _dj._CLOSE_OVERLAY_TARGETS
            or (target.startswith("close ") and not target.startswith("close window") and "tab" not in target)
            or target.startswith("dismiss ")
        )
        exited_fs_for_close = False
        if is_close_req and scope == "active" and _dj._is_browser_fullscreen(scope=scope):
            _dj.pyautogui.press("escape")
            _dj.time.sleep(0.24)
            exited_fs_for_close = True
            if _dj._is_browser_fullscreen(scope=scope):
                for efs in ("exit full screen", "exit fullscreen"):
                    efs_hits = _dj._find_ui_elements_by_name(efs, scope=scope)
                    if efs_hits:
                        _dj.pyautogui.moveTo(efs_hits[0]["cx"], efs_hits[0]["cy"], duration=0.03)
                        if efs_hits[0].get("_hover_only"):
                            _dj.time.sleep(0.12)
                        _dj.pyautogui.click(efs_hits[0]["cx"], efs_hits[0]["cy"], button="left")
                        _dj.time.sleep(0.24)
                        break
            candidates = _dj._find_ui_elements_by_name(target, scope=scope)
        via_back_fallback = False
        is_back_req = target in ("back", "go back", "previous page", "←", "‹")
        if not candidates and is_close_req:
            close_aliases = tuple(q for q in ("close", "close this view", "dismiss", "exit player", "✕", "×") if q != target)
            candidates = _dj._find_any_ui_elements(close_aliases, scope=scope)
            if not candidates and scope == "active":
                v_area = _dj._find_video_click_target(scope=scope)
                if v_area:
                    _dj.pyautogui.moveTo(v_area[0]["cx"], v_area[0]["cy"], duration=0.04)
                    _dj.time.sleep(0.24)
                    candidates = _dj._find_any_ui_elements(("close", "close this view", "dismiss", "exit player", "✕", "×"), scope=scope)
            if not candidates and scope == "active":
                _, sh_b = _dj.pyautogui.size()
                back_hits = _dj._find_any_ui_elements(("back", "go back", "back to", "previous page", "←", "‹"), scope=scope)
                if back_hits:
                    top_hits = [c for c in back_hits if c["cy"] < int(sh_b * 0.45)]
                    candidates = top_hits or back_hits
                    via_back_fallback = True
        if not candidates and scope == "active" and is_back_req and any(v in win_low for v in _dj._VIDEO_SITE_HINTS):
            v_area = _dj._find_video_click_target(scope=scope)
            if v_area:
                _dj.pyautogui.moveTo(v_area[0]["cx"], v_area[0]["cy"], duration=0.04)
                _dj.time.sleep(0.24)
                candidates = _dj._find_any_ui_elements(("back", "go back", "back to", "←", "‹"), scope=scope)
        has_slider_arg = args.get("adjust") is not None or args.get("percent") is not None
        adj_low = str(args.get("adjust") or "").strip().lower()
        is_audio_req = any(w in target for w in _dj._AUDIO_CONTROL_WORDS) or has_slider_arg
        want_mute = (
            adj_low in ("min", "mute", "0") and args.get("percent") is None
        ) or ("mute" in target and "unmute" not in target and "muted" not in target)
        want_up = (
            adj_low in ("up", "max", "raise", "increase", "higher", "full")
            or (args.get("percent") is not None and float(args.get("percent")) > 0)
        )
        want_slider = (has_slider_arg or "volume" in target or "slider" in target) and not want_mute
        if scope == "active" and adj_low in ("min", "mute", "0") and args.get("percent") is None and is_audio_req:
            mute_btn = _dj._find_active_mute_button(scope=scope)
            if mute_btn is not None:
                candidates = [mute_btn]
        if not candidates and scope == "active" and is_audio_req:
            candidates = _dj._find_related_audio_candidates(target, want_slider=want_slider, want_up=want_up, scope=scope, want_mute=want_mute)
        via_ocr = False
        via_video = False
        is_fullscreen_req = target in _dj._FULLSCREEN_TARGETS
        if not candidates and scope == "active" and is_fullscreen_req:
            fs_aliases = tuple(a for a in ("fullscreen", "full screen", "enter full screen", "enter fullscreen", "exit full screen", "toggle fullscreen") if a != target)
            candidates = _dj._find_any_ui_elements(fs_aliases, scope=scope)
            if not candidates:
                v_area = _dj._find_video_click_target(scope=scope)
                if v_area:
                    _dj.pyautogui.moveTo(v_area[0]["cx"], v_area[0]["cy"], duration=0.04)
                    _dj.time.sleep(0.18)
                    candidates = _dj._find_any_ui_elements(("fullscreen", "full screen", "enter full screen", "enter fullscreen", "exit full screen"), scope=scope)
        is_pause_req = target in _dj._VIDEO_PAUSE_TARGETS
        is_play_req = target in _dj._VIDEO_PLAY_TARGETS
        if not candidates and scope == "active" and (is_pause_req or is_play_req):
            short_alias = "pause" if is_pause_req else "play"
            if target != short_alias:
                alias_hits = _dj._find_ui_elements_by_name(short_alias, scope=scope)
                btn_hits = [c for c in alias_hits if c["type"] in ("Button", "MenuItem")]
                candidates = btn_hits or alias_hits
        if not candidates and scope == "active" and (is_pause_req or is_play_req):
            win_low = _dj._active_window_title().lower()
            if is_pause_req:
                p_btn, r_btn = _dj._inspect_player_play_pause(scope=scope, allow_hover=any(v in win_low for v in _dj._VIDEO_SITE_HINTS))
                if p_btn is not None:
                    candidates = [p_btn]
                elif r_btn is not None:
                    return {
                        "ok": True,
                        "already_paused": True,
                        "note": "Video is already paused (Play button is visible); skipped clicking the video so it won't resume.",
                    }, _dj.capture_screen_jpeg_b64(grid=True)
            elif is_play_req and not is_spotify:
                p_btn, r_btn = _dj._inspect_player_play_pause(scope=scope, allow_hover=any(v in win_low for v in _dj._VIDEO_SITE_HINTS))
                if r_btn is not None:
                    candidates = [r_btn]
                elif p_btn is not None:
                    auto_fs = _auto_fullscreen_video_if_needed(_dj, _dj._active_window_title(), scope=scope)
                    out_ap = {
                        "ok": True,
                        "already_playing": True,
                        "note": "Video is already playing (Pause button is visible); skipped toggling so it stays playing.",
                    }
                    if auto_fs:
                        out_ap["auto_fullscreen"] = True
                        out_ap["note"] = "Video was already playing; switched to fullscreen."
                    return out_ap, _dj.capture_screen_jpeg_b64(grid=True)
            if not candidates and (
                target not in ("pause", "play", "resume")
                or any(v in win_low for v in _dj._VIDEO_SITE_HINTS)
                or _dj._is_browser_fullscreen(scope=scope)
            ):
                if is_pause_req and _dj._LAST_MEDIA_INTENT == "pause" and (_dj.time.monotonic() - _dj._LAST_PAUSE_ACTION_TS) < 6.0:
                    return {
                        "ok": True,
                        "already_paused": True,
                        "note": "Video was already paused moments ago; skipped toggling the video frame so playback does not resume.",
                    }, _dj.capture_screen_jpeg_b64(grid=True)
                if is_play_req and _dj._LAST_MEDIA_INTENT == "play" and (_dj.time.monotonic() - _dj._LAST_PLAY_ACTION_TS) < 6.0:
                    return {
                        "ok": True,
                        "already_playing": True,
                        "note": "Video was already resumed moments ago; skipped toggling the video frame again.",
                    }, _dj.capture_screen_jpeg_b64(grid=True)
                v_hits = _dj._find_video_click_target(scope=scope)
                if v_hits:
                    candidates = v_hits
                    via_video = True
        skip_ocr_target = (
            is_pause_req
            or is_play_req
            or is_close_req
            or is_fullscreen_req
            or is_audio_req
            or target in ("search", "search box", "search bar", "x", "✕", "×", "✖")
        )
        if not candidates and scope == "active" and not skip_ocr_target:
            ocr_hits = _dj._find_ocr_matches(target)
            if ocr_hits and not is_chrome_or_action:
                sw_o, sh_o = _dj.pyautogui.size()
                if is_split_chat:
                    ocr_hits = [h for h in ocr_hits if h["cy"] >= int(sh_o * 0.21)]
                    left_ocr = [h for h in ocr_hits if h["cx"] < int(sw_o * 0.48)]
                    if left_ocr:
                        ocr_hits = left_ocr
                elif _dj._LAST_SEARCH_TYPED and (_dj._LAST_SEARCH_TYPED in target or target in _dj._LAST_SEARCH_TYPED):
                    below_hdr = [h for h in ocr_hits if h["cy"] >= int(sh_o * 0.20)]
                    if below_hdr:
                        ocr_hits = below_hdr
            if ocr_hits:
                candidates = ocr_hits
                via_ocr = True

        if not candidates:
            sw, _ = _dj.pyautogui.size()
            avail = _dj._collect_ui_elements(scope=scope, max_depth=14, max_items=60)
            action_types = {"Button", "TabItem", "Edit", "ComboBox", "MenuItem", "Slider", "CheckBox", "RadioButton"}
            avail.sort(key=lambda e: (0 if e["type"] in action_types else 1, 0 if e["cx"] >= sw * 0.18 else 1))
            som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
            som_tags = _dj.get_som_tags_summary()
            err_payload = {
                "ok": False,
                "active_window": _dj._active_window_title(),
                "error": f"'{target}' is missing in this view. Use execute_goal with the full original request to explore other paths.",
                "not_found": True,
                "available_elements": _dj._format_ui_items(avail, limit=40),
            }
            if som_tags:
                err_payload["tags"] = som_tags
            if "search" in target and scope == "active":
                hdr_icons = [
                    t for t in (som_tags or [])
                    if t["xy"][1] < 280
                    and t["type"] in ("Hyperlink", "Button", "Image")
                    and ("icon)" in t["name"].lower() or "search" in t["name"].lower())
                ]
                if not hdr_icons:
                    hdr_icons = [
                        t for t in (som_tags or [])
                        if t["xy"][1] < 280 and t["xy"][0] >= 550 and t["type"] in ("Hyperlink", "Button")
                    ]
                if hdr_icons:
                    err_payload["header_icon_tags"] = hdr_icons[:6]
                    top_hdr = sorted(hdr_icons, key=lambda t: (-t["xy"][0], t["xy"][1]))[0]
                    err_payload["error"] = (
                        f"UI element 'search' has no text label — top-bar icon candidates found: "
                        f"tag #{top_hdr['tag']} ({top_hdr['name']} at {top_hdr['xy']}). "
                        f"Call click_tag({{'tag_id': {top_hdr['tag']}}}) directly instead of open_app, see_screen, or list_ui_elements."
                    )
                err_payload["hint"] = (
                    "Click the magnifying-glass icon from `header_icon_tags` via click_tag(tag_id) — "
                    "NEVER click the browser's Address and search bar or guess a URL."
                )
            elif is_fullscreen_req and scope == "active":
                err_payload["hint"] = (
                    "No labeled Fullscreen button was exposed (player controls are hovered). "
                    "Click the bottom-right fullscreen [ ] icon via click_tag(tag_id) from the screenshot badges, or double-click the video frame via click_screen(x, y, double=True)."
                )
            elif is_close_req and scope == "active":
                err_payload["hint"] = (
                    "No labeled 'Close' or 'Back' button was exposed — pick the top-right corner '✕' / '(Button icon)' OR top-left '←' back arrow badge "
                    "(prefer pos 'top-left' / 'top-right' with xy[1] < 400; NEVER click 'bottom-*' player controls like subtitles or settings) "
                    "from tags and call click_tag(tag_id). Do NOT repeat Escape or claim it closed."
                )
            elif is_audio_req and scope == "active":
                err_payload["hint"] = (
                    "No labeled audio/speaker/volume control matched — look at the numbered SoM screenshot badges "
                    "(check 'bottom-*' or player corner speaker/sound/volume icon tags) and call click_tag(tag_id) directly."
                )
            return err_payload, som_img

        import re as _re_in
        norm_in = _re_in.sub(r"\.\.\.+$", "", target).strip()
        is_input_target = (
            any(k in target for k in _dj._SEARCH_INPUT_HINTS)
            or any(
                k in target
                for k in (
                    "password",
                    "email",
                    "phone",
                    "mobile",
                    "username",
                    "otp",
                    "one time",
                    "type a",
                    "comment",
                    "caption",
                    "whats on your mind",
                )
            )
            or norm_in in ("message", "reply")
            or target.startswith("message...")
        )
        if len(candidates) > 1 and (has_slider_arg or "volume" in target or "slider" in target):
            slider_hits = [c for c in candidates if c["type"] == "Slider"]
            if slider_hits:
                candidates = slider_hits
        if len(candidates) > 1 and not is_input_target:
            non_edits = [c for c in candidates if c["type"] not in ("Edit", "ComboBox")]
            if non_edits:
                candidates = non_edits
        if len(candidates) > 1 and is_input_target:
            edits = [c for c in candidates if c["type"] in ("Edit", "ComboBox")]
            if edits:
                candidates = edits
        if len(candidates) > 1:
            first = candidates[0]
            same_card = all(abs(c["cx"] - first["cx"]) <= 160 and abs(c["cy"] - first["cy"]) <= 160 for c in candidates[1:])
            if same_card:
                if args.get("double"):
                    pref = [c for c in candidates if c["type"] in ("DataItem", "ListItem", "TableItem", "Button")]
                    candidates = [pref[0] if pref else first]
                elif any(w in target for w in ("play", "start", "resume")):
                    play_btns = [c for c in candidates if c["type"] == "Button"]
                    if play_btns:
                        candidates = [play_btns[0]]
                    else:
                        pref = [c for c in candidates if c["type"] in ("DataItem", "ListItem", "TableItem")]
                        candidates = [pref[0] if pref else first]
                else:
                    links = [c for c in candidates if c["type"] == "Hyperlink"]
                    candidates = [links[0] if links else first]
            elif args.get("double"):
                rows = [c for c in candidates if c["type"] in ("DataItem", "ListItem", "TableItem")]
                if rows:
                    candidates = rows[:1]
            elif target in ("open", "save", "cancel"):
                btns = [c for c in candidates if c["type"] == "Button" and c["name"].lower() == target]
                if btns:
                    candidates = [max(btns, key=lambda c: c["cy"])]
            elif target == "cart":
                import re as _re_cart
                cart_links = [c for c in candidates if _re_cart.match(r"^(?:\d+\s+)?cart$|^(?:view|go to)\s+cart$", c["name"].strip().lower())]
                if len(cart_links) == 1:
                    candidates = cart_links
                elif len(cart_links) > 1:
                    candidates = [min(cart_links, key=lambda c: (c["cy"], -c["cx"]))]
            elif target in ("play", "pause", "stop", "next", "previous", "close", "send", "attach", "back", "go back", "come back", "previous page", "home", "mute", "unmute", "calls", "chats", "status", "updates", "communities"):
                norm_btn = _dj._BROWSER_CHROME_ALIAS_MAP.get(target, target)
                action_hits = [c for c in candidates if c["type"] in ("Button", "TabItem", "MenuItem")]
                if action_hits:
                    candidates = action_hits
                    exact_btns = [c for c in candidates if c["name"].lower() == norm_btn]
                    if len(exact_btns) == 1:
                        candidates = exact_btns
            else:
                import re as _re
                starts = [
                    c for c in candidates
                    if _re.sub(r"^\d+\s+unread\s+messages?\s+", "", c["name"].lower()).startswith(target)
                ]
                if len(starts) == 1:
                    candidates = starts
                elif len(starts) > 1:
                    exact_starts = [c for c in starts if c["name"].lower() == target]
                    if len(exact_starts) == 1:
                        candidates = exact_starts
        multi_candidates = list(candidates) if len(candidates) > 1 else []
        near_q = str(args.get("near") or "").strip()
        if near_q and len(candidates) > 1 and scope == "active":
            anchor_hits = _dj._find_ui_elements_by_name(near_q, scope=scope)
            if anchor_hits:
                best_pair_dist = min(abs(c["cy"] - a["cy"]) for c in candidates for a in anchor_hits)
                # Keep candidates sharing the anchor theater/section vertical band (~80 px tolerance for multi-line showtimes).
                row_filtered = [
                    c for c in candidates
                    if min(abs(c["cy"] - a["cy"]) for a in anchor_hits) <= best_pair_dist + 80
                ]
                if row_filtered:
                    candidates = _dj._sort_ui_reading_order(row_filtered)
                    best_ay = min((a["cy"] for a in anchor_hits), key=lambda ay: min(abs(c["cy"] - ay) for c in candidates))
                    if len(candidates) > 1:
                        candidates.sort(key=lambda c: (abs(c["cy"] - best_ay), c["cx"]))
                        first_y = candidates[0]["cy"]
                        same_y = [c for c in candidates if abs(c["cy"] - first_y) <= 28]
                        if len(same_y) == 1:
                            candidates = same_y
        if len(candidates) > 1 and (
            any(w in target for w in ("play", "pause", "start", "resume"))
            or (is_spotify and all(c["type"] == "Button" and c["name"].lower().startswith(("play ", "play\xa0")) for c in candidates))
        ):
            btn_hits = [c for c in candidates if c["type"] == "Button"]
            if btn_hits:
                exact_btns = [c for c in btn_hits if c["name"].lower() == target]
                picked = exact_btns if exact_btns else btn_hits
                if len(picked) > 1 and all(c["name"].lower() == picked[0]["name"].lower() for c in picked[1:]):
                    picked = [min(picked, key=lambda c: (c["cy"], c["cx"]))]
                candidates = picked
        if len(candidates) > 1 and args.get("index") is None:
            norm_t = " ".join(target.lower().split())
            lit_exact = [c for c in candidates if " ".join(c["name"].lower().split()) == norm_t]
            if lit_exact:
                candidates = lit_exact
        if len(candidates) > 1:
            candidates = _dj._sort_ui_reading_order(candidates)
            req_idx = args.get("index")
            if req_idx is not None:
                try:
                    idx_1 = int(float(req_idx))
                except (TypeError, ValueError):
                    idx_1 = 0
                if 1 <= idx_1 <= len(candidates):
                    candidates = [candidates[idx_1 - 1]]
                else:
                    return {
                        "ok": False,
                        "active_window": _dj._active_window_title(),
                        "error": f"Only {len(candidates)} '{target}' elements found; requested index {idx_1} is out of range.",
                        "matches": _dj._format_ui_items(candidates, limit=10),
                    }, _dj.capture_screen_jpeg_b64(grid=True)
        if len(candidates) > 1:
            err_amb = {
                "ok": False,
                "active_window": _dj._active_window_title(),
                "error": (
                    f"Ambiguous target '{target}' matched {len(candidates)} elements (sorted top-to-bottom, left-to-right). "
                    "Pass index=1/2/... or click the requested item's (x, y) from matches via click_screen(x, y) directly."
                ),
                "matches": _dj._format_ui_items(candidates, limit=10),
            }
            amb_img = None
            if is_close_req and scope == "active":
                amb_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                amb_tags = _dj.get_som_tags_summary()
                if amb_tags:
                    err_amb["tags"] = amb_tags
                err_amb["hint"] = (
                    "Multiple close candidates found — inspect matches and numbered SoM tags, "
                    "then click the top-corner overlay Close button ('Close this view' or top-left/top-right tag_id) once."
                )
            return err_amb, amb_img

        match = candidates[0]
        if (
            scope == "active"
            and match["type"] not in ("Edit", "ComboBox")
            and any(k in match["name"].lower() or k in target for k in ("movies, shows", "type to search", "what do you want to play"))
        ):
            real_edits = _dj._find_search_edit(scope=scope, split_sidebar=is_split_chat)
            if real_edits:
                match = real_edits[0]
        btn = "right" if str(args.get("button", "left")).lower() == "right" else "left"
        low_match_name = match["name"].lower()
        _dj._LAST_CLICKED_UI_TARGET = low_match_name or target
        auto_dbl = (
            not args.get("double")
            and btn == "left"
            and match["type"] in ("DataItem", "ListItem", "TableItem")
            and (low_match_name.startswith("play ") or low_match_name.startswith("play\xa0"))
        )
        click_cx, click_cy = match["cx"], match["cy"]
        slider_extra: dict = {}
        slider_center_warn = False
        auto_unmuted_name: str | None = None
        if match["type"] == "Slider" and btn == "left":
            if (is_audio_req or has_slider_arg) and want_up and scope == "active":
                muted_spk = _dj._find_muted_speaker_button(scope=scope)
                if muted_spk is not None:
                    _dj.pyautogui.moveTo(muted_spk["cx"], muted_spk["cy"], duration=0.03)
                    if muted_spk.get("_hover_only"):
                        _dj.time.sleep(0.06)
                    _dj.pyautogui.click(muted_spk["cx"], muted_spk["cy"], button="left")
                    _dj.time.sleep(0.08)
                    auto_unmuted_name = muted_spk["name"]
            if has_slider_arg:
                click_cx, click_cy, slider_extra = _dj._adjust_slider_xy(
                    match["name"],
                    match["cx"],
                    match["cy"],
                    adjust=args.get("adjust"),
                    percent=args.get("percent"),
                    scope=scope,
                )
            elif "volume" in low_match_name or "volume" in target:
                slider_center_warn = True
        before_thumb = _dj._screen_thumb()
        if (is_back_req or via_back_fallback) and scope == "active" and any(v in win_low for v in _dj._VIDEO_SITE_HINTS):
            v_area = _dj._find_video_click_target(scope=scope)
            if v_area:
                _dj.pyautogui.moveTo(v_area[0]["cx"], v_area[0]["cy"], duration=0.04)
                _dj.time.sleep(0.18)
        _dj.pyautogui.moveTo(click_cx, click_cy, duration=0.03)
        if match.get("_hover_only"):
            _dj.time.sleep(0.18 if (is_close_req or is_back_req) else 0.06)
        before_patch = _dj._screen_patch(click_cx, click_cy)
        reason = _dj._check_point(click_cx, click_cy, "" if via_ocr or via_video else match["name"], scope == "taskbar")
        if reason:
            return {"ok": False, "error": reason}, None
        if args.get("double") or auto_dbl:
            _dj.pyautogui.doubleClick(click_cx, click_cy, button=btn)
        else:
            _dj.pyautogui.click(click_cx, click_cy, button=btn)
        selected_search = (
            btn == "left"
            and not args.get("double")
            and match["type"] in ("Edit", "ComboBox")
            and not any(w in low_match_name for w in _dj._COMPOSE_INPUT_EXCLUDE_WORDS)
            and low_match_name != "message"
            and (
                any(k in low_match_name or k in target for k in _dj._SEARCH_INPUT_HINTS)
                or (is_wa and target in _dj._SEARCH_BOX_EXPLICIT_TARGETS)
            )
        )
        is_search_trigger = (
            btn == "left"
            and not args.get("double")
            and match["type"] not in ("Edit", "ComboBox")
            and ("search" in low_match_name or target == "search")
            and target not in _dj._CLEAR_SEARCH_TARGETS
            and "cancel search" not in low_match_name
            and "clear search" not in low_match_name
        )
        input_focused_ok = True
        if btn == "left" and not args.get("double") and (
            selected_search
            or cleared_search_fallback
            or (scope == "active" and match["type"] in ("Edit", "ComboBox"))
        ):
            input_focused_ok = _dj._ensure_input_control_focused(
                match["name"],
                click_cx,
                click_cy,
                scope=scope,
                retry_click=True,
                settle_timeout=0.45,
            )
        if selected_search or cleared_search_fallback:
            _dj._LAST_SEARCH_CLICK_TS = _dj.time.monotonic()
            _dj._LAST_CLICKED_UI_TARGET = "search"
            _dj._LAST_SEARCH_TYPED = ""
            _dj._LAST_SEARCH_TYPED_TS = 0.0
            _SPOTIFY_PLAY_CACHE.clear()
            if input_focused_ok:
                _dj._clear_focused_input_if_needed(match["name"])
        elif target in _dj._CLEAR_SEARCH_TARGETS or any(w in low_match_name for w in _dj._COMPOSE_INPUT_EXCLUDE_WORDS) or (
            low_match_name.startswith(("play ", "play\xa0")) or bool(recent_sp_query)
        ):
            _dj._LAST_SEARCH_TYPED = ""
            _dj._LAST_SEARCH_TYPED_TS = 0.0
            if target in _dj._CLEAR_SEARCH_TARGETS:
                _SPOTIFY_PLAY_CACHE.clear()
            elif low_match_name.startswith(("play ", "play\xa0", "pause ", "pause\xa0")):
                _SPOTIFY_PLAY_CACHE.pop(" ".join(low_match_name.replace("\xa0", " ").split()), None)
        payload = {
            "ok": True,
            "clicked": match["name"],
            "type": match["type"],
            "xy": [click_cx, click_cy],
            "scope": scope,
        }
        if slider_extra:
            payload.update(slider_extra)
        if auto_unmuted_name:
            payload["auto_unmuted"] = auto_unmuted_name
        if slider_center_warn:
            payload["note"] = "Clicked 50% center of Volume slider; pass adjust='up'/'down' or percent=0..100 to set a desired volume level."
        if via_ocr:
            payload["via"] = "ocr"
        elif via_video:
            payload["via"] = "video_click"
        elif via_back_fallback:
            payload["via"] = "back_button_fallback"
        if is_pause_req and btn == "left":
            now_m = _dj.time.monotonic()
            _dj._LAST_MEDIA_TOGGLE_TS = now_m
            _dj._LAST_MEDIA_TOGGLE_INTENT = "pause"
            _dj._LAST_PAUSE_ACTION_TS = now_m
            payload["media_paused"] = True
            payload["note"] = "Paused playback — do NOT click the video center again in this turn or playback will resume."
        elif is_play_req and btn == "left":
            now_m = _dj.time.monotonic()
            _dj._LAST_MEDIA_TOGGLE_TS = now_m
            _dj._LAST_MEDIA_TOGGLE_INTENT = "play"
            _dj._LAST_PLAY_ACTION_TS = now_m
            _dj._LAST_PAUSE_ACTION_TS = 0.0
            payload["media_resumed"] = True
        if auto_dbl:
            payload["auto_double_clicked"] = True
        if cleared_search_fallback or selected_search:
            payload["cleared_search"] = True
            payload["selection_ready"] = True
            payload["note"] = "Cleared and focused search box; call type_text directly."
        elif target in _dj._CLEAR_SEARCH_TARGETS:
            payload["cleared_search"] = True
            payload["note"] = "Cleared search; click the app's search input box before typing."
        elif is_search_trigger:
            payload["is_search_trigger"] = True
            payload["note"] = f"Clicked '{match['name']}' ({match['type']}, not an Edit box yet). Inspect the opened search Edit box before calling type_text."
        if exited_fs_for_close:
            payload["exited_fullscreen_first"] = True
        res_payload, res_img = _dj._verify_after_action(
            payload,
            delay=0.26 if is_search_trigger else 0.18,
            before_thumb=before_thumb,
            before_patch=before_patch,
            click_xy=(click_cx, click_cy),
        )
        if (selected_search or cleared_search_fallback) and scope == "active":
            _dj._ensure_input_control_focused(
                match["name"],
                click_cx,
                click_cy,
                scope=scope,
                retry_click=False,
                settle_timeout=0.15,
            )
        if is_search_trigger and scope == "active":
            opened_edits = _dj._find_search_edit(scope=scope, split_sidebar=is_wa or is_split_chat)
            if not opened_edits:
                _dj.time.sleep(0.18)
                opened_edits = _dj._find_search_edit(scope=scope, split_sidebar=is_wa or is_split_chat)
            if opened_edits:
                res_payload["opened_search_box"] = _dj._format_ui_items(opened_edits, limit=2)
                res_payload["note"] = (
                    f"Opened search box '{opened_edits[0]['name']}' ({opened_edits[0]['type']}). "
                    f"Call click_ui_element({{'name': '{opened_edits[0]['name']}'}}) BEFORE calling type_text."
                )
        if res_payload.get("type") in ("Edit", "ComboBox") and not is_search_trigger:
            res_payload.pop("warning", None)
        if is_fullscreen_req and scope == "active":
            in_browser_fs = _dj._is_browser_fullscreen(scope=scope)
            if not in_browser_fs:
                try:
                    with _dj.auto.UIAutomationInitializerInThread():
                        r_fs = _dj._uia_root(scope)
                        is_br_win = bool(r_fs and r_fs.Exists(0, 0) and _dj._browser_document_root(r_fs) is not None)
                except Exception:
                    is_br_win = False
                if not is_br_win:
                    try:
                        aw = _dj.pyautogui.getActiveWindow()
                        sw_f2, sh_f2 = _dj.pyautogui.size()
                        in_browser_fs = bool(aw and aw.width >= sw_f2 - 20 and aw.height >= sh_f2 - 20)
                    except Exception:
                        pass
            if not in_browser_fs:
                res_payload["fullscreen_verified"] = False
                som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                som_tags = _dj.get_som_tags_summary()
                if som_img:
                    res_img = som_img
                if som_tags:
                    res_payload["tags"] = som_tags
                res_payload["note"] = (
                    "Screen is still not fullscreen; click the bottom-right fullscreen icon via click_tag(tag_id) "
                    "or double-click the video frame via click_screen(500, 500, double=True)."
                )
        elif res_payload.get("screen_changed") is False and scope == "active" and res_payload.get("type") not in ("Edit", "ComboBox"):
            som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
            som_tags = _dj.get_som_tags_summary()
            if som_img:
                res_img = som_img
            if som_tags:
                res_payload["tags"] = som_tags
            if len(multi_candidates) > 1:
                others = [c for c in multi_candidates if not (c["cx"] == match["cx"] and c["cy"] == match["cy"])]
                if others:
                    res_payload["matches"] = _dj._format_ui_items(others, limit=8)
            if is_close_req:
                res_payload["hint"] = (
                    "The clicked element did not change the screen — inspect the numbered SoM tags and click ONLY the corner '✕' / 'Close' badge "
                    "(pos 'top-left' or 'top-right') via click_tag(tag_id)."
                )
            else:
                res_payload["hint"] = (
                    "The clicked control did not visually change the screen (it may be covered by a modal or require another match). "
                    "Inspect the numbered SoM `tags` (and `matches` if listed) to click the foreground control directly via click_tag(tag_id) or index."
                )
        if args.get("double") and match["type"] == "Hyperlink" and res_payload.get("screen_changed") is False:
            res_payload["warning"] = (
                "Double-clicked a text Hyperlink, which may not trigger playback — look for a Play Button or DataItem/ListItem row instead."
            )
        if is_play_req and not is_spotify and scope == "active" and res_payload.get("ok"):
            if _auto_fullscreen_video_if_needed(_dj, res_payload.get("active_window") or _dj._active_window_title(), scope=scope):
                res_payload["auto_fullscreen"] = True
        return res_payload, res_img

    if name == "list_open_windows":
        labeled: set[str] = set()
        for w in _dj.pyautogui.getAllWindows():
            try:
                t = (w.title or "").strip()
                if not t or not getattr(w, "visible", True):
                    continue
                if _dj._fold_ascii(t) in ("jarvis", "jarviscaption"):
                    continue
                if not getattr(w, "isMinimized", False) and (getattr(w, "width", 0) <= 4 or getattr(w, "height", 0) <= 4):
                    continue
                cls_name, _ = _dj._window_class_and_exe(int(getattr(w, "_hWnd", 0) or 0))
            except Exception:
                continue
            if cls_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                continue
            if cls_name in ("CabinetWClass", "ExploreWClass") and "file explorer" not in t.lower():
                t = f"{t} (File Explorer)"
            labeled.add(t)
        return {"ok": True, "active_window": _dj._active_window_title(), "open_windows": sorted(labeled)}, None

    if name == "close_window":
        needle = str(args.get("title") or "").strip().lower()
        if not needle:
            return {"ok": False, "error": "Window title is required."}, None
        f_needle = _dj._fold_ascii(" ".join(needle.split()))
        pure_browser_targets = {
            "chrome",
            "google chrome",
            "edge",
            "msedge",
            "microsoft edge",
            "coc coc",
            "cococ",
            "cocos",
            "coc coc browser",
            "cocos browser",
            "firefox",
            "mozilla firefox",
            "brave",
            "brave browser",
            "browser",
        }
        wants_whole_browser = f_needle in pure_browser_targets
        tab_needle = f_needle
        for sfx in (" - google chrome", " - coc coc", " - microsoft edge", " - brave", " - mozilla firefox"):
            if tab_needle.endswith(sfx):
                tab_needle = tab_needle[: -len(sfx)].strip()
                break
        matches = _dj._matching_windows(needle)
        if not matches:
            if not wants_whole_browser and tab_needle:
                bwin = _dj._find_target_browser_window()
                if bwin is not None:
                    tabs = _dj._get_browser_tabs(bwin)
                    if _dj._match_tab_entry(tabs, tab_needle):
                        return _dj._run_manage_tabs({"action": "close", "target": tab_needle})
            return {"ok": False, "error": f"No open window matching '{needle}'."}, None
        win = matches[0]
        title = win.title
        hwnd = int(getattr(win, "_hWnd", 0) or 0)
        f_title = _dj._fold_ascii(title)
        browser_names = ("google chrome", "microsoft edge", "coc coc", "mozilla firefox", "brave")
        is_browser_win = any(b in f_title for b in browser_names)
        if is_browser_win and not wants_whole_browser:
            before_thumb = _dj._screen_thumb()
            _dj._activate_window(win)
            _dj.time.sleep(0.06)
            if not hwnd or _dj.ctypes.windll.user32.GetForegroundWindow() == hwnd:
                _dj.pyautogui.hotkey("ctrl", "w")
                return _dj._verify_after_action({"ok": True, "closed_tab_in": title}, delay=0.14, before_thumb=before_thumb)
            return _dj._run_manage_tabs({"action": "close", "target": needle})
        if _dj._PREFERRED_BROWSER and _dj._PREFERRED_BROWSER in f_title:
            _dj._PREFERRED_BROWSER = ""
        before_thumb = _dj._screen_thumb()

        u32 = _dj.ctypes.windll.user32

        def _is_win_open() -> bool:
            if hwnd > 0:
                return bool(u32.IsWindow(hwnd) and u32.IsWindowVisible(hwnd))
            return any(w for w in _dj.pyautogui.getAllWindows() if w.title == title)

        def _wait_closed(timeout: float = 0.45) -> bool:
            dl = _dj.time.monotonic() + timeout
            while _dj.time.monotonic() < dl:
                if not _is_win_open():
                    return True
                _dj.time.sleep(0.08)
            return not _is_win_open()

        closed = False
        # 1. Focus-free WM_CLOSE
        try:
            if hwnd > 0:
                u32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            else:
                win.close()
        except Exception as e:
            return {"ok": False, "error": f"Failed to close '{title}': {e}"}, None
        closed = _wait_closed(0.45)

        # 2. Focus-free WM_SYSCOMMAND(SC_CLOSE) — works on File Explorer & minimized/unfocused windows
        if not closed and hwnd > 0:
            try:
                u32.PostMessageW(hwnd, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND, SC_CLOSE
                closed = _wait_closed(0.45)
            except Exception:
                pass

        # 3. Focus-free UIA WindowPattern.Close() — works on modern WinUI3 / UWP / Explorer windows
        if not closed and hwnd > 0:
            try:
                with _dj.auto.UIAutomationInitializerInThread():
                    ctrl = _dj.auto.ControlFromHandle(hwnd)
                    if ctrl and ctrl.Exists(0, 0):
                        wp = ctrl.GetWindowPattern()
                        if wp:
                            wp.Close()
                closed = _wait_closed(0.45)
            except Exception:
                pass

        # 4. Graceful Windows Taskbar close (EndTask with fForce=False; no focus required)
        if not closed and hwnd > 0:
            try:
                u32.EndTask(hwnd, False, False)
                closed = _wait_closed(0.45)
            except Exception:
                pass

        # 5. Last resort: activate and send Alt+F4 ONLY if target window actually gained foreground
        if not closed:
            _dj._activate_window(win)
            _dj.time.sleep(0.08)
            if _is_win_open() and (not hwnd or u32.GetForegroundWindow() == hwnd) and not _dj._is_desktop_or_shell_foreground():
                _dj.pyautogui.hotkey("alt", "f4")
                closed = _wait_closed(0.45)
            else:
                closed = not _is_win_open()

        if not closed:
            return _dj._verify_after_action(
                {"ok": False, "error": f"Window '{title}' did not close."},
                delay=0.05,
                before_thumb=before_thumb,
            )
        return _dj._verify_after_action(
            {
                "ok": True,
                "closed": title,
                "note": f"Confirmed '{title}' closed cleanly (window no longer exists). Do not click its taskbar icon or press Alt+F4.",
            },
            delay=0.05,
            before_thumb=None,
        )

    if name == "focus_window":
        needle = str(args.get("title") or "").strip().lower()
        if not needle:
            return {"ok": False, "error": "Window title is required."}, None
        matches = _dj._matching_windows(needle)
        if not matches:
            browser_keywords = ("chrome", "edge", "msedge", "coc coc", "cococ", "cocos", "firefox", "brave", "browser")
            if not any(bk in _dj._fold_ascii(needle) for bk in browser_keywords):
                for bwin in _dj._all_browser_windows():
                    tabs = _dj._get_browser_tabs(bwin)
                    hit = _dj._match_tab_entry(tabs, needle)
                    if hit:
                        _dj._activate_window(bwin)
                        f_bwin = _dj._fold_ascii(bwin.title)
                        for _, canonical, _ in _dj._BROWSER_SPECS:
                            if canonical in f_bwin:
                                _dj._PREFERRED_BROWSER = canonical
                                break
                        return _dj._run_manage_tabs({"action": "switch", "target": needle})
            return {"ok": False, "error": f"No open window matching '{needle}'."}, None
        win = matches[0]
        before_thumb = _dj._screen_thumb()
        _dj._activate_window(win)
        f_title = _dj._fold_ascii(win.title)
        for _, canonical, _ in _dj._BROWSER_SPECS:
            if canonical in f_title:
                _dj._PREFERRED_BROWSER = canonical
                break
        return _dj._verify_after_action({"ok": True, "requested": needle, "focused": win.title}, delay=0.25, before_thumb=before_thumb)

    if name == "see_screen":
        pass
        b64 = _dj.capture_screen_jpeg_b64(grid=True, som=True)
        som_tags = _dj.get_som_tags_summary()
        # Reuse the active SoM scan instead of running a second full UIA descendant pass.
        if som_tags:
            ui_items = [
                {"name": t["name"], "type": t["type"], "x": t["xy"][0], "y": t["xy"][1]}
                for t in som_tags[:60]
            ]
        else:
            try:
                ui_items = _dj._format_ui_items(_dj._collect_ui_elements("active", max_items=60))
            except Exception:
                ui_items = []
        try:
            visible_text = _dj._collect_screen_text(max_items=60)
        except Exception:
            visible_text = []
        now_tb = _dj.time.monotonic()
        if _dj._TASKBAR_UI_CACHE is not None and (now_tb - _dj._TASKBAR_UI_CACHE[0]) < 5.0:
            taskbar_items = _dj._TASKBAR_UI_CACHE[1]
        else:
            try:
                taskbar_items = _dj._format_ui_items(_dj._collect_ui_elements("taskbar", max_items=30))
                _dj._TASKBAR_UI_CACHE = (now_tb, taskbar_items)
            except Exception:
                taskbar_items = []
        open_wins = sorted({t.strip() for t in _dj.pyautogui.getAllTitles() if t and t.strip()})[:20]
        active_title = _dj._active_window_title()
        res = {
            "ok": True,
            "active_window": active_title,
            "open_windows": open_wins,
            "visible_text": visible_text,
            "visible_elements": ui_items,
            "taskbar_elements": taskbar_items,
            "message": "Screenshot sent with numbered [1][2] overlay tags. Prefer click_ui_element by name or click_tag(tag_id) over raw coordinates.",
        }
        if som_tags:
            res["tags"] = som_tags
        try:
            import jarvis_canvas as _jc_mod
            if _jc_mod.is_seat_map_window(active_title):
                seat_rows = _jc_mod.extract_canvas_seat_rows()
                if seat_rows:
                    res["seat_map_canvas_ready"] = True
                    res["canvas_seat_rows"] = seat_rows
                    res["next_step"] = (
                        "Canvas seat map detected! Pick exact normalized (x, y) coords from canvas_seat_rows "
                        "(use triple_x for 3 adjacent seats, pair_x for 2, or avail for single) and call click_screen(x, y) directly. "
                        "Do NOT call see_screen again or refresh the page with cdp_navigate!"
                    )
        except Exception:
            pass
        return res, b64

    if name == "open_app":
        import re as _re_oa
        from urllib.parse import urlparse as _up_oa
        raw_input = str(args.get("name") or "").strip()
        if not raw_input:
            return {"ok": False, "error": "App name or URL is required."}, None
        raw = raw_input.lower()
        # Safe URI sanitizer: normalize whatsapp:, refuse shell:/unknown URI schemes before Start Search.
        if ":" in raw and not raw.startswith(("http://", "https://")) and not _re_oa.match(r"^[a-z]:[\\/]", raw):
            if raw.startswith("whatsapp:"):
                raw_input = "whatsapp"
                raw = "whatsapp"
            elif raw.startswith("spotify:"):
                raw_input = "spotify"
                raw = "spotify"
            elif raw.startswith(("shell:", "explorer.exe shell:")):
                return {
                    "ok": False,
                    "error": f"Do NOT pass '{raw_input}' to open_app. Use open_file or navigate inside File Explorer directly.",
                }, None
            else:
                return {
                    "ok": False,
                    "error": f"Refused unsupported URI scheme '{raw_input}' in open_app. Open the app by name instead.",
                }, None
        req_browser = _dj._browser_key_for_name(str(args.get("browser") or ""))
        explicit_web = bool(req_browser) or _dj._is_explicit_url_or_domain(raw_input)
        before_thumb = _dj._screen_thumb()
        if raw == "spotify" and not explicit_web:
            launched_res = _dj._launch_spotify_desktop()
            if launched_res is not None:
                return launched_res
        browser_key = _dj._browser_key_for_name(raw_input)
        if browser_key:
            _dj._PREFERRED_BROWSER = browser_key
            existing = _dj._find_app_window(browser_key, exclude_browsers=False)
            if existing:
                _dj._activate_window(existing)
                return _dj._verify_after_action({"ok": True, "focused": existing.title, "opened": browser_key, "ui_ready": True}, delay=0.14, before_thumb=before_thumb)
            exe = _dj._find_browser_exe(browser_key)
            if exe:
                _dj.subprocess.Popen([exe])
                deadline = _dj.time.monotonic() + 2.2
                while _dj.time.monotonic() < deadline:
                    win = _dj._find_app_window(browser_key, exclude_browsers=False)
                    if win:
                        _dj._activate_window(win)
                        _dj._wait_for_active_ui_ready(timeout=2.2)
                        return _dj._verify_after_action({"ok": True, "opened": browser_key, "window": win.title, "ui_ready": True}, delay=0.14, before_thumb=before_thumb)
                    _dj.time.sleep(0.10)
                return _dj._verify_after_action({"ok": True, "opened": browser_key, "exe": exe, "ui_ready": False, "still_opening": True}, delay=0.20, before_thumb=before_thumb)
        if not explicit_web:
            if raw in ("file explorer", "explorer", "files"):
                existing_ex = _dj._find_app_window("file explorer", exclude_browsers=True)
                if existing_ex:
                    _dj._activate_window(existing_ex)
                    return _dj._verify_after_action({"ok": True, "focused": existing_ex.title, "opened": raw_input, "source": "desktop_app", "ui_ready": True}, delay=0.14, before_thumb=before_thumb)
            if raw in _dj.ALLOWED_APPS:
                existing_al = _dj._find_app_window(raw, exclude_browsers=True)
                if existing_al:
                    _dj._activate_window(existing_al)
                    return _dj._verify_after_action({"ok": True, "focused": existing_al.title, "opened": raw, "source": "desktop_app", "ui_ready": True}, delay=0.14, before_thumb=before_thumb)
                _dj.subprocess.Popen(_dj.ALLOWED_APPS[raw])
                _dj._wait_for_active_ui_ready(timeout=2.2)
                return _dj._verify_after_action({"ok": True, "opened": raw, "source": "desktop_app", "ui_ready": True}, delay=0.28, before_thumb=before_thumb)
            desktop_win = _dj._find_desktop_app_window(raw_input)
            if desktop_win:
                _dj._activate_window(desktop_win)
                return _dj._verify_after_action({"ok": True, "focused": desktop_win.title, "opened": raw_input, "source": "desktop_app", "ui_ready": True}, delay=0.16, before_thumb=before_thumb)
        if (not req_browser or req_browser == "google chrome") and _dj.cdp.is_connected(timeout=0.15):
            cdp_url = _dj._resolve_url(raw_input)
            if cdp_url:
                res_cdp = _dj.cdp.navigate(cdp_url)
                res_cdp["via"] = res_cdp.get("via") or "cdp"
                res_cdp["opened"] = cdp_url
                return res_cdp, None
        if not explicit_web:
            exact_native = _dj._find_start_app(raw_input, strict_exact=True, native_only=True)
            if exact_native:
                try:
                    return _dj._launch_start_app(*exact_native)
                except Exception:
                    pass
        url = _dj._resolve_url(raw_input)
        if url:
            if req_browser:
                _dj._PREFERRED_BROWSER = req_browser
            target_browser = req_browser or _dj._active_or_preferred_browser()
            if target_browser:
                browser_exe = _dj._find_browser_exe(target_browser)
                if browser_exe:
                    _dj.subprocess.Popen([browser_exe, url])
                    return _dj._verify_after_action({"ok": True, "opened": url, "browser": target_browser, "source": "browser", "ui_ready": True}, delay=0.15, before_thumb=before_thumb)
            _dj.webbrowser.open(url)
            return _dj._verify_after_action({"ok": True, "opened": url, "source": "browser", "ui_ready": True}, delay=0.15, before_thumb=before_thumb)
        existing = _dj._find_app_window(raw, exclude_browsers=True)
        if existing:
            _dj._activate_window(existing)
            return _dj._verify_after_action({"ok": True, "focused": existing.title, "opened": raw_input, "source": "desktop_app", "ui_ready": True}, delay=0.14, before_thumb=before_thumb)
        start_match = _dj._find_start_app(raw_input)
        if start_match:
            try:
                return _dj._launch_start_app(*start_match)
            except Exception:
                pass
        return _dj._open_via_windows_search(raw_input)

    if name == "click_tag":
        if args.get("tag_id") is None:
            return {"ok": False, "error": "tag_id is required."}, None
        try:
            tid = int(float(args["tag_id"]))
        except (TypeError, ValueError):
            return {"ok": False, "error": f"Invalid tag_id: {args.get('tag_id')}"}, None
        cur_win = _dj._active_window_title()
        now_t = _dj.time.monotonic()
        with _dj._SOM_LOCK:
            entry = _dj._SOM_STATE["tags"].get(tid)
            tags_ts = _dj._SOM_STATE["ts"]
            tags_win = _dj._SOM_STATE["win"]
        if not entry or (now_t - tags_ts) > 25.0 or (tags_win and cur_win and tags_win != cur_win):
            _dj._invalidate_som_tags()
            fresh_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
            fresh_tags = _dj.get_som_tags_summary()
            res = {
                "ok": False,
                "stale_tags": True,
                "error": f"Tag #{tid} is stale or not present on the current screen. Inspect the refreshed screenshot badges before calling click_tag.",
            }
            if fresh_tags:
                res["tags"] = fresh_tags
            return res, fresh_img
        _dj._invalidate_som_tags()
        raw_btn = str(args.get("button", "left")).lower()
        return _dj._perform_xy_click(
            entry["cx"],
            entry["cy"],
            button=raw_btn,
            double=bool(args.get("double")),
            extra={"clicked_tag": tid, "label": entry["name"], "type": entry["type"]},
        )

    if name == "click_screen":
        if args.get("x") is None or args.get("y") is None:
            return {"ok": False, "error": "Both x and y coordinates (0..1000) are required."}, None
        px, py, _, _ = _dj._resolve_screen_xy(float(args["x"]), float(args["y"]))
        raw_btn = str(args.get("button", "left")).lower()
        return _dj._perform_xy_click(px, py, button=raw_btn, double=bool(args.get("double")))

    if name == "type_text":
        before = _dj._active_window_title()
        before_thumb = _dj._screen_thumb()
        text = str(args.get("text") or "")
        requested_submit = bool(args.get("press_enter"))
        whatsapp_search_box = "whatsapp" in before.lower() and "search" in _dj._LAST_CLICKED_UI_TARGET
        from_search = (_dj.time.monotonic() - _dj._LAST_SEARCH_CLICK_TS) < 10.0 or ("spotify" in before.lower() and bool(text))
        if text.strip() and (from_search or requested_submit or _dj._LAST_CLICKED_UI_TARGET == "search") and not _dj._uia_is_hwnd_slow(_dj._uia_fg_hwnd()):
            unfocused_reason = ""
            avail_search_edits: list[dict] = []
            recovered_focus = False
            try:
                with _dj.auto.UIAutomationInitializerInThread():
                    root_tt = _dj._uia_root("active")
                    doc_tt = _dj._browser_document_root(root_tt) if (root_tt and root_tt.Exists(0, 0)) else None
                    if doc_tt is not None:
                        foc_ok, _, foc_type = _dj._focused_input_info(low_target=_dj._LAST_CLICKED_UI_TARGET)
                        if not foc_ok:
                            avail_search_edits = _dj._find_search_edit(scope="active")
                            if avail_search_edits and _dj._LAST_CLICKED_UI_TARGET == "search":
                                if _dj._ensure_input_control_focused(
                                    avail_search_edits[0]["name"],
                                    avail_search_edits[0]["cx"],
                                    avail_search_edits[0]["cy"],
                                    scope="active",
                                    retry_click=True,
                                    settle_timeout=0.45,
                                ):
                                    recovered_focus = True
                            if not recovered_focus:
                                if avail_search_edits:
                                    unfocused_reason = "No search Edit box is focused yet in the browser."
                                else:
                                    lbl = foc_type.replace("Control", "") or "page"
                                    unfocused_reason = f"Keyboard focus is on a {lbl}, not a text input box."
            except Exception:
                pass
            if recovered_focus:
                _dj._clear_focused_input_if_needed(_dj._LAST_CLICKED_UI_TARGET)
            if unfocused_reason:
                if not avail_search_edits:
                    avail_search_edits = _dj._find_search_edit(scope="active")
                err_tt = {
                    "ok": False,
                    "input_not_focused": True,
                    "error": (
                        f"{unfocused_reason} Refused to type so Spacebar does not scroll the page. "
                        "Click the actual Edit search box first before calling type_text."
                    ),
                }
                if avail_search_edits:
                    err_tt["opened_search_box"] = _dj._format_ui_items(avail_search_edits, limit=2)
                    err_tt["error"] = (
                        f"{unfocused_reason} Click '{avail_search_edits[0]['name']}' (Edit) via click_ui_element first before calling type_text."
                    )
                som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                som_tags = _dj.get_som_tags_summary()
                if som_tags:
                    err_tt["tags"] = som_tags
                return err_tt, som_img
        if text:
            step_delay = min(0.014, 3.5 / max(1, len(text)))
            _dj._type_unicode_text(text, interval=step_delay)
        suppressed_enter = False
        if requested_submit and whatsapp_search_box:
            submitted = False
            suppressed_enter = True
        else:
            submitted = requested_submit
        if submitted:
            _dj.pyautogui.press("enter")
        if (from_search or whatsapp_search_box) and text.strip():
            _dj._LAST_SEARCH_TYPED = text.strip().lower()
            _dj._LAST_SEARCH_TYPED_TS = _dj.time.monotonic()
            _SPOTIFY_PLAY_CACHE.clear()
        _dj._LAST_SEARCH_CLICK_TS = 0.0
        _dj._LAST_CLICKED_UI_TARGET = ""
        if submitted and text and from_search:
            post_thumb = _dj._screen_thumb()
            t_start = _dj.time.monotonic()
            _dj.time.sleep(0.38)
            if post_thumb is not None:
                while (_dj.time.monotonic() - t_start) < 1.15:
                    cur = _dj._screen_thumb()
                    if cur is not None and float(_dj.np.abs(cur - post_thumb).mean()) >= 1.3:
                        _dj.time.sleep(0.22)
                        break
                    _dj.time.sleep(0.15)
            res_payload, res_img = _dj._verify_after_action(
                {
                    "ok": True,
                    "typed_into": before,
                    "typed_len": len(text),
                    "submitted": True,
                    "search_submitted": True,
                    "next_step": (
                        "Search submitted and results loaded. Do NOT click the search bar, 'Search', or re-type this query again. "
                        "On Spotify/music apps, ALWAYS click 'Play <song title>' (include the song name; NEVER call bare 'Play' which resumes the bottom player bar!). "
                        "If the user asked to open, go to, play, or select an item, click/play the matching result now; "
                        "if the user ONLY asked to search/find, stop here with these results shown."
                    ),
                },
                delay=0.05,
                before_thumb=before_thumb,
                force_wait=True,
                som=True,
            )
        else:
            payload = {"ok": True, "typed_into": before, "typed_len": len(text), "submitted": submitted}
            if (from_search or whatsapp_search_box) and text:
                payload["search_submitted"] = True
                prefix = (
                    "Typed into WhatsApp search without pressing Enter so it will not send as a message. "
                    if suppressed_enter
                    else ""
                )
                payload["note"] = (
                    f"{prefix}Search/filter results are updated — do NOT click the search bar, 'Search', or 'End icon button' again. "
                    "If the user asked to open, go to, message, or select an item/chat, IMMEDIATELY click the matching result row in this same turn to open it; "
                    "if the user ONLY asked to search/find, stop here without opening any result."
                )
            res_payload, res_img = _dj._verify_after_action(
                payload,
                delay=0.35 if submitted else (0.45 if (from_search or whatsapp_search_box) else 0.18),
                before_thumb=before_thumb,
                force_wait=submitted or from_search or whatsapp_search_box,
            )
        if res_payload.get("screen_changed") is False and text.strip() and (submitted or from_search):
            confirmed_in_input = False
            needle_low = text.strip().lower()
            try:
                with _dj.auto.UIAutomationInitializerInThread():
                    foc_chk = _dj.auto.GetFocusedControl()
                    if foc_chk and getattr(foc_chk, "ControlTypeName", "") in _dj._FOCUSED_INPUT_TYPES and getattr(foc_chk, "HasKeyboardFocus", None) is not False:
                        vp_chk = foc_chk.GetValuePattern()
                        val_chk = vp_chk.Value if vp_chk is not None else None
                        if isinstance(val_chk, str) and needle_low in val_chk.lower():
                            confirmed_in_input = True
                    if not confirmed_in_input:
                        root_chk = _dj._uia_root("active")
                        if root_chk and root_chk.Exists(0, 0):
                            doc_chk = _dj._browser_document_root(root_chk)
                            sr_chk = doc_chk if doc_chk is not None else root_chk
                            raw_chk = getattr(sr_chk, "Element", None)
                            if raw_chk is not None:
                                import uiautomation.uiautomation as _uc
                                uia_chk = _uc._AutomationClient.instance().IUIAutomation
                                cond_chk = uia_chk.CreateOrConditionFromArray([
                                    uia_chk.CreatePropertyCondition(_uc.PropertyId.ControlTypeProperty, _uc.ControlType.EditControl),
                                    uia_chk.CreatePropertyCondition(_uc.PropertyId.ControlTypeProperty, _uc.ControlType.ComboBoxControl),
                                ])
                                cr_chk = uia_chk.CreateCacheRequest()
                                cr_chk.AddProperty(_uc.PropertyId.IsOffscreenProperty)
                                arr_chk = raw_chk.FindAllBuildCache(4, cond_chk, cr_chk)
                                for i_chk in range(arr_chk.Length if arr_chk else 0):
                                    el_chk = arr_chk.GetElement(i_chk)
                                    if el_chk.CachedIsOffscreen:
                                        continue
                                    try:
                                        ctrl_chk = _dj.auto.Control.CreateControlFromElement(el_chk)
                                        vp_c = ctrl_chk.GetValuePattern()
                                        v_c = vp_c.Value if vp_c is not None else None
                                        if isinstance(v_c, str) and needle_low in v_c.lower():
                                            confirmed_in_input = True
                                            break
                                    except Exception:
                                        continue
            except Exception:
                pass
            if confirmed_in_input:
                res_payload.pop("warning", None)
                if submitted and from_search:
                    res_payload["search_submitted"] = True
                    if not res_payload.get("tags"):
                        _dj.time.sleep(0.25)
                        som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                        som_tags = _dj.get_som_tags_summary()
                        if som_img:
                            res_img = som_img
                        if som_tags:
                            res_payload["tags"] = som_tags
            else:
                res_payload["ok"] = False
                res_payload["input_not_focused"] = True
                res_payload.pop("search_submitted", None)
                res_payload.pop("next_step", None)
                res_payload.pop("note", None)
                res_payload.pop("warning", None)
                res_payload["error"] = (
                    "Typed text did not appear on screen (screen_changed=False — no input/search box was focused). "
                    "Do NOT claim you typed or searched! Inspect the numbered SoM tags or available_elements and click the actual Edit search box before calling type_text."
                )
                som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                som_tags = _dj.get_som_tags_summary()
                if som_img:
                    res_img = som_img
                if som_tags:
                    res_payload["tags"] = som_tags
        if (_dj.time.monotonic() - float(getattr(_dj, "_LAST_CTRL_F_TS", 0.0) or 0.0)) < 12.0 and text.strip():
            _dj._LAST_CTRL_F_TS = 0.0
            _q_f = text.strip()
            _find_str = ""
            _found_flag: bool | None = None
            _matched_txt = ""
            try:
                import re as _re_fb
                with _dj.auto.UIAutomationInitializerInThread():
                    _r_fb = _dj._uia_root("active")
                    if _r_fb and _r_fb.Exists(0, 0):
                        _rc_fb = _r_fb.BoundingRectangle
                        _max_y_fb = int(_rc_fb.top + max(180, (_rc_fb.bottom - _rc_fb.top) * 0.24)) if _rc_fb else 360
                        _txt_fb = _dj._uia_find_all_cached(_r_fb, ("TextControl",), budget=0.10, max_scan=120) or []
                        for _tn, _tt, _tx, _ty in _txt_fb:
                            if int(_ty) > _max_y_fb:
                                continue
                            _ts = " ".join(str(_tn or "").split())
                            _m_fb = _re_fb.search(r"\b(\d+)\s*(?:/|of)\s*(\d+)\b", _ts, _re_fb.I)
                            if _m_fb:
                                _cur_n, _tot_n = int(_m_fb.group(1)), int(_m_fb.group(2))
                                _find_str = f"{_cur_n}/{_tot_n}"
                                _found_flag = _tot_n > 0
                                break
            except Exception:
                pass
            if _found_flag is None and hasattr(_dj, "cdp") and _dj.cdp.is_connected(timeout=0.15):
                try:
                    _dom_f = _dj.cdp.scroll(target=_q_f)
                    if isinstance(_dom_f, dict) and "found" in _dom_f:
                        _found_flag = bool(_dom_f["found"])
                        _matched_txt = str(_dom_f.get("matched_text") or "")
                        _find_str = "found_in_dom" if _found_flag else "0/0"
                except Exception:
                    pass
            if _found_flag is True:
                res_payload["ok"] = True
                res_payload["found"] = True
                res_payload["find_bar_result"] = _find_str or "1+"
                if _matched_txt:
                    res_payload["matched_text"] = _matched_txt
                res_payload.pop("warning", None)
                res_payload.pop("error", None)
                res_payload.pop("input_not_focused", None)
                res_payload["find_match_note"] = (
                    f"FOUND '{_q_f}' on this page (match {res_payload['find_bar_result']})! "
                    "Do NOT claim it is missing or unavailable — inspect the highlighted result directly and click the requested showtime/button right next to it."
                )
            elif _found_flag is False:
                res_payload["found"] = False
                res_payload["find_bar_result"] = _find_str or "0/0"
                res_payload["find_match_note"] = f"NOT FOUND: '{_q_f}' returned {res_payload['find_bar_result']} on this page."
        return res_payload, res_img

    if name == "press_hotkey":
        keys = [_dj.KEY_ALIASES.get(str(k).lower().strip(), str(k).lower().strip()) for k in (args.get("keys") or []) if str(k).strip()]
        if not keys:
            return {"ok": False, "error": "No keys provided."}, None
        requested_repeat = max(1, int(float(args.get("repeat") or 1)))
        repeat = min(60, requested_repeat)
        win_low = _dj._active_window_title().lower()
        t_keys = tuple(keys)
        if sorted(t_keys) == ["alt", "f4"] and _dj._is_desktop_or_shell_foreground():
            return {
                "ok": False,
                "blocked_desktop_alt_f4": True,
                "error": (
                    "Blocked Alt+F4 because no application window is focused "
                    "(pressing Alt+F4 on the desktop opens the Windows Shut Down dialog). "
                    "Use close_window(title) or manage_tabs instead."
                ),
            }, None
        if t_keys == ("k",) and repeat == 1 and "youtube" not in win_low and any(v in win_low for v in _dj._VIDEO_SITE_HINTS):
            v_hits = _dj._find_video_click_target()
            if v_hits:
                return _dj._perform_xy_click(
                    v_hits[0]["cx"],
                    v_hits[0]["cy"],
                    extra={"via": "video_click_fallback", "requested_hotkey": keys},
                )
        nav_hotkeys = {
            ("ctrl", "shift", "t"),
            ("ctrl", "w"),
            ("ctrl", "t"),
            ("ctrl", "l"),
            ("ctrl", "tab"),
            ("ctrl", "shift", "tab"),
            ("alt", "left"),
            ("alt", "right"),
            ("escape",),
        }
        media_toggle_hotkeys = {("k",), ("space",), ("playpause",)}
        if t_keys in media_toggle_hotkeys and repeat == 1:
            on_video_site = any(v in win_low for v in _dj._VIDEO_SITE_HINTS)
            if _dj._LAST_MEDIA_INTENT == "pause":
                if (t_keys == ("playpause",) or on_video_site) and not ("youtube" in win_low and t_keys == ("k",)):
                    p_btn, r_btn = _dj._inspect_player_play_pause(scope="active", allow_hover=on_video_site)
                    if p_btn is not None:
                        return _dj._perform_xy_click(
                            p_btn["cx"],
                            p_btn["cy"],
                            extra={"via": "pause_button_preferred", "clicked": p_btn["name"], "requested_hotkey": keys},
                        )
                    if r_btn is not None:
                        return {
                            "ok": True,
                            "already_paused": True,
                            "note": "Video is already paused (Play button is visible); skipped toggling so playback won't resume.",
                        }, _dj.capture_screen_jpeg_b64(grid=True)
                if t_keys == ("playpause",) and _dj._LAST_MEDIA_TOGGLE_INTENT == "pause" and (_dj.time.monotonic() - _dj._LAST_MEDIA_TOGGLE_TS) < 4.5:
                    return {
                        "ok": True,
                        "already_paused": True,
                        "note": "Pause/playpause was already sent moments ago; skipped repeating toggle so playback does not resume.",
                    }, _dj.capture_screen_jpeg_b64(grid=True)
            elif _dj._LAST_MEDIA_INTENT == "play":
                if (t_keys == ("playpause",) or on_video_site) and not ("youtube" in win_low and t_keys == ("k",)):
                    p_btn, r_btn = _dj._inspect_player_play_pause(scope="active", allow_hover=on_video_site)
                    if r_btn is not None:
                        return _dj._perform_xy_click(
                            r_btn["cx"],
                            r_btn["cy"],
                            extra={"via": "play_button_preferred", "clicked": r_btn["name"], "requested_hotkey": keys},
                        )
                    if p_btn is not None:
                        return {
                            "ok": True,
                            "already_playing": True,
                            "note": "Video is already playing (Pause button is visible); skipped toggling so it stays playing.",
                        }, _dj.capture_screen_jpeg_b64(grid=True)
                if t_keys == ("playpause",) and _dj._LAST_MEDIA_TOGGLE_INTENT == "play" and (_dj.time.monotonic() - _dj._LAST_MEDIA_TOGGLE_TS) < 4.5:
                    return {
                        "ok": True,
                        "already_playing": True,
                        "note": "Play/playpause was already sent moments ago; skipped repeating toggle.",
                    }, _dj.capture_screen_jpeg_b64(grid=True)
            _dj._LAST_MEDIA_TOGGLE_TS = _dj.time.monotonic()
            _dj._LAST_MEDIA_TOGGLE_INTENT = _dj._LAST_MEDIA_INTENT
        fullscreen_hotkeys = {("f",), ("f11",)}
        needs_verify = t_keys in nav_hotkeys or (t_keys in (media_toggle_hotkeys | fullscreen_hotkeys) and repeat == 1)
        before_thumb = _dj._screen_thumb() if needs_verify else None
        if len(keys) == 1:
            _dj.pyautogui.press(keys[0], presses=repeat, interval=0.01)
        else:
            for _ in range(repeat):
                _dj.pyautogui.hotkey(*keys)
        if t_keys == ("ctrl", "f"):
            _dj._LAST_CTRL_F_TS = _dj.time.monotonic()
        if needs_verify:
            res_p, res_img = _dj._verify_after_action(
                {"ok": True, "keys": keys, "repeat": repeat, "active_window": _dj._active_window_title()},
                delay=0.22 if t_keys in fullscreen_hotkeys else 0.14,
                before_thumb=before_thumb,
            )
            if t_keys == ("escape",):
                in_video = any(v in win_low for v in _dj._VIDEO_SITE_HINTS)
                if res_p.get("screen_changed") is False or in_video:
                    som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                    som_tags = _dj.get_som_tags_summary()
                    if som_img:
                        res_img = som_img
                    if som_tags:
                        res_p["tags"] = som_tags
                    res_p["note"] = (
                        "Verify in the updated screenshot whether the overlay, modal, popup, or player actually closed "
                        "(playing videos keep screen_changed=True even if Escape did nothing). "
                        "If it is STILL open, click its top-left/top-right corner '✕' badge (NOT 'bottom-*' player controls) "
                        "via click_tag(tag_id) from tags — do NOT repeat Escape or claim it closed."
                    )
            elif t_keys in fullscreen_hotkeys and repeat == 1:
                if res_p.get("screen_changed") is False:
                    v_area = _dj._find_video_click_target()
                    if v_area and t_keys == ("f",):
                        _dj.pyautogui.moveTo(v_area[0]["cx"], v_area[0]["cy"], duration=0.04)
                        _dj.time.sleep(0.16)
                    som_img = _dj.capture_screen_jpeg_b64(grid=True, som=True)
                    som_tags = _dj.get_som_tags_summary()
                    if som_img:
                        res_img = som_img
                    if som_tags:
                        res_p["tags"] = som_tags
                res_p["note"] = (
                    "Inspect the updated screenshot to verify whether the video now fills the entire screen. "
                    "If browser/player bars are still visible, click_ui_element({'name': 'Fullscreen'}) or click the bottom-right fullscreen [ ] badge via click_tag(tag_id) "
                    "(or double-click the video frame via click_screen(x, y, double=True)) instead of repeating 'f'."
                )
            elif t_keys in media_toggle_hotkeys and repeat == 1 and res_p.get("screen_changed") is False and any(v in win_low for v in _dj._VIDEO_SITE_HINTS):
                v_hits = _dj._find_video_click_target()
                if v_hits:
                    v_res, v_img = _dj._perform_xy_click(
                        v_hits[0]["cx"],
                        v_hits[0]["cy"],
                        extra={"via": "video_click_fallback", "requested_hotkey": keys},
                    )
                    if (
                        isinstance(v_res, dict)
                        and v_res.get("ok")
                        and getattr(_dj, "_LAST_MEDIA_INTENT", "") == "play"
                        and _auto_fullscreen_video_if_needed(_dj, v_res.get("active_window") or _dj._active_window_title())
                    ):
                        v_res["auto_fullscreen"] = True
                    return v_res, v_img
            if (
                t_keys in media_toggle_hotkeys
                and repeat == 1
                and res_p.get("ok")
                and getattr(_dj, "_LAST_MEDIA_INTENT", "") == "play"
                and not res_p.get("already_paused")
            ):
                if _auto_fullscreen_video_if_needed(_dj, res_p.get("active_window") or _dj._active_window_title()):
                    res_p["auto_fullscreen"] = True
            if requested_repeat > repeat:
                res_p["requested_repeat"] = requested_repeat
                res_p["clamped"] = True
                res_p["note"] = (
                    f"Clamped repeat from {requested_repeat} to {repeat} per call so the UI does not lock up; "
                    "call again or click/drag the timeline slider to jump further."
                )
            return res_p, res_img
        res_hk = {"ok": True, "keys": keys, "repeat": repeat, "active_window": _dj._active_window_title()}
        if requested_repeat > repeat:
            res_hk["requested_repeat"] = requested_repeat
            res_hk["clamped"] = True
            res_hk["note"] = (
                f"Clamped repeat from {requested_repeat} to {repeat} per call so the UI does not lock up; "
                "call again or click/drag the timeline slider to jump further."
            )
        return res_hk, None

    if name == "hover_screen":
        tx, ty, _, _ = _dj._resolve_screen_xy(float(args["x"]), float(args["y"]))
        before_thumb = _dj._screen_thumb()
        _dj.pyautogui.moveTo(tx, ty, duration=0.08)
        return _dj._verify_after_action({"ok": True, "hovered": [tx, ty]}, delay=0.4, before_thumb=before_thumb)

    if name == "scroll_screen":
        raw_amount = args.get("amount")
        amount = max(-600, min(600, int(float(raw_amount)) if raw_amount is not None else -120))
        direction = str(args.get("direction") or "vertical").strip().lower()
        jump_key = "end" if direction in ("bottom", "end") else ("home" if direction in ("top", "home", "start") else None)
        horiz = (not jump_key) and (direction.startswith("h") or direction in ("left", "right", "sideways"))
        if not jump_key:
            if horiz:
                if direction == "left" and amount > 0:
                    amount = -amount
                elif direction == "right" and amount < 0:
                    amount = -amount
            else:
                if direction == "down" and amount > 0:
                    amount = -amount
                elif direction == "up" and amount < 0:
                    amount = -amount
                elif direction == "vertical" and (_dj.time.monotonic() - _dj._LAST_SCROLL_INTENT_TS) < 12.0:
                    if _dj._LAST_SCROLL_INTENT == "down" and amount > 0:
                        print(f"[SCROLL] Auto-corrected +{amount} to DOWN (-{amount}) from user intent.")
                        amount = -amount
                    elif _dj._LAST_SCROLL_INTENT == "up" and amount < 0:
                        print(f"[SCROLL] Auto-corrected {amount} to UP (+{-amount}) from user intent.")
                        amount = -amount
        if args.get("x") is not None and args.get("y") is not None:
            tx, ty, _, _ = _dj._resolve_screen_xy(float(args["x"]), float(args["y"]))
            _dj.pyautogui.moveTo(tx, ty, duration=0.03)
        else:
            sw, sh = _dj.pyautogui.size()
            mx, my = _dj.pyautogui.position()
            win = _dj.pyautogui.getActiveWindow()
            if win and win.width > 40 and win.height > 40:
                left, top, right, bottom = win.left, win.top, win.left + win.width, min(sh - 60, win.top + win.height)
                if not (left <= mx <= right and top <= my <= bottom):
                    tx = max(1, min(sw - 2, (left + right) // 2))
                    ty = max(1, min(sh - 60, (top + bottom) // 2))
                    _dj.pyautogui.moveTo(tx, ty, duration=0.03)
            elif my >= sh - 60:
                _dj.pyautogui.moveTo(sw // 2, sh // 2, duration=0.03)
        before_thumb = _dj._screen_thumb()
        if jump_key:
            _dj.pyautogui.press(jump_key)
            scrolled_dir = "bottom" if jump_key == "end" else "top"
        elif horiz:
            if hasattr(_dj.pyautogui, "hscroll"):
                _dj.pyautogui.hscroll(amount)
            else:
                _dj.pyautogui.keyDown("shift")
                try:
                    _dj.pyautogui.scroll(amount)
                finally:
                    _dj.pyautogui.keyUp("shift")
            scrolled_dir = "right" if amount > 0 else "left"
        else:
            _dj.pyautogui.scroll(amount)
            scrolled_dir = "up" if amount > 0 else "down"
        res_scr, img_scr = _dj._verify_after_action(
            {
                "ok": True,
                "scrolled": 0 if jump_key else amount,
                "direction": "horizontal" if horiz else "vertical",
                "scrolled_direction": scrolled_dir,
            },
            delay=0.14,
            before_thumb=before_thumb,
        )
        if res_scr.get("screen_changed") is False:
            res_scr["note"] = (
                "The screen did not scroll (either already at the scroll limit or (x, y) is not over the scrollable panel). "
                "Inspect the screenshot before scrolling again and do NOT invert scroll direction unnecessarily."
            )
        return res_scr, img_scr

    return {"ok": False, "error": f"Unknown tool: {name}"}, None
