import argparse
import os
import sys
import traceback
from tkinter import messagebox

import jarvis_config

if "--native-host" in sys.argv[1:]:
    import jarvis_native_host
    raise SystemExit(jarvis_native_host.run_stdio_loop())

jarvis_config.setup_windowless_logging()


def launch():
    parser = argparse.ArgumentParser(description="Desktop Jarvis Skydive Overlay")
    parser.add_argument("--live-screen", action="store_true", default=True, help="Continuously stream screen frames (default on)")
    parser.add_argument("--fps", type=float, default=0.5, help="Screen stream rate in FPS")
    parser.add_argument("--model", type=str, default=None, help="Gemini Live model name")
    parser.add_argument("--replies", action="store_true", help="Start with spoken replies unmuted")
    parser.add_argument("--setup", action="store_true", help="Open the Gemini API key setup dialog before starting")
    parser.add_argument("--diag", action="store_true", help="Run non-destructive runtime diagnostic and exit")
    args = parser.parse_args()

    if args.diag:
        import time
        import traceback as _tb
        import desktop_jarvis
        diag_path = jarvis_config.get_user_config_dir() / "diag.txt"
        diag_path.parent.mkdir(parents=True, exist_ok=True)
        out = []
        try:
            t0 = time.monotonic()
            from jarvis_speech import Recognizer
            decoder = Recognizer()
            decoder.feed(bytes(2048))
            out.append("Local speech ready")
            apps = desktop_jarvis._get_start_apps(force_refresh=True)
            out.append(f"_get_start_apps: {len(apps)} items in {time.monotonic()-t0:.2f}s")
            for q in ("PowerPoint", "Antigravity", "Antigravity IDE", "Spotify"):
                t1 = time.monotonic()
                m = desktop_jarvis._find_start_app(q)
                out.append(f"_find_start_app({q!r}): {m} ({time.monotonic()-t1:.3f}s)")
            t2 = time.monotonic()
            tb = desktop_jarvis._find_ui_elements_by_name("spotify", scope="taskbar")
            out.append(f"_find_ui_elements_by_name(spotify, taskbar): {len(tb)} in {time.monotonic()-t2:.2f}s")
            t3 = time.monotonic()
            lw, _ = desktop_jarvis.run_tool("list_open_windows", {})
            out.append(f"list_open_windows ({time.monotonic()-t3:.2f}s): {lw.get('open_windows')}")
        except Exception as exc:
            out.append("DIAG_EXC: " + _tb.format_exc())
        diag_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        return

    # First-run 3-step onboarding wizard (API keys -> allowed folders -> Chrome extension auto-pair).
    import jarvis_state
    if not jarvis_state.STATE.is_enabled():
        jarvis_state.STATE.enable()
    if args.setup:
        if not jarvis_config.ensure_api_keys(force=True):
            return
    else:
        import jarvis_onboarding
        if jarvis_onboarding.needs_onboarding():
            jarvis_onboarding.show_onboarding_wizard()
            if not jarvis_config.load_gemini_keys():
                return
        elif not jarvis_config.ensure_api_keys(force=False):
            return

    import threading
    import desktop_jarvis
    import jarvis_hotkeys
    from overlay import Overlay, Session, run_session

    threading.Thread(target=desktop_jarvis._ensure_ocr_worker, daemon=True).start()
    desktop_jarvis.init_persistent_state()
    if desktop_jarvis.EXT_BRIDGE.start():
        print(f"[EXT] Listening on ws://127.0.0.1:{desktop_jarvis.EXT_BRIDGE.port} for Jarvis DOM Bridge extension.", flush=True)
    if os.getenv("JARVIS_AUTO_MONITOR", "1").strip() != "0":
        desktop_jarvis.SCREEN_MONITOR.start(
            desktop_jarvis,
            auto_skip_ads=True,
            skip_intros=True,
            auto_dismiss_popups=True,
            proactive_alerts=True,
            poll_seconds=1.5,
        )
        print("[MONITOR] Continuous background monitoring ACTIVE (ads, intros, safe popups, alerts, custom rules).", flush=True)

    if not args.model:
        args.model = os.getenv("GEMINI_LIVE_MODEL", desktop_jarvis.MODEL).strip() or desktop_jarvis.MODEL

    ui = Overlay(args, Session, run_session)

    def _on_double_esc():
        desktop_jarvis.emergency_stop("Double-tap Esc")
        def _ui_clear():
            bar = getattr(ui, "_input_bar", None)
            if bar is not None and bar.is_open():
                bar.close()
        try:
            ui.root.after(0, _ui_clear)
        except Exception:
            pass

    kill_switch = jarvis_hotkeys.DoubleEscKillSwitch(_on_double_esc)
    kill_switch.start()
    hotkeys = jarvis_hotkeys.GlobalHotkeyManager(
        on_toggle_mic=lambda: ui.root.after(0, lambda: ui._activate_zone("mic")),
        on_summon_input=lambda: ui.root.after(0, ui._toggle_input_bar),
        on_toggle_pause=lambda: ui.root.after(0, ui.toggle_pause),
    )
    hotkeys.start()
    try:
        ui.start()
        ui.run()
    finally:
        kill_switch.stop()
        hotkeys.stop()
        desktop_jarvis.APP_EXIT.set()
        desktop_jarvis.SCREEN_MONITOR.stop()
        desktop_jarvis.EXT_BRIDGE.stop()
        desktop_jarvis.file_index.INDEX.stop_watcher()
        desktop_jarvis.state_store.STATE.save_now()
        desktop_jarvis._stop_ocr_worker()


if __name__ == "__main__":
    try:
        launch()
    except Exception as exc:
        traceback.print_exc()
        try:
            messagebox.showerror("Jarvis-Beta Error", f"Failed to start Jarvis-Beta:\n\n{exc}")
        except Exception:
            pass
        sys.exit(1)
