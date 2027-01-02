"""Extracted multi-step goal planner, HTTP pool, and visual condition helpers from desktop_jarvis.py."""
from __future__ import annotations

def _planner_ordered_keys(_dj, keys: list[str], *, advance: bool = False) -> list[str]:
    """Rotate across all configured API keys round-robin (starting at key #2 on the first call when >1 key)."""
    pass
    if len(keys) <= 1:
        return list(keys)
    with _dj._PLANNER_ROUTE_LOCK:
        start = (1 + _dj._PLANNER_RR_CURSOR) % len(keys)
        if advance:
            _dj._PLANNER_RR_CURSOR = (_dj._PLANNER_RR_CURSOR + 1) % len(keys)
    return keys[start:] + keys[:start]


def _planner_route_key(_dj, api_key: str, model_name: str) -> tuple[str, str]:
    import hashlib
    return (hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12], model_name)


def _planner_route_candidates(_dj, planner_keys: list[str], models: list[str]) -> list[tuple[int, str, str]]:
    """Order routes model-first, rotating fairly across healthy keys while demoting slow/cooled ones."""
    now = _dj.time.monotonic()
    fresh: list[tuple[int, int, float, int, str, str]] = []
    cooled: list[tuple[int, float, int, str, str]] = []
    with _dj._PLANNER_ROUTE_LOCK:
        for m_idx, model_name in enumerate(models):
            measured = [
                float(_dj._PLANNER_KEY_LATENCY[rk])
                for ak in planner_keys
                for rk in (_dj._planner_route_key(ak, model_name),)
                if rk in _dj._PLANNER_KEY_LATENCY
            ]
            min_measured = min(measured) if measured else None
            for key_idx, api_key in enumerate(planner_keys):
                rk = _dj._planner_route_key(api_key, model_name)
                lat = _dj._PLANNER_KEY_LATENCY.get(rk)
                is_slow = (
                    lat is not None
                    and min_measured is not None
                    and lat >= 2.0
                    and lat > (min_measured * 2.0)
                )
                if _dj._PLANNER_ROUTE_COOLDOWN.get(rk, 0.0) > now:
                    cooled.append((m_idx, float(lat if lat is not None else 10.0), key_idx, api_key, model_name))
                else:
                    tier = 1 if is_slow else 0
                    order_lat = float(lat) if (is_slow and lat is not None) else 0.0
                    fresh.append((m_idx, tier, order_lat, key_idx, api_key, model_name))
    fresh.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    cooled.sort(key=lambda x: (x[0], x[1], x[2]))
    return [(k_i, ak, mn) for _m, _t, _l, k_i, ak, mn in fresh] + [
        (k_i, ak, mn) for _m, _l, k_i, ak, mn in cooled
    ]


def _planner_record_latency(_dj, api_key: str, model_name: str, elapsed_s: float) -> None:
    with _dj._PLANNER_ROUTE_LOCK:
        rk = _dj._planner_route_key(api_key, model_name)
        prev = _dj._PLANNER_KEY_LATENCY.get(rk)
        _dj._PLANNER_KEY_LATENCY[rk] = round(elapsed_s if prev is None else (prev * 0.6 + elapsed_s * 0.4), 3)


def _planner_mark_cooldown(_dj, api_key: str, model_name: str, seconds: float = 45.0) -> None:
    with _dj._PLANNER_ROUTE_LOCK:
        _dj._PLANNER_ROUTE_COOLDOWN[_dj._planner_route_key(api_key, model_name)] = _dj.time.monotonic() + seconds


def _planner_http_detail(_dj, resp) -> str:
    """Extract a short sanitized error message from a failed Gemini HTTP response."""
    try:
        j = resp.json()
        err = j.get("error") if isinstance(j, dict) else None
        if isinstance(err, dict):
            msg = " ".join(str(err.get("message") or "").split())
            st = str(err.get("status") or "").strip()
            if msg:
                return f"{st}: {msg[:140]}" if st else msg[:140]
    except Exception:
        pass
    try:
        txt = " ".join(str(resp.text or "").split())
        if txt:
            return txt[:140]
    except Exception:
        pass
    return ""


