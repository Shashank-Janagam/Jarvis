"""Unit tests for ported micro-optimizations."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import types
import unittest
from unittest import mock

import jarvis_tools as jt
import jarvis_windows as jw


class MicroOptimizationsTests(unittest.TestCase):
    def setUp(self):
        jt._SPOTIFY_PLAY_CACHE.clear()

    def test_dedupe_spatial_candidates_same_label_only(self):
        items = [
            {"name": "Book", "type": "Button", "cx": 100, "cy": 100},
            {"name": "Book", "type": "Button", "cx": 115, "cy": 110},   # dup within 32px
            {"name": "Cancel", "type": "Button", "cx": 110, "cy": 105}, # distinct label kept
            {"name": "Book", "type": "Button", "cx": 180, "cy": 100},   # >32px kept
        ]
        out = jt._dedupe_spatial_candidates(items, radius_px=32)
        self.assertEqual(len(out), 3)
        self.assertEqual([(x["name"], x["cx"]) for x in out], [("Book", 100), ("Cancel", 110), ("Book", 180)])

    def test_spotify_cache_hit_and_fresh_search_bypass(self):
        jt._store_spotify_button_cache("Spotify", "Play Shape of You", 500, 300)
        dj_ok = types.SimpleNamespace(_LAST_SEARCH_TYPED_TS=0.0)
        hit = jt._lookup_spotify_exact_button(dj_ok, "play shape of you", "Spotify")
        self.assertIsNotNone(hit)
        self.assertEqual((hit["cx"], hit["cy"]), (500, 300))

        # Within 3s of typing a search, cache must be bypassed (no UIA root -> returns None).
        dj_fresh = types.SimpleNamespace(
            _LAST_SEARCH_TYPED_TS=time.monotonic(),
            pyautogui=types.SimpleNamespace(size=lambda: (1920, 1080)),
            auto=mock.MagicMock(),
            _uia_root=lambda scope: None,
        )
        miss = jt._lookup_spotify_exact_button(dj_fresh, "play shape of you", "Spotify")
        self.assertIsNone(miss)

    def test_spotify_cache_prunes_stale_above_64(self):
        old_ts = time.monotonic() - (jt._SPOTIFY_PLAY_CACHE_TTL + 5.0)
        for i in range(66):
            jt._SPOTIFY_PLAY_CACHE[f"play old {i}"] = (old_ts, "Spotify", {"name": f"Play Old {i}", "type": "Button", "cx": i, "cy": i})
        jt._store_spotify_button_cache("Spotify", "Play New Track", 200, 200)
        self.assertIn("play new track", jt._SPOTIFY_PLAY_CACHE)
        self.assertLessEqual(len(jt._SPOTIFY_PLAY_CACHE), 5)

    def test_turn_ui_cache_blocks_dup_list_and_reuses_fresh_screen(self):
        cache: dict = {}
        jt.record_turn_ui_cache(
            "list_ui_elements",
            {"scope": "active", "query": "Pay"},
            {"ok": True, "active_window": "Chrome"},
            None,
            cache,
        )
        blk = jt.check_turn_ui_cache("list_ui_elements", {"scope": "active", "query": "Pay"}, cache, "Chrome")
        self.assertIsNotNone(blk)
        self.assertTrue(blk.get("loop_blocked"))

        # Empty active list repeated twice triggers canvas nudge.
        cache.clear()
        for _ in range(2):
            jt.record_turn_ui_cache(
                "list_ui_elements",
                {"scope": "active", "query": ""},
                {"ok": True, "active_window": "BMS"},
                None,
                cache,
            )
        blk2 = jt.check_turn_ui_cache("list_ui_elements", {"scope": "active", "query": ""}, cache, "BMS")
        self.assertIsNotNone(blk2)
        self.assertTrue(blk2.get("loop_blocked"))

        # Action clears list signature and empty count, records seat_nav_ts.
        jt.record_turn_ui_cache(
            "click_ui_element",
            {"name": "Select Seats"},
            {"ok": True, "active_window": "BMS", "seat_map_canvas_ready": True, "tags": [1], "visible_elements": []},
            "img_b64",
            cache,
        )
        self.assertIsNone(jt.check_turn_ui_cache("list_ui_elements", {"scope": "active", "query": ""}, cache, "BMS"))
        self.assertIn("seat_nav_ts", cache)

        # Fresh see_screen (<1.45s) on same window is short-circuited; different window is not.
        reuse = jt.check_turn_ui_cache("see_screen", {}, cache, "BMS")
        self.assertIsNotNone(reuse)
        self.assertTrue(reuse.get("reused_fresh_screen"))
        self.assertIsNone(jt.check_turn_ui_cache("see_screen", {}, cache, "Other Window"))

    def test_dedupe_reply_sentences(self):
        kept, vis = jt.dedupe_reply_sentences("Done opening Chrome. Done opening Chrome.", is_final=True)
        self.assertEqual(kept, "Done opening Chrome.")
        self.assertEqual(vis, "Done opening Chrome.")

        now = time.monotonic()
        recent = [("done opening chrome.", now)]
        kept2, vis2 = jt.dedupe_reply_sentences("Done opening Chrome. Ready now.", recent_replies=recent, now_t=now, is_final=True)
        self.assertEqual(kept2, "Ready now.")
        self.assertEqual(vis2, "Ready now.")

        # Streaming trailing prefix of an already-emitted sentence is hidden from visible_text.
        kept3, vis3 = jt.dedupe_reply_sentences("Opening it now. Opening it", stream_started=True, now_t=now)
        self.assertEqual(vis3, "Opening it now.")
        self.assertEqual(kept3, "Opening it now. Opening it")

    def test_start_apps_disk_cache_and_onedrive_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            cache_file = tmp_path / "start_apps_cache.json"
            fake_stamp = (10, 20, 30, 40, 50, 60)
            cache_file.write_text(
                json.dumps({"ts": time.time(), "stamp": list(fake_stamp), "items": [["Notepad", "notepad.exe"]]}),
                encoding="utf-8",
            )
            fake_dj = types.SimpleNamespace(
                _START_APPS_CACHE=None,
                _START_APPS_LOCK=mock.MagicMock(),
                _START_APPS_FETCH_LOCK=mock.MagicMock(),
                time=time,
                os=os,
                pathlib=pathlib,
                json=json,
                threading=mock.MagicMock(),
                jarvis_config=types.SimpleNamespace(get_user_config_dir=lambda: tmp_path),
            )
            fake_dj._START_APPS_LOCK.__enter__ = lambda s: s
            fake_dj._START_APPS_LOCK.__exit__ = lambda s, *a: False
            with mock.patch.object(jw, "_current_apps_stamp", return_value=fake_stamp):
                res = jw._get_start_apps(fake_dj, force_refresh=False)
            self.assertEqual(res, [("Notepad", "notepad.exe")])
            fake_dj.threading.Thread.assert_not_called()

            # Older than 300s still returns disk cache immediately and spawns async refresh thread.
            cache_file.write_text(
                json.dumps({"ts": time.time() - 400.0, "stamp": list(fake_stamp), "items": [["Calc", "calc.exe"]]}),
                encoding="utf-8",
            )
            fake_dj._START_APPS_CACHE = None
            with mock.patch.object(jw, "_current_apps_stamp", return_value=fake_stamp):
                res2 = jw._get_start_apps(fake_dj, force_refresh=False)
            self.assertEqual(res2, [("Calc", "calc.exe")])
            fake_dj.threading.Thread.assert_called_once()

    def test_start_apps_skips_onedrive_cloud_placeholder_lnk(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            sm_dir = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            sm_dir.mkdir(parents=True)
            cloud_lnk = sm_dir / "CloudApp.lnk"
            local_lnk = sm_dir / "LocalApp.lnk"
            cloud_lnk.write_bytes(b"")
            local_lnk.write_bytes(b"")

            orig_stat = pathlib.Path.stat

            def fake_stat(self_p, *a, **kw):
                st = orig_stat(self_p, *a, **kw)
                if self_p.name == "CloudApp.lnk":
                    return types.SimpleNamespace(st_file_attributes=0x441000, st_mtime_ns=st.st_mtime_ns)
                return types.SimpleNamespace(st_file_attributes=0x20, st_mtime_ns=st.st_mtime_ns)

            fake_dj = types.SimpleNamespace(
                _START_APPS_CACHE=None,
                _START_APPS_LOCK=mock.MagicMock(),
                _START_APPS_FETCH_LOCK=mock.MagicMock(),
                time=time,
                os=types.SimpleNamespace(environ={"APPDATA": str(tmp_path), "ProgramData": "", "USERPROFILE": "", "PUBLIC": ""}),
                pathlib=pathlib,
                json=json,
                threading=mock.MagicMock(),
                jarvis_config=types.SimpleNamespace(get_user_config_dir=lambda: tmp_path / "cfg"),
            )
            fake_dj._START_APPS_LOCK.__enter__ = lambda s: s
            fake_dj._START_APPS_LOCK.__exit__ = lambda s, *a: False
            fake_dj._START_APPS_FETCH_LOCK.__enter__ = lambda s: s
            fake_dj._START_APPS_FETCH_LOCK.__exit__ = lambda s, *a: False

            # Stub Shell.Application so only .lnk scan populates items.
            with mock.patch.object(jw, "_current_apps_stamp", return_value=(1, 2, 3, 4, 5, 6)), \
                 mock.patch.dict("sys.modules", {"comtypes": mock.MagicMock(), "comtypes.client": mock.MagicMock()}), \
                 mock.patch.object(pathlib.Path, "stat", fake_stat):
                res = jw._get_start_apps(fake_dj, force_refresh=True)
            names = [n for n, _p in res]
            self.assertIn("LocalApp", names)
            self.assertNotIn("CloudApp", names)

    def test_deferred_services_idempotent_and_respects_defer_flag(self):
        import desktop_jarvis as dj
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "state.json"
            orig_started = dj._DEFERRED_SERVICES_STARTED
            orig_start_idx = dj._DEFERRED_START_IDX
            orig_boot = dj._DEFERRED_BOOT_ENABLED
            try:
                dj._DEFERRED_SERVICES_STARTED = False
                with mock.patch.object(dj, "_start_index_and_bg_helpers") as m_idx, \
                     mock.patch.object(dj.file_index.INDEX, "enable") as m_en:
                    dj.init_persistent_state(path=p, start_file_index=True, defer_services=True)
                    m_en.assert_not_called()
                    m_idx.assert_not_called()
                    self.assertTrue(dj._DEFERRED_BOOT_ENABLED)
                with mock.patch.object(dj.threading, "Thread") as m_th:
                    self.assertTrue(dj._start_deferred_services_once(delay_s=0.0))
                    self.assertFalse(dj._start_deferred_services_once(delay_s=0.0))
                    m_th.assert_called_once()
            finally:
                dj._DEFERRED_SERVICES_STARTED = orig_started
                dj._DEFERRED_START_IDX = orig_start_idx
                dj._DEFERRED_BOOT_ENABLED = orig_boot

    def test_connection_state_helpers_and_overlay_render(self):
        import desktop_jarvis as dj
        import jarvis_menu as jm
        import overlay as ov

        orig_conn, orig_off = dj._LIVE_CONNECTED, dj._LIVE_OFFLINE
        try:
            dj._LIVE_CONNECTED, dj._LIVE_OFFLINE = False, False
            self.assertEqual(dj.get_connection_state(), "Connecting")
            self.assertFalse(dj.is_live_connected())
            dj._LIVE_CONNECTED = True
            self.assertEqual(dj.get_connection_state(), "Connected")
            self.assertTrue(dj.is_live_connected())
            dj._LIVE_CONNECTED, dj._LIVE_OFFLINE = False, True
            self.assertEqual(dj.get_connection_state(), "Offline")
            self.assertIn("Connecting", jm._STATE_COLORS)
            self.assertIn("Offline", jm._STATE_COLORS)
            self.assertIn("Connected", jm._STATE_COLORS)
            self.assertEqual(ov.Session().state, "Connecting")

            f_conn = ov.render_frame(ov.EXPANDED_WIDTH, "Listening", True, progress=1, conn_state="Connected")
            f_ing = ov.render_frame(ov.EXPANDED_WIDTH, "Connecting", True, progress=1, conn_state="Connecting")
            f_off = ov.render_frame(ov.EXPANDED_WIDTH, "Offline", True, progress=1, conn_state="Offline")
            self.assertNotEqual(f_conn.tobytes(), f_ing.tobytes())
            self.assertNotEqual(f_ing.tobytes(), f_off.tobytes())
        finally:
            dj._LIVE_CONNECTED, dj._LIVE_OFFLINE = orig_conn, orig_off

    def test_double_esc_stays_muted_past_turn_complete_and_unmutes_on_new_input(self):
        import asyncio
        import contextlib
        import io
        import desktop_jarvis as dj

        events = []
        sent_payloads = []
        called_tools = []
        finish_ws = asyncio.Event()

        class _FakeWS:
            def __init__(self):
                self._step = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def recv(self):
                return '{"setupComplete":{}}'

            async def send(self, raw):
                sent_payloads.append(json.loads(raw))

            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                # Trigger double-Esc cancel hook while model finishes its killed turn.
                dj.emergency_stop("Double-tap Esc")
                await asyncio.sleep(0.05)
                # Old turn finishes with turnComplete — must NOT unmute kill_mute_turn!
                yield json.dumps({"serverContent": {"turnComplete": True}})
                await asyncio.sleep(0.02)
                # Follow-up ghost continuation after turnComplete — MUST be muted & suppressed!
                yield json.dumps({"serverContent": {"outputTranscription": {"text": "Continuing old Groww task."}}})
                yield json.dumps({"toolCall": {"functionCalls": [{"id": "ghost1", "name": "open_app", "args": {"name": "chrome"}}]}})
                await asyncio.sleep(0.05)
                # Brand-new user message after 0.45s grace — MUST unmute!
                await asyncio.sleep(0.45)
                yield json.dumps({"serverContent": {"inputTranscription": {"text": "Hello Jarvis"}}})
                yield json.dumps({"serverContent": {"outputTranscription": {"text": "Fresh reply."}}})
                yield json.dumps({"serverContent": {"turnComplete": True}})
                await finish_ws.wait()

        ws = _FakeWS()
        orig_exit = dj.APP_EXIT.is_set
        try:
            dj.APP_EXIT.clear()
            with contextlib.redirect_stdout(io.StringIO()), \
                 mock.patch.multiple(
                     dj,
                     _get_start_apps=mock.Mock(),
                     load_gemini_keys=lambda: ["test"],
                     AudioPlayer=mock.Mock(),
                     _OCR_READY=True,
                     _stop_ocr_worker=mock.Mock(),
                     run_tool=lambda n, a: (called_tools.append((n, a)) or {"ok": True}, None),
                     capture_screen_jpeg_b64=mock.Mock(return_value=""),
                 ), \
                 mock.patch.object(dj.sd, "RawInputStream"), \
                 mock.patch.object(dj.websockets, "connect", return_value=ws), \
                 mock.patch.object(dj.asyncio, "open_connection", side_effect=OSError()):
                async def _run():
                    t = asyncio.create_task(
                        dj.main(
                            live_screen=False,
                            on_reply=lambda txt, done: events.append((txt, done)),
                        )
                    )
                    dl = time.monotonic() + 3.0
                    while ("Fresh reply.", True) not in events and time.monotonic() < dl:
                        await asyncio.sleep(0.02)
                    dj.APP_EXIT.set()
                    finish_ws.set()
                    await asyncio.wait_for(t, timeout=2.0)

                asyncio.run(_run())
        finally:
            dj.APP_EXIT.clear()

        spoken = [txt for txt, _d in events if txt]
        self.assertNotIn("Continuing old Groww task.", spoken)
        self.assertIn("Fresh reply.", spoken)
        self.assertEqual(called_tools, [])

    def test_double_esc_unmutes_on_typed_user_text(self):
        import asyncio
        import contextlib
        import io
        import desktop_jarvis as dj

        events = []
        called_tools = []
        finish_ws = asyncio.Event()

        class _FakeWS:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def recv(self):
                return '{"setupComplete":{}}'

            async def send(self, raw):
                pass

            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                dj.emergency_stop("Double-tap Esc")
                await asyncio.sleep(0.05)
                # Simulate user typing a brand-new command after Esc×2 (must unmute nonlocal kill_mute_turn!).
                dj.submit_user_text("hello again")
                await asyncio.sleep(0.15)
                yield json.dumps({"toolCall": {"functionCalls": [{"id": "t1", "name": "list_open_windows", "args": {}}]}})
                yield json.dumps({"serverContent": {"outputTranscription": {"text": "Typed reply ok."}}})
                yield json.dumps({"serverContent": {"turnComplete": True}})
                await finish_ws.wait()

        dj.clear_pending_user_text()
        orig_act = dj._LAST_ACTIVITY_TS
        try:
            dj.APP_EXIT.clear()
            with contextlib.redirect_stdout(io.StringIO()), \
                 mock.patch.multiple(
                     dj,
                     _get_start_apps=mock.Mock(),
                     load_gemini_keys=lambda: ["test"],
                     AudioPlayer=mock.Mock(),
                     _OCR_READY=True,
                     _stop_ocr_worker=mock.Mock(),
                     run_tool=lambda n, a: (called_tools.append(n) or {"ok": True, "windows": []}, None),
                     capture_screen_jpeg_b64=mock.Mock(return_value=""),
                 ), \
                 mock.patch.object(dj.sd, "RawInputStream"), \
                 mock.patch.object(dj.websockets, "connect", return_value=_FakeWS()), \
                 mock.patch.object(dj.asyncio, "open_connection", side_effect=OSError()):
                async def _run():
                    t = asyncio.create_task(
                        dj.main(live_screen=False, on_reply=lambda txt, done: events.append((txt, done)))
                    )
                    dl = time.monotonic() + 3.0
                    while ("Typed reply ok.", True) not in events and time.monotonic() < dl:
                        await asyncio.sleep(0.02)
                    dj.APP_EXIT.set()
                    finish_ws.set()
                    await asyncio.wait_for(t, timeout=2.0)

                asyncio.run(_run())
        finally:
            dj.APP_EXIT.clear()
            dj.clear_pending_user_text()
            dj._LAST_ACTIVITY_TS = orig_act

        self.assertIn("list_open_windows", called_tools)
        self.assertIn("Typed reply ok.", [t for t, _d in events if t])


if __name__ == "__main__":
    unittest.main()