def _planner_post_json(_dj, url: str, body: bytes, timeout: float) -> dict:
    """POST JSON using a pooled/pre-warmed keep-alive HTTP session to avoid repeated TLS handshakes."""
    import urllib.error
    import requests

    sess, pooled = _dj._borrow_planner_http_session()
    broken = False
    try:
        resp = sess.post(url, data=body, headers={"Content-Type": "application/json"}, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        broken = True
        raise TimeoutError(str(exc) or "The read operation timed out") from exc
    except requests.exceptions.RequestException as exc:
        broken = True
        raise OSError(str(exc)) from exc
    finally:
        _dj._return_planner_http_session(sess, pooled, broken=broken)
    if resp.status_code >= 400:
        detail = _dj._planner_http_detail(resp)
        reason = resp.reason or "HTTP Error"
        if detail:
            reason = f"{reason} ({detail})"
        raise urllib.error.HTTPError(url, resp.status_code, reason, resp.headers, None)
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return _dj.json.loads(text)


def _planner_generation_config(_dj, model_name: str, temperature: float, max_tokens: int = 320) -> dict:
    cfg: dict = {
        "temperature": temperature,
        "responseMimeType": "application/json",
        "maxOutputTokens": max_tokens,
    }
    level = _dj.os.getenv("DESKTOP_PLANNER_THINKING_LEVEL", "minimal").strip().lower()
    if level and level not in ("off", "none", "default") and model_name.startswith("gemini-3") and model_name not in _dj._NO_THINKING_CONFIG_MODELS:
        cfg["thinkingConfig"] = {"thinkingLevel": level}
    return cfg


def _build_planner_body(_dj, system_prompt: str, img_b64: str | None, prompt_text: str, model_name: str, temperature: float, max_tokens: int = 320) -> bytes:
    parts: list[dict] = []
    if img_b64:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": img_b64}})
    parts.append({"text": prompt_text})
    return _dj.json.dumps({
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": _dj._planner_generation_config(model_name, temperature, max_tokens=max_tokens),
    }).encode("utf-8")


def _post_planner_with_thinking_fallback(_dj, 
    url: str,
    system_prompt: str,
    img_b64: str | None,
    prompt_text: str,
    model_name: str,
    temperature: float,
    timeout: float,
    max_tokens: int = 320,
) -> dict:
    import urllib.error

    body = _dj._build_planner_body(system_prompt, img_b64, prompt_text, model_name, temperature, max_tokens=max_tokens)
    try:
        return _dj._planner_post_json(url, body, timeout=timeout)
    except urllib.error.HTTPError as e:
        msg = str(e.reason or "").lower()
        if e.code == 400 and model_name not in _dj._NO_THINKING_CONFIG_MODELS and ("thinking" in msg or "unknown name" in msg):
            with _dj._PLANNER_ROUTE_LOCK:
                _dj._NO_THINKING_CONFIG_MODELS.add(model_name)
            body = _dj._build_planner_body(system_prompt, img_b64, prompt_text, model_name, temperature, max_tokens=max_tokens)
            return _dj._planner_post_json(url, body, timeout=timeout)
        raise


def _try_groq_json(
    _dj,
    system_prompt: str,
    img_b64: str | None,
    prompt_text: str,
    *,
    temperature: float = 0.1,
    max_tokens: int = 384,
    timeout: float = 6.0,
    label: str = "fallback",
) -> dict | None:
    """Attempt an opt-in Groq JSON completion (zero-impact when GROQ_API_KEY is empty)."""
    try:
        import jarvis_groq
    except Exception:
        return None
    if not jarvis_groq.has_groq_key():
        return None
    if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
        raise InterruptedError("Goal cancelled")
    out, model_used = jarvis_groq.call_groq_json(
        system_prompt,
        img_b64,
        prompt_text,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        cancel_event=_dj.GOAL_CANCEL,
        exit_event=_dj.APP_EXIT,
        return_meta=True,
    )
    if isinstance(out, dict):
        print(f"[PLANNER] Groq {label} won -> {model_used}", flush=True)
        return out
    return None


def _groq_mode_flags() -> tuple[str, bool]:
    try:
        import jarvis_groq
        if not jarvis_groq.has_groq_key():
            return "gemini", False
        return jarvis_groq.resolve_provider("auto"), jarvis_groq.planner_groq_fallback_enabled()
    except Exception:
        return "gemini", False


def _plan_next_step(_dj, goal: str, img_b64: str | None, context: dict, history: list[dict]) -> dict:
    import queue
    import urllib.error

    keys = _dj.load_gemini_keys()
    cdp_dom_ctx = context.get("cdp_dom") if isinstance(context, dict) else None
    # Fast path: closed-set Gemini Decisions API (~186ms, 0 output tokens, 200 RPM / 10K RPD) on clean DOM-only steps.
    if (
        img_b64 is None
        and isinstance(cdp_dom_ctx, dict)
        and _dj.decisions.is_enabled()
        and not (isinstance(context, dict) and context.get("skip_decisions"))
    ):
        fast_pick = _dj.decisions.pick_dom_step(goal, cdp_dom_ctx, history, keys)
        if fast_pick is not None:
            return fast_pick

    planner_keys = _dj._planner_ordered_keys(keys, advance=True)
    playbook_hint = ""
    pb_mod = getattr(_dj, "playbooks_mod", None)
    if pb_mod is not None:
        try:
            pb_url = str(cdp_dom_ctx.get("url") or "") if isinstance(cdp_dom_ctx, dict) else ""
            pb_title = str(context.get("active_window") or (cdp_dom_ctx.get("title") if isinstance(cdp_dom_ctx, dict) else "") or "")
            pb = pb_mod.match_playbook(url=pb_url, title=pb_title, goal=goal)
            if pb:
                playbook_hint = pb_mod.format_playbook_hint(pb) + "\n\n"
        except Exception:
            playbook_hint = ""
    prompt_text = (
        f"GOAL: {goal}\n\n"
        f"{playbook_hint}"
        f"CURRENT STATE:\n{_dj.nav.context_payload(context)}\n\n"
        f"STEP HISTORY ({len(history)} steps so far):\n{_dj.nav.dump(history[-6:])}\n\n"
        "Decide the single next action as JSON."
    )

    try:
        primary_timeout = max(3.5, min(30.0, float(_dj.os.getenv("DESKTOP_PLANNER_TIMEOUT", "5").strip() or "5")))
    except ValueError:
        primary_timeout = 5.0
    try:
        dom_timeout = max(2.5, min(12.0, float(_dj.os.getenv("DESKTOP_PLANNER_DOM_TIMEOUT", "4").strip() or "4")))
    except ValueError:
        dom_timeout = 4.0
    base_timeout = min(primary_timeout, dom_timeout) if img_b64 is None else primary_timeout
    try:
        hedge_secs = max(0.0, min(5.0, float(_dj.os.getenv("DESKTOP_PLANNER_HEDGE_SECS", "0").strip() or "0")))
    except ValueError:
        hedge_secs = 0.0
    groq_mode, groq_fb_on = _groq_mode_flags()
    if groq_mode == "groq":
        g_tok = 1024 if (isinstance(cdp_dom_ctx, dict) and cdp_dom_ctx.get("has_canvas")) else 384
        g_out = _try_groq_json(
            _dj, _dj.PLANNER_PROMPT, img_b64, prompt_text,
            temperature=0.1, max_tokens=g_tok, timeout=max(5.0, min(8.0, base_timeout)), label="primary",
        )
        if g_out is not None:
            return g_out
    candidates = list(_dj._get_planner_models())
    if img_b64 is not None and isinstance(cdp_dom_ctx, dict) and cdp_dom_ctx.get("has_canvas"):
        candidates = list(dict.fromkeys(_dj._get_canvas_models() + candidates))
    elif img_b64 is None and isinstance(cdp_dom_ctx, dict):
        candidates = list(dict.fromkeys(candidates + _dj._get_text_fallback_models()))
    routes = _dj._planner_route_candidates(planner_keys, candidates)
    bad_keys: set[int] = set()
    stalled_models: set[str] = set()
    model_timeouts: dict[str, int] = {}
    last_err = None
    had_failure = False

    def _record_route_error(key_idx: int, api_key: str, model_name: str, exc: Exception, disp_num: int, has_more: bool) -> bool:
        nonlocal last_err, had_failure
        last_err = exc
        had_failure = True
        if isinstance(exc, urllib.error.HTTPError):
            safe_reason = str(exc.reason or "").replace(api_key, "[KEY]")
            if exc.code in (401, 403):
                bad_keys.add(key_idx)
                _dj._planner_mark_cooldown(api_key, model_name, 300.0)
                print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {exc.code} {safe_reason}; skipping key...", flush=True)
                return True
            if exc.code in (404, 429, 500, 502, 503, 504):
                _dj._planner_mark_cooldown(api_key, model_name, 60.0 if exc.code in (429, 503) else 25.0)
                print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {exc.code} {safe_reason}; trying fallback...", flush=True)
                if has_more:
                    _dj.time.sleep(0.3)
                return True
            print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {exc.code} {safe_reason}", flush=True)
            return False
        is_timeout = isinstance(exc, TimeoutError) or "timed out" in str(exc).lower()
        if is_timeout:
            _dj._planner_mark_cooldown(api_key, model_name, 45.0)
            _dj.report_network_sample(stall=True, reason="timeout")
            model_timeouts[model_name] = model_timeouts.get(model_name, 0) + 1
            now_cd = _dj.time.monotonic()
            with _dj._PLANNER_ROUTE_LOCK:
                cooled_count = sum(
                    1 for _ak in planner_keys
                    if _dj._PLANNER_ROUTE_COOLDOWN.get(_dj._planner_route_key(_ak, model_name), 0.0) > now_cd
                )
            if model_timeouts[model_name] >= 2 or cooled_count >= 2:
                stalled_models.add(model_name)
                for _ak in planner_keys:
                    _dj._planner_mark_cooldown(_ak, model_name, 90.0)
        safe_err = str(exc).replace(api_key, "[KEY]")
        skip_note = " (skipping stalled model)" if model_name in stalled_models else ""
        print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> {type(exc).__name__}: {safe_err}{skip_note}; trying fallback...", flush=True)
        return True

    # Hedge the first slow route with a different fallback model after hedge_secs so stalls cap around ~3.5s instead of 10-20s.
    hedge_route = next((r for r in routes[1:] if routes and r[2] != routes[0][2]), None) if hedge_secs > 0 else None
    if routes and hedge_route is not None and not (_dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set()):
        q_hedge: queue.Queue = queue.Queue()
        k0, ak0, m0 = routes[0]
        disp0 = (keys.index(ak0) + 1) if ak0 in keys else (k0 + 1)
        url0 = f"https://generativelanguage.googleapis.com/v1beta/models/{m0}:generateContent?key={ak0}"
        to0 = base_timeout if m0 == _dj.PLANNER_MODEL else min(8.0, base_timeout)

        def _run_route(tag: str, ak: str, mn: str, u: str, to: float, k_i: int, d_n: int):
            t0 = _dj.time.perf_counter()
            m_tok = 1024 if ("robotics" in mn.lower() or (isinstance(cdp_dom_ctx, dict) and cdp_dom_ctx.get("has_canvas"))) else 384
            try:
                res_j = _dj._post_planner_with_thinking_fallback(
                    u, _dj.PLANNER_PROMPT, img_b64, prompt_text, mn, 0.1, to, max_tokens=m_tok
                )
                _dj._planner_record_latency(ak, mn, _dj.time.perf_counter() - t0)
                q_hedge.put((tag, True, res_j, k_i, ak, mn, d_n))
            except Exception as exc:
                q_hedge.put((tag, False, exc, k_i, ak, mn, d_n))

        _dj.threading.Thread(target=_run_route, args=("primary", ak0, m0, url0, to0, k0, disp0), daemon=True).start()
        hedge_started = False
        pending = 1
        t_start = _dj.time.monotonic()
        while pending > 0:
            if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
                raise InterruptedError("Goal cancelled")
            if not hedge_started:
                rem = hedge_secs - (_dj.time.monotonic() - t_start)
                if rem <= 0:
                    kh, akh, mh = hedge_route
                    disph = (keys.index(akh) + 1) if akh in keys else (kh + 1)
                    urlh = f"https://generativelanguage.googleapis.com/v1beta/models/{mh}:generateContent?key={akh}"
                    toh = base_timeout if mh == _dj.PLANNER_MODEL else min(8.0, base_timeout)
                    print(f"[PLANNER] {m0} slow >{hedge_secs:.1f}s; hedging with {mh} (key #{disph}/{len(keys)})...", flush=True)
                    _dj.threading.Thread(target=_run_route, args=("hedge", akh, mh, urlh, toh, kh, disph), daemon=True).start()
                    hedge_started = True
                    pending += 1
                    wait_s = 0.25
                else:
                    wait_s = min(0.25, rem)
            else:
                wait_s = 0.25
            try:
                tag, ok_r, val, k_i, ak, mn, d_n = q_hedge.get(timeout=wait_s)
            except queue.Empty:
                continue
            pending -= 1
            if ok_r:
                if tag == "hedge" or had_failure:
                    print(f"[PLANNER] Hedge/fallback won -> {mn} (key #{d_n}/{len(keys)})", flush=True)
                return val
            if isinstance(val, (urllib.error.HTTPError, TimeoutError, OSError)):
                if not _record_route_error(k_i, ak, mn, val, d_n, has_more=len(routes) > 1):
                    raise val
                if tag == "primary" and not hedge_started:
                    break  # Fast primary failure: continue straight through normal sequential routes.
            else:
                raise val
        # Avoid immediately retrying the two routes we just tried.
        tried_pairs = {(k0, m0)}
        if hedge_started:
            tried_pairs.add((hedge_route[0], hedge_route[2]))
        routes = [r for r in routes if (r[0], r[2]) not in tried_pairs]

    for r_idx, (key_idx, api_key, model_name) in enumerate(routes):
        if key_idx in bad_keys or model_name in stalled_models:
            continue
        if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
            raise InterruptedError("Goal cancelled")
        disp_num = (keys.index(api_key) + 1) if api_key in keys else (key_idx + 1)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        req_timeout = base_timeout if model_name == _dj.PLANNER_MODEL else min(8.0, base_timeout)
        m_tok = 1024 if ("robotics" in model_name.lower() or (isinstance(cdp_dom_ctx, dict) and cdp_dom_ctx.get("has_canvas"))) else 384
        t_req0 = _dj.time.perf_counter()
        try:
            out = _dj._post_planner_with_thinking_fallback(
                url, _dj.PLANNER_PROMPT, img_b64, prompt_text, model_name, 0.1, req_timeout, max_tokens=m_tok
            )
            _dj._planner_record_latency(api_key, model_name, _dj.time.perf_counter() - t_req0)
            if had_failure:
                print(f"[PLANNER] Fallback succeeded -> {model_name} (key #{disp_num}/{len(keys)})", flush=True)
            return out
        except (urllib.error.HTTPError, TimeoutError, OSError) as e:
            if not _record_route_error(key_idx, api_key, model_name, e, disp_num, has_more=r_idx + 1 < len(routes)):
                raise
            continue
        except (_dj.json.JSONDecodeError, ValueError, KeyError, IndexError) as e:
            last_err = e
            had_failure = True
            stalled_models.add(model_name)
            for _ak in planner_keys:
                _dj._planner_mark_cooldown(_ak, model_name, 90.0)
            print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> malformed/truncated JSON ({type(e).__name__}: {str(e)[:80]}); trying fallback...", flush=True)
            continue
    if groq_mode == "auto" and groq_fb_on and not (_dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set()):
        g_tok = 1024 if (isinstance(cdp_dom_ctx, dict) and cdp_dom_ctx.get("has_canvas")) else 384
        g_out = _try_groq_json(
            _dj, _dj.PLANNER_PROMPT, img_b64, prompt_text,
            temperature=0.1, max_tokens=g_tok, timeout=max(5.0, min(8.0, base_timeout)), label="fallback",
        )
        if g_out is not None:
            return g_out
    if last_err is not None:
        raise last_err
    raise RuntimeError("No planner models configured")


def _call_planner_json(_dj, system_prompt: str, img_b64: str | None, prompt_text: str, temperature: float = 0.1) -> dict:
    import urllib.error

    keys = _dj.load_gemini_keys()
    planner_keys = _dj._planner_ordered_keys(keys, advance=True)

    try:
        req_timeout = max(5, min(20, int(_dj.os.getenv("DESKTOP_PLANNER_TIMEOUT", "8").strip() or "8")))
    except ValueError:
        req_timeout = 8
    groq_mode, groq_fb_on = _groq_mode_flags()
    if groq_mode == "groq":
        g_out = _try_groq_json(
            _dj, system_prompt, img_b64, prompt_text,
            temperature=temperature, max_tokens=384, timeout=max(5.0, min(8.0, float(req_timeout))), label="helper primary",
        )
        if g_out is not None:
            return g_out
    candidates = _dj._get_planner_models()
    routes = _dj._planner_route_candidates(planner_keys, candidates)
    bad_keys: set[int] = set()
    stalled_models: set[str] = set()
    model_timeouts: dict[str, int] = {}
    last_err = None
    had_failure = False
    for r_idx, (key_idx, api_key, model_name) in enumerate(routes):
        if key_idx in bad_keys or model_name in stalled_models:
            continue
        if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
            raise InterruptedError("Goal cancelled")
        disp_num = (keys.index(api_key) + 1) if api_key in keys else (key_idx + 1)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        t_req0 = _dj.time.perf_counter()
        try:
            out = _dj._post_planner_with_thinking_fallback(
                url, system_prompt, img_b64, prompt_text, model_name, temperature, req_timeout, max_tokens=384
            )
            _dj._planner_record_latency(api_key, model_name, _dj.time.perf_counter() - t_req0)
            if had_failure:
                print(f"[PLANNER] Fallback succeeded -> {model_name} (key #{disp_num}/{len(keys)})", flush=True)
            return out
        except urllib.error.HTTPError as e:
            last_err = e
            had_failure = True
            safe_reason = str(e.reason or "").replace(api_key, "[KEY]")
            if e.code in (401, 403):
                bad_keys.add(key_idx)
                _dj._planner_mark_cooldown(api_key, model_name, 300.0)
                print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {e.code} {safe_reason}; skipping key...", flush=True)
                continue
            if e.code in (404, 429, 500, 502, 503, 504):
                _dj._planner_mark_cooldown(api_key, model_name, 60.0 if e.code in (429, 503) else 25.0)
                print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {e.code} {safe_reason}; trying fallback...", flush=True)
                if r_idx + 1 < len(routes):
                    _dj.time.sleep(0.3)
                continue
            print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> HTTP {e.code} {safe_reason}", flush=True)
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            _dj._planner_mark_cooldown(api_key, model_name, 45.0)
            is_timeout = isinstance(e, TimeoutError) or "timed out" in str(e).lower()
            if is_timeout:
                _dj.report_network_sample(stall=True, reason="timeout")
                model_timeouts[model_name] = model_timeouts.get(model_name, 0) + 1
                now_cd = _dj.time.monotonic()
                with _dj._PLANNER_ROUTE_LOCK:
                    cooled_count = sum(
                        1 for _ak in planner_keys
                        if _dj._PLANNER_ROUTE_COOLDOWN.get(_dj._planner_route_key(_ak, model_name), 0.0) > now_cd
                    )
                if model_timeouts[model_name] >= 2 or cooled_count >= 2:
                    stalled_models.add(model_name)
                    for _ak in planner_keys:
                        _dj._planner_mark_cooldown(_ak, model_name, 90.0)
            had_failure = True
            safe_err = str(e).replace(api_key, "[KEY]")
            skip_note = " (skipping stalled model)" if model_name in stalled_models else ""
            print(f"[PLANNER] {model_name} (key #{disp_num}/{len(keys)}) -> {type(e).__name__}: {safe_err}{skip_note}; trying fallback...", flush=True)
            last_err = e
            continue
    if groq_mode == "auto" and groq_fb_on and not (_dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set()):
        g_out = _try_groq_json(
            _dj, system_prompt, img_b64, prompt_text,
            temperature=temperature, max_tokens=384, timeout=max(5.0, min(8.0, float(req_timeout))), label="helper fallback",
        )
        if g_out is not None:
            return g_out
    if last_err is not None:
        raise last_err
    raise RuntimeError("No planner models configured")


def _post_fast_json_raw(_dj, url: str, body: bytes, timeout: float) -> dict:
    """Fast pooled keep-alive POST returning raw Gemini JSON dict."""
    import urllib.error
    import requests

    sess, pooled = _dj._borrow_planner_http_session()
    broken = False
    try:
        resp = sess.post(url, data=body, headers={"Content-Type": "application/json"}, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        broken = True
        raise TimeoutError(str(exc) or "timed out") from exc
    except requests.exceptions.RequestException as exc:
        broken = True
        raise OSError(str(exc)) from exc
    finally:
        _dj._return_planner_http_session(sess, pooled, broken=broken)
    if resp.status_code >= 400:
        detail = _dj._planner_http_detail(resp)
        reason = resp.reason or "HTTP Error"
        if detail:
            reason = f"{reason} ({detail})"
        raise urllib.error.HTTPError(url, resp.status_code, reason, resp.headers, None)
    return resp.json()


def _post_fast_with_thinking_fallback(_dj, 
    url: str,
    payload_builder,
    model_name: str,
    timeout: float,
) -> dict:
    import urllib.error

    try:
        return _dj._post_fast_json_raw(url, payload_builder(model_name), timeout=timeout)
    except urllib.error.HTTPError as e:
        msg = str(e.reason or "").lower()
        if e.code == 400 and model_name not in _dj._NO_THINKING_CONFIG_MODELS and ("thinking" in msg or "unknown name" in msg):
            with _dj._PLANNER_ROUTE_LOCK:
                _dj._NO_THINKING_CONFIG_MODELS.add(model_name)
            return _dj._post_fast_json_raw(url, payload_builder(model_name), timeout=timeout)
        raise


def _check_visual_condition(_dj, condition: str, target: str = "") -> tuple[bool, str]:
    """Low-cost on-change visual condition check (Decisions fast path -> flash-lite w/ minimal thinking)."""
    import urllib.error

    cond_s = str(condition or "").strip()
    if not cond_s:
        return False, ""
    try:
        raw_img = _dj.ImageGrab.grab()
        raw_img.thumbnail((640, 640), _dj.Image.Resampling.BILINEAR)
        buf = _dj.io.BytesIO()
        raw_img.convert("RGB").save(buf, format="JPEG", quality=55)
        b64_img = _dj.base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return False, ""

    keys = _dj.load_gemini_keys()
    if _dj.decisions.is_enabled():
        fast_res = _dj.decisions.verify_visual_condition_fast(cond_s, target, b64_img, keys)
        if fast_res is not None:
            return fast_res
    raw_order = _dj._planner_ordered_keys(keys, advance=True)
    candidates = _dj._get_fast_models()
    routes = _dj._planner_route_candidates(raw_order, candidates)

    def _mk_body(mn: str) -> bytes:
        return _dj.json.dumps({
            "systemInstruction": {"parts": [{"text": (
                "Inspect the screenshot carefully and decide strictly whether the user's monitor condition is CURRENTLY TRUE on screen. "
                'Reply ONLY JSON: {"matched": true or false, "reason": "short 3-8 word phrase"}.'
            )}]},
            "contents": [{
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": b64_img}},
                    {"text": f"Window: {target or 'any'}\nCondition: {cond_s}"},
                ],
            }],
            "generationConfig": _dj._planner_generation_config(mn, 0.0, max_tokens=64),
        }).encode("utf-8")

    bad_keys: set[int] = set()
    for key_idx, api_key, model_name in routes:
        if key_idx in bad_keys or _dj.APP_EXIT.is_set():
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        t0 = _dj.time.perf_counter()
        try:
            data = _dj._post_fast_with_thinking_fallback(url, _mk_body, model_name, timeout=3.5)
            txt = "".join(str(p.get("text") or "") for p in (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
            parsed = _dj.json.loads(txt)
            _dj._planner_record_latency(api_key, model_name, _dj.time.perf_counter() - t0)
            return bool(parsed.get("matched")), str(parsed.get("reason") or cond_s).strip()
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
    return False, ""


def _resolve_action_identity(_dj, action: str, action_args: dict) -> str:
    """Resolve ephemeral SoM tag_id to its real control identity so different buttons sharing a tag number aren't treated as repeats."""
    if action == "click_tag":
        try:
            tid_val = int(action_args.get("tag_id"))
        except (TypeError, ValueError):
            tid_val = None
        if tid_val is not None:
            tag_fn = getattr(_dj, "get_som_tags_summary", None)
            if callable(tag_fn):
                for t_item in (tag_fn() or []):
                    if t_item.get("tag") == tid_val:
                        return f"{str(t_item.get('name') or '').strip().lower()}|{str(t_item.get('type') or '').strip().lower()}|{str(t_item.get('pos') or '')}"
    return _dj.json.dumps(action_args, sort_keys=True, ensure_ascii=False)


def _execute_goal(_dj, goal, max_steps):
    import time
    pass
    if _dj.APP_EXIT.is_set():
        return {"ok": False, "cancelled": True, "goal": goal, "steps_taken": 0, "summary": "Exiting."}, None
    now_mono = time.monotonic()
    if now_mono < _dj._PLANNER_COOLDOWN_UNTIL and not _dj.nav._model_target(goal):
        wait_rem = max(1, round(_dj._PLANNER_COOLDOWN_UNTIL - now_mono))
        return {
            "ok": False,
            "planner_unavailable": True,
            "goal": goal,
            "steps_taken": 0,
            "error": f"Planner temporarily in cooldown ({wait_rem}s remaining after recent timeout/overload).",
            "instruction": (
                "Do NOT call execute_goal right now. Complete the task directly using click_ui_element, "
                "list_ui_elements, click_screen, type_text, or press_hotkey."
            ),
        }, None
    if max_steps is None:
        try:
            max_steps = max(0, int(_dj.os.getenv("DESKTOP_MAX_GOAL_STEPS", "0").strip() or "0"))
        except ValueError:
            max_steps = 0
    else:
        try:
            max_steps = max(0, int(max_steps))
        except (TypeError, ValueError):
            max_steps = 0
    unlimited = max_steps <= 0
    dispatch_kseq = getattr(_dj.nav.LOCAL, "goal_kill_seq", None)
    kill_lock = getattr(_dj, "_KILL_LOCK", None)
    if kill_lock is not None:
        with kill_lock:
            if dispatch_kseq is not None and dispatch_kseq != getattr(_dj, "_KILL_SEQ", 0):
                return {"ok": False, "cancelled": True, "goal": goal, "steps_taken": 0, "summary": "Stopped."}, None
            _dj.GOAL_CANCEL.clear()
            _dj._clear_goal_steers()
            _dj.GOAL_ACTIVE.set()
    else:
        if dispatch_kseq is not None and dispatch_kseq != getattr(_dj, "_KILL_SEQ", 0):
            return {"ok": False, "cancelled": True, "goal": goal, "steps_taken": 0, "summary": "Stopped."}, None
        _dj.GOAL_CANCEL.clear()
        _dj._clear_goal_steers()
        _dj.GOAL_ACTIVE.set()
    history: list[dict] = []
    goal_steers: list[str] = []
    cap_label = "unlimited" if unlimited else f"max {max_steps} steps"
    print(f"\n[GOAL START] {goal} ({cap_label}, planner={_dj.PLANNER_MODEL})", flush=True)

    last_img: str | None = None
    reuse_img: str | None = None
    reuse_dom: dict | None = None
    goal_ext_tab_id: str = ""
    ext_pinned_tab: bool = False
    force_vision = False
    dom_only_enabled = _dj.os.getenv("DESKTOP_DOM_ONLY_STEPS", "1").strip().lower() not in ("0", "false", "no", "off")
    taskbar_ui: list[dict] = []
    last_fail_sig: tuple[str, str] | None = None
    last_step_unverified = False
    done_recheck_count = 0
    consec_see_screen = 0
    MAX_DONE_RECHECKS = 2
    deep_navigation = False
    explorer = _dj.explore.Explorer(goal)
    previous_controls = set()
    attempted = set()
    repeat_counts: dict[tuple, int] = {}
    skip_decisions_once = False
    stall_streak = 0
    MAX_STALL_STREAK = 6
    route = []
    route_id = None
    motion = None
    last_dom_warn: tuple[str, str] | None = None
    free_retries = 0
    MAX_FREE_RETRIES = 6
    try:
        planner_max_dim = max(960, min(2048, int(_dj.os.getenv("DESKTOP_PLANNER_MAX_DIM", "1200").strip() or "1200")))
    except ValueError:
        planner_max_dim = 1200
    try:
        planner_quality = max(55, min(90, int(_dj.os.getenv("DESKTOP_PLANNER_QUALITY", "65").strip() or "65")))
    except ValueError:
        planner_quality = 65
    try:
        local_selection = _dj.nav.select_model(_dj, goal, 15 if unlimited else max_steps)
        if local_selection is not None:
            return local_selection
        if time.monotonic() < _dj._PLANNER_COOLDOWN_UNTIL:
            return {"ok": False, "planner_unavailable": True, "summary": "Planner on cooldown."}, None
        step = 1
        gp = getattr(_dj, "goal_pause", None)
        if gp is not None:
            gp.clear_pause_state()
        base_cursor, base_tick = gp.snapshot_user_baseline() if gp is not None else (None, None)
        just_resumed = False

        def _check_and_wait_pause(check_bg: bool) -> tuple[bool, bool]:
            """Return (should_abort, did_resume). Pauses on user mouse/key interference in Drive mode."""
            nonlocal base_cursor, base_tick, reuse_img, reuse_dom, just_resumed
            if gp is None or check_bg:
                return False, False
            if just_resumed:
                just_resumed = False
                return False, False
            if not gp.is_paused():
                why = gp.detect_user_interference(base_cursor, base_tick)
                if not why:
                    return False, False
                _dj.pause_active_goal(why)
            if not gp.wait_while_paused(_dj.GOAL_CANCEL, _dj.APP_EXIT):
                return True, False
            base_cursor, base_tick = gp.mark_agent_input(450)
            reuse_img = None
            reuse_dom = None
            just_resumed = True
            return False, True

        while unlimited or step <= max_steps:
            has_more_steps = unlimited or step < max_steps
            step_lbl = str(step) if unlimited else f"{step}/{max_steps}"
            if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
                return {"ok": False, "cancelled": True, "summary": "Stopped."}, last_img
            if getattr(_dj, "get_operating_mode", lambda: "drive")() != "background":
                abort_p, resumed_p = _check_and_wait_pause(False)
                if abort_p:
                    return {"ok": False, "cancelled": True, "summary": "Stopped."}, last_img
                if resumed_p:
                    continue

            t_step0 = time.monotonic()
            observed_hwnd = _dj._uia_fg_hwnd()
            active_win = _dj._active_window_title()
            modes_m = getattr(_dj, "modes_mod", None)
            bg_mode = getattr(_dj, "get_operating_mode", lambda: "drive")() == "background"
            ext_bridge = getattr(_dj, "EXT_BRIDGE", None)
            ext_ready = bool(ext_bridge is not None and hasattr(ext_bridge, "is_connected") and ext_bridge.is_connected())
            bg_tab_id = modes_m.get_bg_tab_id() if (bg_mode and modes_m is not None) else ""
            using_bg_tab = False
            cdp_dom = None
            if bg_mode and ext_ready and modes_m is not None:
                if step == 1:
                    cdp_raw_mod = getattr(_dj.cdp, "cdp", None)
                    inferred_url = modes_m.infer_goal_url(
                        goal,
                        getattr(cdp_raw_mod, "SITE_HOME_URLS", {}),
                        getattr(cdp_raw_mod, "SITE_SEARCH_URLS", {}),
                    )
                    cur_bg_url = modes_m.get_bg_tab_url()
                    same_bg_site = False
                    if bg_tab_id and inferred_url and cur_bg_url:
                        from urllib.parse import urlparse as _up_bg
                        h1 = (_up_bg(inferred_url).hostname or "").lower().replace("www.", "")
                        h2 = (_up_bg(cur_bg_url).hostname or "").lower().replace("www.", "")
                        same_bg_site = bool(h1 and h1 == h2)
                    if inferred_url and (not bg_tab_id or not same_bg_site):
                        nav_bg = _dj.cdp.navigate(inferred_url, background=True)
                        if nav_bg and nav_bg.get("ok") and nav_bg.get("tab_id"):
                            bg_tab_id = str(nav_bg["tab_id"])
                            modes_m.set_bg_tab(bg_tab_id, nav_bg.get("url") or inferred_url)
                            print(f"[BG] Opened hidden tab #{bg_tab_id}: {inferred_url} (active tab untouched)", flush=True)
                            if nav_bg.get("items") or nav_bg.get("dom_items"):
                                reuse_dom = {
                                    "ok": True,
                                    "url": nav_bg.get("url", inferred_url),
                                    "title": nav_bg.get("title", ""),
                                    "items": nav_bg.get("items") or nav_bg.get("dom_items") or [],
                                    "file_inputs": nav_bg.get("file_inputs") or [],
                                    "text_excerpt": nav_bg.get("text_excerpt", ""),
                                    "scroll": nav_bg.get("scroll") or {},
                                    "ready_state": nav_bg.get("ready_state", "complete"),
                                    "has_canvas": bool(nav_bg.get("has_canvas")),
                                    "is_loading": bool(nav_bg.get("is_loading")),
                                    "needs_vision": bool(nav_bg.get("needs_vision")),
                                    "modal_open": bool(nav_bg.get("modal_open")),
                                    "tab_id": bg_tab_id,
                                    "background": True,
                                }
                if bg_tab_id:
                    using_bg_tab = True
                    raw_dom = reuse_dom if (reuse_dom and reuse_dom.get("ok")) else _dj.cdp.snapshot(max_items=60, tab_id=bg_tab_id, background=True)
                    reuse_dom = None
                    if raw_dom and raw_dom.get("tab_closed"):
                        modes_m.clear_bg_tab()
                        return {
                            "ok": False,
                            "background_blocked": True,
                            "needs_foreground": True,
                            "mode": "background",
                            "summary": "The hidden background Chrome tab was closed.",
                            "error": "The pinned background tab was closed.",
                        }, last_img
                    if raw_dom and raw_dom.get("ok"):
                        if raw_dom.get("is_loading") and not _dj.GOAL_CANCEL.is_set():
                            dom_wait_deadline = time.monotonic() + 3.5
                            while raw_dom.get("is_loading") and time.monotonic() < dom_wait_deadline and not _dj.GOAL_CANCEL.is_set() and not _dj.APP_EXIT.is_set():
                                time.sleep(0.25)
                                nxt_dom = _dj.cdp.snapshot(max_items=60, tab_id=bg_tab_id, background=True)
                                if nxt_dom and nxt_dom.get("ok"):
                                    raw_dom = nxt_dom
                                else:
                                    break
                        cdp_dom = raw_dom
                        if cdp_dom.get("has_canvas") or cdp_dom.get("needs_vision"):
                            lbl_tab = cdp_dom.get("title") or cdp_dom.get("url") or f"tab #{bg_tab_id}"
                            msg_vis = (
                                f"Reached '{lbl_tab}' in a background tab without disturbing your active tab, "
                                "but this step requires visual interaction (canvas/seat map/CAPTCHA). Switch to that tab to finish."
                            )
                            print(f"[BG] {msg_vis}", flush=True)
                            return {
                                "ok": False,
                                "background_blocked": True,
                                "needs_foreground": True,
                                "mode": "background",
                                "tab_id": bg_tab_id,
                                "url": cdp_dom.get("url", ""),
                                "summary": msg_vis,
                                "error": msg_vis,
                            }, None
                    else:
                        msg_no = str((raw_dom or {}).get("error") or "Background tab DOM snapshot failed.")
                        return {
                            "ok": False,
                            "background_blocked": True,
                            "needs_foreground": True,
                            "mode": "background",
                            "tab_id": bg_tab_id,
                            "summary": msg_no,
                            "error": msg_no,
                        }, None
            fg_is_cdp = (not using_bg_tab) and _dj.cdp.is_foreground_cdp(active_win)
            ext_pinned_tab = (
                (not using_bg_tab)
                and (not fg_is_cdp)
                and bool(goal_ext_tab_id)
                and hasattr(_dj, "EXT_BRIDGE")
                and _dj.EXT_BRIDGE.is_connected()
            )
            if fg_is_cdp or ext_pinned_tab:
                if ext_pinned_tab:
                    raw_dom = reuse_dom if (reuse_dom and reuse_dom.get("ok")) else _dj.cdp.snapshot(max_items=60, tab_id=goal_ext_tab_id)
                else:
                    raw_dom = reuse_dom if (reuse_dom and reuse_dom.get("ok")) else _dj.cdp.snapshot(max_items=60)
                reuse_dom = None
                if raw_dom and raw_dom.get("ok"):
                    if raw_dom.get("is_loading") and not _dj.GOAL_CANCEL.is_set():
                        # Wait locally for transient loading/skeleton states instead of spending an LLM step on wait_for_screen.
                        dom_wait_deadline = time.monotonic() + 3.5
                        while raw_dom.get("is_loading") and time.monotonic() < dom_wait_deadline and not _dj.GOAL_CANCEL.is_set() and not _dj.APP_EXIT.is_set():
                            time.sleep(0.25)
                            nxt_dom = _dj.cdp.snapshot(max_items=60, tab_id=goal_ext_tab_id) if ext_pinned_tab else _dj.cdp.snapshot(max_items=60)
                            if nxt_dom and nxt_dom.get("ok"):
                                raw_dom = nxt_dom
                            else:
                                break
                    cdp_dom = raw_dom
                else:
                    if ext_pinned_tab and raw_dom and raw_dom.get("tab_closed"):
                        goal_ext_tab_id = ""
                        ext_pinned_tab = False
                    dom_err = str((raw_dom or {}).get("error") or "empty snapshot")[:140]
                    warn_key = (active_win[:80], dom_err)
                    if warn_key != last_dom_warn:
                        last_dom_warn = warn_key
                        print(f"[EXT] DOM snapshot unavailable ({dom_err}); falling back to UIA/OCR.", flush=True)
            elif not using_bg_tab:
                reuse_dom = None
            if cdp_dom is not None:
                need_shot = (
                    not using_bg_tab
                    and not bg_mode
                    and not ext_pinned_tab
                    and (
                        not dom_only_enabled
                        or force_vision
                        or bool(cdp_dom.get("needs_vision"))
                        or bool(cdp_dom.get("has_canvas"))
                        or deep_navigation
                    )
                )
                force_vision = False
                if need_shot:
                    use_sharp = bool(cdp_dom.get("has_canvas")) or deep_navigation
                    shot_dim = max(planner_max_dim, 1440) if use_sharp else planner_max_dim
                    shot_q = max(planner_quality, 75) if use_sharp else planner_quality
                    img_b64 = reuse_img or _dj.capture_screen_jpeg_b64(max_dim=shot_dim, quality=shot_q, grid=True, som=False)
                else:
                    img_b64 = None
                som_tags = []
                items = [
                    {"name": e["label"], "type": e["role"] or e["tag"], "cx": e["x"], "cy": e["y"], "id": e["id"]}
                    for e in cdp_dom.get("items") or []
                ]
            else:
                force_vision = False
                img_b64 = reuse_img or _dj.capture_screen_jpeg_b64(max_dim=planner_max_dim, quality=planner_quality, grid=True, som=True)
                som_tags = _dj.get_som_tags_summary()[:45]
                items = _dj.nav.PREP.take(observed_hwnd, active_win) if step == 1 else None
                if items is None:
                    items = _dj._collect_ui_elements("active", max_depth=20 if deep_navigation else 14,
                                                 max_items=250 if deep_navigation else 80)
            reuse_img = None
            if img_b64:
                last_img = img_b64
            open_wins = sorted({t.strip() for t in _dj.pyautogui.getAllTitles() if t and t.strip()})
            active_ui = [{"name": e["name"], "type": e["type"]} for e in items]
            names = {(e["name"],e["type"]) for e in active_ui}
            newly_visible = [e for e in active_ui if (e["name"],e["type"]) not in previous_controls]
            if step == 1:
                newly_visible = []
                route_id = _dj.nav.route_key(goal, active_win, names)
            previous_controls = names
            if step == 1 and len(active_ui) < 15:
                taskbar_ui = [{"name": e["name"], "type": e["type"]} for e in _dj._collect_ui_elements("taskbar", max_items=35)]
            if cdp_dom is not None:
                visible_text = [cdp_dom["text_excerpt"]] if cdp_dom.get("text_excerpt") else []
            elif len(active_ui) >= 25 and not deep_navigation:
                visible_text = []
            else:
                try:
                    visible_text = _dj._collect_screen_text(max_depth=8, max_items=40)
                except Exception:
                    visible_text = []

            context = {
                "step": step_lbl,
                "active_window": active_win,
                "open_windows": open_wins[:25],
                "visible_text": visible_text,
                "active_ui_elements": [] if cdp_dom is not None else active_ui,
                "taskbar_ui_elements": taskbar_ui,
                "tags": som_tags,
                "newly_visible_controls": newly_visible[:30],
                "previous_verified_route": _dj.nav.ROUTES.get(route_id, ()),
                "expanded_scan": deep_navigation,
                "vision_attached": img_b64 is not None,
            }
            if skip_decisions_once:
                context["skip_decisions"] = True
                skip_decisions_once = False
            if cdp_dom is not None:
                scroll_info = cdp_dom.get("scroll") or {}
                context["cdp_dom"] = {
                    "url": cdp_dom.get("url", ""),
                    "title": cdp_dom.get("title", ""),
                    "tab_count": cdp_dom.get("tab_count", 1),
                    "tabs": cdp_dom.get("tabs", []),
                    "scroll": scroll_info,
                    "items": (cdp_dom.get("items") or [])[:50],
                    "file_inputs": (cdp_dom.get("file_inputs") or [])[:12],
                    "text_excerpt": cdp_dom.get("text_excerpt", ""),
                    "modal_open": bool(cdp_dom.get("modal_open")),
                    "has_canvas": bool(cdp_dom.get("has_canvas")),
                    "is_loading": bool(cdp_dom.get("is_loading")),
                    "needs_vision": bool(cdp_dom.get("needs_vision")),
                }
                if int(scroll_info.get("max_y") or 0) >= 4000:
                    context["cdp_dom"]["scroll_tip"] = (
                        "Long page: use press_hotkey(['ctrl', 'f']) then type_text(text='<theater/item name>', press_enter=True) FIRST instead of scrolling "
                        "(check '0/0' vs '1/N' in the Find bar; in Background mode use cdp_scroll(target='<name>'))."
                    )
            if bg_mode:
                context["background_mode"] = True
                context["background_instruction"] = (
                    "BACKGROUND MODE ACTIVE: You are controlling an INACTIVE hidden Chrome tab via DOM ONLY "
                    "while the user stays on their own tab/app. NEVER emit click_tag, click_screen, press_hotkey, "
                    "open_app, focus_window, scroll_screen, or see_screen. ONLY use cdp_navigate, cdp_click, "
                    "cdp_type, cdp_select, cdp_scroll, wait, done, or failed. If a step requires visual view "
                    "(canvas seat map, CAPTCHA, or payment/OTP), return action='failed' explaining the user should switch to that tab."
                )

            if deep_navigation:
                context["exploration"] = explorer.observe(_dj, observed_hwnd, active_win)
            if motion:
                x, y, before, prior_names = motion
                after = _dj._screen_patch(x, y, 150, 110)
                if before is not None and after is not None and before.shape == after.shape:
                    if prior_names == names and not _dj._patch_changed(before, after):
                        context["navigation_hint"] = "Pane unchanged. Try another pane or keyboard navigation in a focused menu."
                        last_fail_sig = act_sig
                motion = None
            new_steers = _dj._drain_goal_steers(force_flush=True)
            if new_steers:
                goal_steers.extend(new_steers)
                del goal_steers[:-6]
                for s in new_steers:
                    history.append({"step": step, "action": "user_steering", "note": s})
                attempted.clear()
                repeat_counts.clear()
                stall_streak = 0
                last_fail_sig = None
                done_recheck_count = 0
                deep_navigation = False
            effective_goal = (
                f"{goal}\n\n[USER STEERING — HIGHEST PRIORITY, OVERRIDE CONFLICTING EARLIER DETAILS]: "
                + " | ".join(goal_steers)
                if goal_steers else goal
            )
            if goal_steers:
                context["user_corrections"] = list(goal_steers)
            t_scan = time.monotonic() - t_step0
            if (not using_bg_tab) and (observed_hwnd != _dj._uia_fg_hwnd() or active_win != _dj._active_window_title()) and free_retries < MAX_FREE_RETRIES:
                free_retries += 1
                new_win = _dj._active_window_title()
                print(f"[GOAL {step_lbl}] Window changed during scan ({active_win!r} -> {new_win!r}); rescanning.", flush=True)
                reuse_img = None
                continue
            t_plan0 = time.monotonic()
            try:
                plan = _dj._plan_next_step(effective_goal, img_b64, context, history)
                _dj._PLANNER_CONSECUTIVE_ERRS = 0
                _dj._PLANNER_COOLDOWN_UNTIL = 0.0
            except Exception as e:
                print(f"[GOAL {step_lbl}] planner error: {e}", flush=True)
                err_str = str(e)
                low_err = err_str.lower()
                if isinstance(e, InterruptedError) or _dj.GOAL_CANCEL.is_set() or "cancelled" in low_err:
                    return {
                        "ok": False,
                        "cancelled": True,
                        "goal": goal,
                        "steps_taken": step - 1,
                        "summary": "Stopped.",
                        "note": "Do NOT restart or resume this cancelled goal unless the user asks again.",
                    }, last_img
                if any(tok in low_err for tok in ("429", "404", "500", "502", "503", "504", "service unavailable", "timed out")) or isinstance(e, TimeoutError):
                    _dj._PLANNER_CONSECUTIVE_ERRS += 1
                    cd_secs = 10.0 if _dj._PLANNER_CONSECUTIVE_ERRS == 1 else (20.0 if _dj._PLANNER_CONSECUTIVE_ERRS == 2 else 45.0)
                    _dj._PLANNER_COOLDOWN_UNTIL = time.monotonic() + cd_secs
                    return {
                        "ok": False,
                        "planner_unavailable": True,
                        "goal": goal,
                        "steps_taken": step - 1,
                        "error": err_str,
                        "instruction": (
                            "Planner API timed out or is unavailable. Do NOT retry execute_goal right now. "
                            "Use direct tools like click_ui_element, click_screen, press_hotkey, or focus_window instead."
                        ),
                    }, last_img
                history.append({"step": step, "error": f"planner_error: {e}"})
                step += 1
                continue

            if _dj.GOAL_CANCEL.is_set():
                return {
                    "ok": False,
                    "cancelled": True,
                    "goal": goal,
                    "steps_taken": step - 1,
                    "summary": "Stopped.",
                    "note": "Do NOT restart or resume this cancelled goal unless the user asks again.",
                }, last_img

            action = str(plan.get("action") or "").strip()
            late_steers = _dj._drain_goal_steers(force_flush=True)
            if late_steers:
                goal_steers.extend(late_steers)
                del goal_steers[:-6]
                attempted.clear()
                repeat_counts.clear()
                stall_streak = 0
                last_fail_sig = None
                done_recheck_count = 0
                deep_navigation = False
                for s in late_steers:
                    history.append({
                        "step": step,
                        "action": "user_steering",
                        "note": s,
                        "skipped_stale_action": f"{action}({plan.get('args') or {}})",
                    })
                print(f"[GOAL {step_lbl}] Replanning with new user steering (skipped stale {action}).", flush=True)
                if free_retries < MAX_FREE_RETRIES:
                    free_retries += 1
                else:
                    step += 1
                continue
            action_args = plan.get("args") or {}
            thought = str(plan.get("thought") or "")
            summary = str(plan.get("summary") or "")
            t_plan = time.monotonic() - t_plan0
            mode_tag = "dec" if plan.get("_via_decision") else ("dom" if img_b64 is None else ("dom+img" if cdp_dom is not None else "ui+img"))
            print(f"[GOAL {step_lbl}] ({mode_tag}, scan={t_scan:.2f}s, plan={t_plan:.2f}s) {thought} -> {action}({action_args})", flush=True)

            if _dj.APP_EXIT.is_set() or _dj.GOAL_CANCEL.is_set():
                return {"ok": False, "cancelled": True, "summary": "Stopped."}, last_img
            if not using_bg_tab and not bg_mode:
                abort_p2, resumed_p2 = _check_and_wait_pause(False)
                if abort_p2:
                    return {"ok": False, "cancelled": True, "summary": "Stopped."}, last_img
                if resumed_p2:
                    continue
            if action == "see_screen":
                consec_see_screen += 1
                if img_b64 is not None:
                    history.append({
                        "step": step,
                        "action": "see_screen",
                        "result": {
                            "ok": True,
                            "already_attached": True,
                            "hint": (
                                "STOP calling see_screen — a fresh screenshot IS already attached (vision_attached=true)! "
                                "Act directly right now using click_screen(x, y), cdp_click, cdp_scroll, click_tag, or press_hotkey."
                            ),
                        },
                    })
                    step += 1
                else:
                    force_vision = True
                    reuse_img = None
                    if consec_see_screen == 1 and free_retries < MAX_FREE_RETRIES:
                        free_retries += 1
                    else:
                        history.append({"step": step, "action": "see_screen", "result": {"ok": True, "vision_requested": True}})
                        step += 1
                continue
            consec_see_screen = 0
            if (not using_bg_tab) and (observed_hwnd != _dj._uia_fg_hwnd() or active_win != _dj._active_window_title()):
                new_win = _dj._active_window_title()
                print(f"    ↳ skipped: window changed during planning ({active_win!r} -> {new_win!r})", flush=True)
                history.append({"step": step, "action": "reinspect", "result": {"error": "Window changed during planning."}})
                if free_retries < MAX_FREE_RETRIES:
                    free_retries += 1
                else:
                    step += 1
                continue
            if action in ("scroll_screen", "hover_screen") and last_fail_sig == (
                    action, _dj.json.dumps(action_args, sort_keys=True, ensure_ascii=False)):
                action, summary = "failed", "Pane stalled. Try another route."
            if action in ("click_screen", "click_ui_element", "click_tag"):
                signature = (observed_hwnd, frozenset(names), tuple(visible_text), action, _resolve_action_identity(_dj, action, action_args))
                if signature in attempted:
                    action, summary = "failed", "Repeated target in the same view."
                else:
                    attempted.add(signature)
            if action in ("failed", "explore") and has_more_steps and not _dj.explore.blocked(plan):
                explicit = action == "explore"
                old_target = explorer.target
                if explicit:
                    explorer.focus(action_args.get("target"))
                if not deep_navigation:
                    deep_navigation = True
                    if not explicit:
                        history.append({"step":step, "action":"inspect_navigation", "result":{
                            "ok":False, "error":summary,
                            "hint":"Inspect newly listed routes, search, and alternate parents before giving up."}})
                        step += 1
                        continue
                if "exploration" not in context or (old_target != explorer.target and "id" not in action_args):
                    explorer.observe(_dj, observed_hwnd, active_win)
                # Route IDs belong to the view the planner received, never a new scan.
                route_index = action_args.get("id") if explicit and "exploration" in context else None
                outcome = explorer.attempt(_dj, observed_hwnd, active_win, route_index)
                if outcome is not None:
                    _dj.nav.PREP.invalidate()
                    _dj._invalidate_som_tags()
                    history.append({"step":step,"action":"explore","result":outcome})
                    last_fail_sig = None
                    step += 1
                    continue
                fallback = None
                if route_index is None:
                    fallback = explorer.fallback(items, *_dj.pyautogui.size())
                if fallback:
                    action, action_args = fallback
                    if action == "click_ui_element":
                        if action_args["name"] in route:
                            step += 1
                            continue
                        action_args["_explore_exact"] = True
                    print(f"[EXPLORE] {action}", flush=True)
                elif explicit:
                    history.append({"step":step,"action":"explore","result":{"ok":False,
                        "hint":"No matching native route. Use screenshot to locate app search, tabs, hover menus, or aim scroll_screen inside a different pane. Do not repeat an empty scan."}})
                    step += 1
                    continue
            if action == "explore":
                action = "failed"
                summary = summary or "Could not verify another path within the remaining steps."
            if action == "failed":
                _dj.nav.ROUTES.pop(route_id, None)
            if action == "done":
                open_popup = _dj._detect_open_confirmation_popup(items)
                if open_popup is not None and _dj._is_blocking_confirmation_popup(open_popup):
                    btn_names = [b["name"] for b in (open_popup.get("buttons") or []) if b.get("name")]
                    btn_hint = f" ({', '.join(btn_names[:4])})" if btn_names else ""
                    popup_rem = [
                        f"Complete or resolve the open confirmation dialog '{open_popup['prompt']}'{btn_hint} and verify it closed."
                    ]
                    print(f"[GOAL VERIFY] Blocked completion — confirmation popup still open: {open_popup['prompt']}", flush=True)
                    done_recheck_count += 1
                    if done_recheck_count <= MAX_DONE_RECHECKS and has_more_steps:
                        reuse_img = None
                        history.append({
                            "step": step,
                            "action": "verify_completion",
                            "result": {
                                "ok": False,
                                "goal_completed": False,
                                "confirmation_popup_open": True,
                                "popup_prompt": open_popup["prompt"],
                                "popup_buttons": open_popup.get("buttons") or [],
                                "remaining_steps": popup_rem,
                                "hint": "A confirmation popup is still open! Do NOT return done — click the exact requested popup option (or fail/ask if ambiguous), then verify it closed.",
                            },
                        })
                        step += 1
                        continue
                    fail_summary = f"Goal not completed — confirmation popup still open: {open_popup['prompt']}"
                    print(f"[GOAL INCOMPLETE] {fail_summary}\n", flush=True)
                    return {
                        "ok": False,
                        "goal": goal,
                        "steps_taken": step,
                        "summary": fail_summary,
                        "error": fail_summary,
                        "remaining_steps": popup_rem,
                        "active_window": active_win,
                    }, last_img

                verify_img = img_b64
                verify_context = dict(context)
                if open_popup is not None:
                    verify_context["possible_popup"] = open_popup
                try:
                    if cdp_dom is not None:
                        fresh_dom = (
                            _dj.cdp.snapshot(max_items=60, tab_id=bg_tab_id, background=True)
                            if using_bg_tab
                            else _dj.cdp.snapshot(max_items=60)
                        )
                        if fresh_dom and fresh_dom.get("ok"):
                            verify_context["cdp_dom"] = {
                                "url": fresh_dom.get("url", ""),
                                "title": fresh_dom.get("title", ""),
                                "tab_count": fresh_dom.get("tab_count", 1),
                                "tabs": fresh_dom.get("tabs", []),
                                "scroll": fresh_dom.get("scroll", {}),
                                "items": (fresh_dom.get("items") or [])[:50],
                                "file_inputs": (fresh_dom.get("file_inputs") or [])[:12],
                                "text_excerpt": fresh_dom.get("text_excerpt", ""),
                            }
                    if not using_bg_tab and not ext_pinned_tab:
                        fresh_verify_img = _dj.capture_screen_jpeg_b64(max_dim=planner_max_dim, quality=planner_quality, grid=True, som=False)
                        if fresh_verify_img:
                            verify_img = fresh_verify_img
                            last_img = fresh_verify_img
                    else:
                        verify_img = None
                except Exception:
                    pass
                _dj.nav.LOCAL.last_verify = None
                try:
                    proof = _dj.nav.check_final(_dj, effective_goal, verify_img, verify_context, plan)
                finally:
                    verdict = getattr(_dj.nav.LOCAL, "last_verify", None)
                    _dj.nav.LOCAL.last_verify = None
                if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
                    return {"ok": False, "cancelled": True, "summary": "Stopped."}, last_img
                verify_steers = _dj._drain_goal_steers(force_flush=True)
                if verify_steers:
                    goal_steers.extend(verify_steers)
                    del goal_steers[:-6]
                    attempted.clear()
                    repeat_counts.clear()
                    stall_streak = 0
                    last_fail_sig = None
                    done_recheck_count = 0
                    deep_navigation = False
                    reuse_img = None
                    for s in verify_steers:
                        history.append({"step": step, "action": "user_steering", "note": s})
                    if has_more_steps:
                        print(f"[GOAL VERIFY] Paused completion — new user steering arrived.", flush=True)
                        step += 1
                        continue
                    fail_summary = "Goal not finished — new user steering arrived: " + " | ".join(verify_steers)
                    print(f"[GOAL INCOMPLETE] {fail_summary}\n", flush=True)
                    return {
                        "ok": False,
                        "goal": goal,
                        "steps_taken": step,
                        "summary": fail_summary,
                        "error": fail_summary,
                        "remaining_steps": list(verify_steers),
                        "active_window": _dj._active_window_title(),
                    }, last_img
                win_changed = (not using_bg_tab) and (observed_hwnd != _dj._uia_fg_hwnd() or active_win != _dj._active_window_title())
                remaining_steps = list(verdict.get("remaining_steps") or []) if isinstance(verdict, dict) else []
                verify_reason = str(verdict.get("reason") or "") if isinstance(verdict, dict) else ""
                if not proof or remaining_steps or win_changed:
                    if win_changed and not verify_reason:
                        verify_reason = "Active window changed during final verification."
                    if remaining_steps:
                        print(f"[GOAL VERIFY] Incomplete — remaining steps: {remaining_steps}", flush=True)
                    else:
                        print(f"[GOAL VERIFY] Incomplete — {verify_reason or 'final state unconfirmed.'}", flush=True)
                    done_recheck_count += 1
                    if done_recheck_count <= MAX_DONE_RECHECKS and has_more_steps:
                        reuse_img = None
                        history.append({
                            "step": step,
                            "action": "verify_completion",
                            "result": {
                                "ok": False,
                                "goal_completed": False,
                                "remaining_steps": remaining_steps,
                                "reason": verify_reason or "Final state unconfirmed.",
                                "hint": (
                                    "Goal is NOT complete yet — execute the remaining_steps above before calling done again; never repeat already-completed actions."
                                    if remaining_steps
                                    else "Final state unconfirmed. Inspect fresh view for any missing steps or unverified outcomes, never repeat completed actions."
                                ),
                            },
                        })
                        step += 1
                        continue
                    rem_msg = "; ".join(remaining_steps[:4])
                    fail_summary = (
                        f"Goal not fully completed — remaining steps: {rem_msg}"
                        if rem_msg
                        else (verify_reason or "Could not verify the final outcome.")
                    )
                    print(f"[GOAL INCOMPLETE] {fail_summary}\n", flush=True)
                    return {
                        "ok": False,
                        "goal": goal,
                        "steps_taken": step,
                        "summary": fail_summary,
                        "error": fail_summary,
                        "remaining_steps": remaining_steps,
                        "active_window": _dj._active_window_title(),
                    }, last_img
                print(f"[GOAL VERIFY] Verified complete — {proof}", flush=True)
                _dj.nav.remember(route_id, route)
                evidence_text = str(plan.get("evidence") or "").strip()
                is_dec_proof = proof.startswith("Verified via ")
                final_summary = (summary or evidence_text or proof) if is_dec_proof else (summary or proof)
                final_evidence = (evidence_text or proof) if is_dec_proof else proof
                print(f"[GOAL DONE] {final_summary}\n", flush=True)
                return {
                    "ok": True,
                    "goal": goal,
                    "steps_taken": step - 1,
                    "summary": final_summary,
                    "evidence": final_evidence,
                    "verification": proof,
                    "verified": True,
                    "active_window": active_win,
                }, last_img

            if action == "failed":
                print(f"[GOAL FAILED] {summary}\n", flush=True)
                msg_fail = summary or "Couldn't finish that."
                is_cancelled = str(plan.get("reason") or "").strip().lower() == "cancelled"
                out_fail = {
                    "ok": False,
                    "goal": goal,
                    "steps_taken": step - 1,
                    "error": msg_fail,
                    "summary": msg_fail,
                    "active_window": active_win,
                }
                if is_cancelled:
                    out_fail["cancelled"] = True
                    out_fail["note"] = "Do NOT restart or resume this cancelled goal or claim it completed unless the user asks again."
                return out_fail, last_img

            if action == "wait":
                secs = max(0.25, min(4.0, float(action_args.get("seconds") or 1.5)))
                w_base = _dj._screen_thumb_gray()
                w_res, w_img = _dj._wait_for_screen_settle(
                    max_seconds=secs,
                    min_wait=0.12,
                    poll_interval=0.14,
                    require_change_from=w_base,
                    grid=True,
                    cancel_event=_dj.GOAL_CANCEL,
                )
                if w_img:
                    last_img = w_img
                    reuse_img = w_img
                last_step_unverified = False
                done_recheck_count = 0
                history.append({"step": step, "thought": thought, "action": action, "result": w_res})
                print(f"    ↳ smart-wait: settled={w_res.get('settled')} waited={w_res.get('waited')}s changed={w_res.get('changed')}", flush=True)
                step += 1
                continue

            if action in ("click_ui_element", "click_tag", "focus_window", "open_app", "manage_tabs", "type_text", "press_hotkey", "hover_screen", "scroll_screen", "click_screen", "read_image_text", "cdp_open", "cdp_snapshot", "cdp_click", "cdp_type", "cdp_select", "cdp_scroll", "cdp_navigate", "upload_file", "wait_for_screen"):
                act_sig = (action, _resolve_action_identity(_dj, action, action_args))
                dom_url = str((cdp_dom or {}).get("url") or "")
                scroll_y = int(((cdp_dom or {}).get("scroll") or {}).get("y") or 0)
                loop_key = (observed_hwnd, dom_url or active_win, scroll_y, act_sig[0], act_sig[1])
                is_scroll_or_wait = action in ("scroll_screen", "cdp_scroll", "wait_for_screen")
                if not is_scroll_or_wait:
                    repeat_counts[loop_key] = repeat_counts.get(loop_key, 0) + 1
                if not is_scroll_or_wait and repeat_counts.get(loop_key, 0) >= 2:
                    # Skip duplicate click without aborting the goal; hand off to full planner on next step
                    # (fixes BookMyShow 'How many seats? - 3' repeating under gemini-decision-2 instead of clicking 'Select Seats').
                    skip_decisions_once = True
                    stall_streak += 1
                    history.append({
                        "step": step,
                        "thought": thought,
                        "action": action,
                        "args": action_args,
                        "result": {
                            "ok": False,
                            "duplicate_action_skipped": True,
                            "error": (
                                f"Skipped duplicate {action}({action_args}) already executed in this view. "
                                "Pick a DIFFERENT button/control now (e.g. 'Select Seats', 'Proceed', 'Continue', 'Pay', or scroll)."
                            ),
                        },
                    })
                    if stall_streak >= MAX_STALL_STREAK:
                        msg_stall = f"Stopped after {stall_streak} consecutive steps made no progress."
                        print(f"[GOAL STALL] {msg_stall}\n", flush=True)
                        return {
                            "ok": False,
                            "goal": goal,
                            "steps_taken": step - 1,
                            "error": msg_stall,
                            "summary": msg_stall,
                            "active_window": _dj._active_window_title(),
                            "history": history[-4:],
                        }, last_img
                    step += 1
                    continue
                if last_fail_sig is not None and act_sig == last_fail_sig:
                    history.append({
                        "step": step,
                        "thought": thought,
                        "action": action,
                        "args": action_args,
                        "result": {
                            "ok": False,
                            "loop_blocked": True,
                            "error": "Blocked repeating the exact same failing/no-change action. Choose a different strategy (click_tag, hotkey, focus_window, open_app, or click_screen).",
                        },
                    })
                    print(f"    ↳ blocked duplicate failing action: {action}({action_args})", flush=True)
                    step += 1
                    continue
                try:
                    if action == "scroll_screen" and ("x" not in action_args or "y" not in action_args):
                        action_args = {**action_args, "x": action_args.get("x", 500), "y": action_args.get("y", 500)}
                    if action in ("scroll_screen", "hover_screen"):
                        x, y, _, _ = _dj._resolve_screen_xy(float(action_args["x"]), float(action_args["y"]))
                        motion = (x, y, _dj._screen_patch(x, y, 150, 110), names)
                    _dj.nav.LOCAL.next_frame = has_more_steps
                    _dj.nav.LOCAL.observed = observed_hwnd
                    t_act0 = time.monotonic()
                    try:
                        if gp is not None and not using_bg_tab and not bg_mode:
                            gp.mark_agent_input(450)
                        call_args = action_args
                        if (
                            not using_bg_tab
                            and ext_pinned_tab
                            and goal_ext_tab_id
                            and action in ("cdp_click", "cdp_type", "cdp_select", "cdp_scroll", "cdp_navigate")
                            and "tab_id" not in action_args
                        ):
                            call_args = {**action_args, "tab_id": goal_ext_tab_id}
                        res, after_img = _dj.run_tool(action, call_args)
                    finally:
                        t_act = time.monotonic() - t_act0
                        _dj.nav.LOCAL.next_frame = False
                        _dj.nav.LOCAL.observed = None
                        if gp is not None and not using_bg_tab and not bg_mode:
                            base_cursor, base_tick = gp.mark_agent_input(450)
                    if _dj.GOAL_CANCEL.is_set() or _dj.APP_EXIT.is_set():
                        return {
                            "ok": False,
                            "cancelled": True,
                            "goal": goal,
                            "steps_taken": step,
                            "summary": "Stopped.",
                            "note": "Do NOT restart or resume this cancelled goal unless the user asks again.",
                        }, after_img or last_img
                    if isinstance(res, dict) and res.get("background_blocked"):
                        print(f"[BG] Stopped goal cleanly — needs foreground Drive mode ({res.get('error')})", flush=True)
                        return res, after_img or last_img
                    if using_bg_tab and isinstance(res, dict) and modes_m is not None:
                        if res.get("new_tab_id"):
                            modes_m.set_bg_tab(res["new_tab_id"], res.get("url") or "")
                        elif res.get("tab_id") and action in ("cdp_navigate", "cdp_click"):
                            modes_m.set_bg_tab(res["tab_id"], res.get("url") or "")
                    if action == "click_ui_element" and res.get("ok") and res.get("screen_changed") is not False:
                        label = str(res.get("clicked") or "")
                        if label and len(label) <= 80 and (label, res.get("type")) in names:
                            route.append(label)
                    if after_img:
                        last_img = after_img
                        reuse_img = after_img
                    if not using_bg_tab and isinstance(res, dict) and res.get("via") == "extension" and res.get("ok"):
                        if res.get("new_tab_id"):
                            goal_ext_tab_id = str(res["new_tab_id"])
                        elif res.get("tab_id"):
                            goal_ext_tab_id = str(res["tab_id"])
                    if action in ("open_app", "cdp_click", "cdp_type", "cdp_select", "cdp_scroll", "cdp_navigate") and res.get("ok") and ("items" in res or "dom_items" in res):
                        snap_items = res.get("items") if isinstance(res.get("items"), list) else res.get("dom_items")
                        reuse_dom = {
                            "ok": True,
                            "url": res.get("url", ""),
                            "title": res.get("title", ""),
                            "items": snap_items or [],
                            "file_inputs": res.get("file_inputs") or [],
                            "text_excerpt": res.get("text_excerpt", ""),
                            "scroll": res.get("scroll") or {},
                            "ready_state": res.get("ready_state", "complete"),
                            "has_canvas": bool(res.get("has_canvas")),
                            "is_loading": bool(res.get("is_loading")),
                            "needs_vision": bool(res.get("needs_vision")),
                            "modal_open": bool(res.get("modal_open")),
                        }
                    else:
                        reuse_dom = None
                    compact = {k: v for k, v in res.items() if k not in ("verify", "tags", "elements", "matches", "available_elements", "items", "dom_items", "file_inputs")}
                    failed_or_flat = (
                        res.get("ok") is False
                        or (
                            res.get("screen_changed") is False
                            and res.get("type") not in ("Edit", "ComboBox")
                            and action not in ("wait_for_screen",)
                        )
                    )
                    if failed_or_flat and action in ("click_ui_element", "click_tag", "click_screen", "scroll_screen", "hover_screen"):
                        deep_navigation = True
                        if action == "click_ui_element":
                            explorer.focus(action_args.get("name"))
                    last_step_unverified = failed_or_flat
                    if not failed_or_flat:
                        done_recheck_count = 0
                        stall_streak = 0
                    else:
                        stall_streak += 1
                    last_fail_sig = act_sig if failed_or_flat else None
                    history.append({"step": step, "thought": thought, "action": action, "args": action_args, "result": compact})
                    print(f"    ↳ act={t_act:.2f}s result: {compact}", flush=True)
                    if stall_streak >= MAX_STALL_STREAK:
                        msg_stall = f"Stopped after {stall_streak} consecutive steps made no progress."
                        print(f"[GOAL STALL] {msg_stall}\n", flush=True)
                        return {
                            "ok": False,
                            "goal": goal,
                            "steps_taken": step,
                            "error": msg_stall,
                            "summary": msg_stall,
                            "instruction": (
                                "The goal is NOT complete — multiple steps made no progress. "
                                "Do NOT claim it succeeded; report honestly what step was reached and ask how to proceed."
                            ),
                            "active_window": _dj._active_window_title(),
                            "history": history[-4:],
                        }, last_img
                except Exception as e:
                    last_step_unverified = True
                    last_fail_sig = act_sig
                    history.append({"step": step, "thought": thought, "action": action, "args": action_args, "result": {"ok": False, "error": str(e)}})
            else:
                history.append({"step": step, "thought": thought, "action": action, "result": {"ok": False, "error": f"Unsupported action '{action}'"}})
            step += 1

        msg_limit = f"Stopped after {max_steps} steps before completing the goal."
        return {
            "ok": False,
            "goal": goal,
            "steps_taken": max_steps,
            "error": msg_limit,
            "summary": f"Stopped after {max_steps} steps.",
            "instruction": (
                "The goal is NOT complete — do NOT claim it succeeded or blindly click stale tags. "
                "Report honestly what step was reached and ask whether to continue."
            ),
            "active_window": _dj._active_window_title(),
            "history": history[-4:],
        }, last_img
    finally:
        if getattr(_dj, "goal_pause", None) is not None:
            _dj.goal_pause.clear_pause_state()
        _dj._clear_goal_steers()
        _dj.GOAL_ACTIVE.clear()


def prewarm_api_connections(_dj, count: int = 2) -> dict:
    """Pre-warm keep-alive TCP/TLS sockets for Gemini Planner & Decisions with zero quota cost."""
    warmed_planner = 0
    sessions = []
    for _ in range(max(1, min(3, int(count)))):
        sess = _dj._new_planner_http_session()
        try:
            sess.head("https://generativelanguage.googleapis.com/", timeout=3.0)
            sessions.append(sess)
            warmed_planner += 1
        except Exception:
            try:
                sess.close()
            except Exception:
                pass
    for sess in sessions:
        _dj._return_planner_http_session(sess, pooled=True)
    warmed_dec = 0
    try:
        warmed_dec = _dj.decisions.prewarm(count=1)
    except Exception:
        warmed_dec = 0
    return {"planner": warmed_planner, "decisions": warmed_dec}
