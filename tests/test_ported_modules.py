"""Focused tests for the 5 modules ported from Downloads/Jarvis."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import audio_mixer
import desktop_jarvis as dj
import jarvis_config
import jarvis_tools as jt
import llm_router
import memory_graph
import offline_commands
import smart_snip
import smart_writer


class PortedModulesTests(unittest.TestCase):
    def test_tools_registered_and_config_adapters_present(self):
        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        for tool_name in ("app_audio", "smart_snip", "smart_write", "memory_vault"):
            self.assertIn(tool_name, names)
        self.assertTrue(callable(jarvis_config.get_env_setting))
        self.assertTrue(callable(jarvis_config.load_groq_keys))
        self.assertTrue(callable(llm_router.route_config))

    def test_memory_vault_save_recall_update_forget_and_secret_block(self):
        with tempfile.TemporaryDirectory() as td:
            mpath = pathlib.Path(td) / "memory.json"
            with patch.object(memory_graph, "get_memory_path", return_value=mpath), \
                 patch.object(memory_graph, "_embed_texts", return_value=[]), \
                 patch.object(llm_router, "route_config", return_value=("gemini", [])):
                blocked = memory_graph.run_memory_vault({"action": "save", "text": "my OTP is 123456"})
                self.assertFalse(blocked["ok"])

                saved = memory_graph.run_memory_vault({"action": "save", "text": "Rohit owes me 1200"})
                self.assertTrue(saved["ok"])

                recalled = memory_graph.run_memory_vault({"action": "recall", "query": "who owes me money"})
                self.assertTrue(recalled["ok"])
                self.assertTrue(any("rohit" in str(it).lower() for it in recalled.get("matches") or []))

                upd = memory_graph.run_memory_vault({"action": "update", "query": "Rohit", "status": "settled"})
                self.assertTrue(upd["ok"])

                fg = memory_graph.run_memory_vault({"action": "forget", "query": "Rohit"})
                self.assertTrue(fg["ok"])

    def test_app_audio_dispatch(self):
        with patch.object(audio_mixer, "run_app_audio", return_value={"ok": True, "apps": []}) as mock_aa:
            res, img = jt._dispatch_tool(dj, "app_audio", {"action": "list"})
        self.assertTrue(res["ok"])
        self.assertIsNone(img)
        mock_aa.assert_called_once_with({"action": "list"})

    def test_smart_snip_inference_and_dispatch(self):
        mode, tgt = jt._infer_snip_params_from_utterance("auto", "", "crop the Spirit thumbnail")
        self.assertEqual(mode, "thumbnail")
        self.assertEqual(tgt, "spirit")
        with patch.object(smart_snip, "snip_region", return_value=({"ok": True, "path": "C:/tmp/s.png"}, "B64")) as mock_sn:
            res, img = jt._dispatch_tool(dj, "smart_snip", {"mode": "qr", "copy_clipboard": True})
        self.assertTrue(res["ok"])
        self.assertEqual(img, "B64")
        mock_sn.assert_called_once()

    def test_smart_write_dispatch(self):
        with patch.object(smart_writer, "smart_write", return_value={"ok": True, "text": "Hi team,"}) as mock_sw:
            res, img = jt._dispatch_tool(dj, "smart_write", {"instruction": "make polite", "text": "send asap", "destination": "clipboard"})
        self.assertTrue(res["ok"])
        self.assertIsNone(img)
        mock_sw.assert_called_once()

    def test_offline_commands_parse_and_adapter_mapping(self):
        parsed_mem = offline_commands.parse_offline_command("remember Rohit owes me 500")
        self.assertIsNotNone(parsed_mem)
        self.assertEqual(parsed_mem[0], "memory_vault")

        parsed_audio = offline_commands.parse_offline_command("mute spotify")
        self.assertIsNotNone(parsed_audio)
        self.assertEqual(parsed_audio[0], "app_audio")

        parsed_file = offline_commands.parse_offline_command("find resume")
        self.assertIsNotNone(parsed_file)
        self.assertEqual(parsed_file[0], "find_disk_files")

        calls = []
        def _fake_run_tool(name, args):
            calls.append((name, args))
            if name == "find_file":
                return {"ok": True, "matches": [{"path": "C:/docs/resume.pdf"}]}, None
            return {"ok": True}, None

        with patch.object(dj, "run_tool", side_effect=_fake_run_tool):
            r, _ = dj._offline_run_tool_adapter("find_disk_files", {"query": "resume", "open_first": True})
        self.assertTrue(r["ok"])
        self.assertEqual(calls[0][0], "find_file")
        self.assertEqual(calls[1], ("open_file", {"path": "C:/docs/resume.pdf"}))

    def test_offline_session_handles_typed_cmd_and_exits_when_online(self):
        import asyncio

        self.assertTrue(dj._is_network_down_err("[errno 11001] getaddrinfo failed"))
        self.assertFalse(dj._is_network_down_err("http 401 unauthorized"))
        handled = []
        net_calls = [0]

        def _fake_net(timeout=0.8):
            net_calls[0] += 1
            return net_calls[0] >= 1

        async def _run():
            q = asyncio.Queue()
            with patch.object(dj, "_offline_net_reachable", side_effect=_fake_net), \
                 patch.object(offline_commands, "OfflineVoiceBridge") as mock_ovb, \
                 patch.object(dj, "_drain_user_text", side_effect=[["mute spotify"], []]), \
                 patch.object(offline_commands, "handle_offline_command", side_effect=lambda txt, **kw: handled.append(txt)):
                out = await dj._run_offline_session_async(q)
                mock_ovb.assert_not_called()
                return out

        res = asyncio.run(_run())
        self.assertTrue(res)
        self.assertEqual(handled, ["mute spotify"])

    def test_vosk_removed_from_jarvis_speech(self):
        import jarvis_speech as js

        self.assertFalse(hasattr(js, "OfflineVoskBridge"))
        self.assertFalse(hasattr(js, "OfflineVoskRecognizer"))
        self.assertFalse(hasattr(js, "MODEL_IN"))
        self.assertRaises(RuntimeError, js.Recognizer)

    def test_items_1_to_5_registered_and_dispatched(self):
        import disk_assistant
        import file_transform
        import folder_qa
        import screen_recall
        import screen_xray

        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        for tn in ("recall_screen_history", "xray_screen", "transform_and_send_file", "compare_disk_files", "list_installed_apps"):
            self.assertIn(tn, names)

        with patch.object(screen_recall, "recall_screen_history", return_value=({"ok": True, "summary": "repo"}, None)) as m_rec:
            r, _ = jt._dispatch_tool(dj, "recall_screen_history", {"query": "github repo"})
        self.assertTrue(r["ok"])
        m_rec.assert_called_once()

        with patch.object(screen_xray, "xray_screen", return_value={"ok": True, "summary": "good deal"}) as m_xr:
            r, _ = jt._dispatch_tool(dj, "xray_screen", {"query": "price check"})
        self.assertTrue(r["ok"])
        m_xr.assert_called_once()

        with tempfile.TemporaryDirectory() as td:
            f_src = pathlib.Path(td) / "sample.png"
            from PIL import Image
            Image.new("RGB", (64, 64), (30, 120, 200)).save(f_src)
            r_ft, _ = jt._dispatch_tool(dj, "transform_and_send_file", {"path": str(f_src), "target_format": "jpg", "max_kb": 50})
            self.assertTrue(r_ft["ok"])
            self.assertTrue(pathlib.Path(r_ft["output_path"]).is_file())
            self.assertLessEqual(r_ft["after_kb"], 50)
            # Refuses sensitive files
            f_env = pathlib.Path(td) / ".env"
            f_env.write_text("DUMMY=1", encoding="utf-8")
            r_block, _ = jt._dispatch_tool(dj, "transform_and_send_file", {"path": str(f_env), "target_format": "jpg"})
            self.assertFalse(r_block["ok"])

        with patch.object(folder_qa, "answer_multi_doc", return_value={"ok": True, "answer": "diff"}) as m_qa:
            r_qa, _ = jt._dispatch_tool(dj, "compare_disk_files", {"question": "what changed", "files": ["a.pdf", "b.pdf"]})
        self.assertTrue(r_qa["ok"])
        m_qa.assert_called_once()

        with patch.object(dj, "_get_start_apps", return_value=[("Spotify", "Spotify.exe"), ("Chrome Web", "chrome._crx_abc")]):
            r_la, _ = jt._dispatch_tool(dj, "list_installed_apps", {"query": ""})
        self.assertTrue(r_la["ok"])
        self.assertEqual([a["name"] for a in r_la["native_apps"]], ["Spotify"])
        self.assertEqual([a["name"] for a in r_la["browser_pwa_apps"]], ["Chrome Web"])

        # Offline adapter now forwards system_control cleanly instead of returning "not bundled".
        with patch.object(dj, "run_tool", return_value=({"ok": True}, None)) as m_rt:
            r_sc, _ = dj._offline_run_tool_adapter("system_control", {"action": "battery"})
        self.assertTrue(r_sc["ok"])
        m_rt.assert_called_once_with("system_control", {"action": "battery"})

        # disk_assistant shim reads files cleanly via file_index
        self.assertTrue(callable(disk_assistant.read_file_content))

    def test_doc_maker_reminders_and_hologram(self):
        import doc_maker
        import hologram_host
        import reminders

        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        for tn in ("create_document", "reminder", "hologram_files"):
            self.assertIn(tn, names)

        # create_document dispatch
        with patch.object(doc_maker, "create_document", return_value={"ok": True, "path": "C:/tmp/deck.pptx"}) as m_dm:
            r_dm, _ = jt._dispatch_tool(dj, "create_document", {"instruction": "3-slide pitch deck", "format_type": "pptx", "open_file": False})
        self.assertTrue(r_dm["ok"])
        m_dm.assert_called_once()

        # reminder real persistence roundtrip (set -> list -> snooze -> cancel)
        with tempfile.TemporaryDirectory() as td:
            rpath = pathlib.Path(td) / "reminders.json"
            with patch.object(reminders, "get_reminders_path", return_value=rpath):
                r_set, _ = jt._dispatch_tool(dj, "reminder", {"action": "set", "task": "Submit report", "when": "in 10 minutes"})
                self.assertTrue(r_set["ok"])
                r_list, _ = jt._dispatch_tool(dj, "reminder", {"action": "list"})
                self.assertTrue(r_list["ok"])
                self.assertEqual(len(r_list.get("reminders") or []), 1)
                rid = r_list["reminders"][0]["id"]
                r_snz, _ = jt._dispatch_tool(dj, "reminder", {"action": "snooze", "id": rid, "seconds": 300})
                self.assertTrue(r_snz["ok"])
                r_can, _ = jt._dispatch_tool(dj, "reminder", {"action": "cancel", "id": rid})
                self.assertTrue(r_can["ok"])

        # hologram_files dispatch (show / next / prev / focus / close)
        fake_hits = [{"name": "resume.pdf", "path": "C:/docs/resume.pdf", "ext": ".pdf"}]
        with patch("disk_assistant.search_files", return_value=fake_hits), \
             patch.object(hologram_host, "show_hologram", return_value=True) as m_sh, \
             patch.object(hologram_host, "step_hologram", return_value=True) as m_st, \
             patch.object(hologram_host, "focus_hologram", return_value=True) as m_fo, \
             patch.object(hologram_host, "close_hologram", return_value=True) as m_cl:
            r_h, _ = jt._dispatch_tool(dj, "hologram_files", {"action": "show", "file_type": "pdf"})
            self.assertTrue(r_h["ok"])
            self.assertEqual(r_h["count"], 1)
            m_sh.assert_called_once()
            self.assertTrue(jt._dispatch_tool(dj, "hologram_files", {"action": "next"})[0]["ok"])
            self.assertTrue(jt._dispatch_tool(dj, "hologram_files", {"action": "prev"})[0]["ok"])
            m_st.assert_any_call(1)
            m_st.assert_any_call(-1)
            self.assertTrue(jt._dispatch_tool(dj, "hologram_files", {"action": "focus", "index": 2})[0]["ok"])
            m_fo.assert_called_once_with(2)
            self.assertTrue(jt._dispatch_tool(dj, "hologram_files", {"action": "close"})[0]["ok"])
            m_cl.assert_called_once()

    def test_disk_assistant_search_uses_limit_and_lists_recents(self):
        import sqlite3
        import time as _t
        import disk_assistant
        import jarvis_file_index

        with patch.object(jarvis_file_index.INDEX, "search", return_value={"ok": True, "matches": []}) as m_srch:
            disk_assistant.search_files(query="resume", file_type="pdf", folder="Documents", time_filter="recent", limit=5)
        m_srch.assert_called_once_with(query="resume", file_types="pdf", folder="Documents", time_filter="", limit=5)

        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            f_old = td_p / "old.pdf"
            f_new = td_p / "new.pdf"
            f_txt = td_p / "note.txt"
            f_old.write_bytes(b"%PDF-1.4")
            f_new.write_bytes(b"%PDF-1.4")
            f_txt.write_text("hi", encoding="utf-8")
            db_p = td_p / "idx.db"
            conn = sqlite3.connect(str(db_p))
            conn.execute(
                "CREATE TABLE files (path TEXT PRIMARY KEY, name TEXT, stem TEXT, ext TEXT, folder TEXT, size INTEGER, mtime REAL, name_norm TEXT, indexed_at REAL)"
            )
            now = _t.time()
            conn.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (str(f_old), "old.pdf", "old", ".pdf", str(td_p), 8, now - 100, "old", now),
                    (str(f_new), "new.pdf", "new", ".pdf", str(td_p), 8, now - 10, "new", now),
                    (str(f_txt), "note.txt", "note", ".txt", str(td_p), 2, now, "note", now),
                ],
            )
            conn.commit()
            conn.close()
            with patch.object(jarvis_file_index.INDEX, "_db_path", db_p):
                rec = disk_assistant.search_files(query="", file_type="pdf", time_filter="recent", limit=8)
        self.assertEqual([r["name"] for r in rec], ["new.pdf", "old.pdf"])

    def test_docx_to_pdf_conversion_via_reportlab_and_word_path(self):
        import docx
        import pypdf
        import file_transform

        with tempfile.TemporaryDirectory() as td:
            src_docx = pathlib.Path(td) / "sample.docx"
            d = docx.Document()
            d.add_heading("Project Report", level=1)
            d.add_paragraph("Hello world from Jarvis DOCX to PDF.")
            t = d.add_table(rows=2, cols=2)
            t.cell(0, 0).text = "Key"
            t.cell(0, 1).text = "Value"
            t.cell(1, 0).text = "Status"
            t.cell(1, 1).text = "OK"
            d.save(str(src_docx))

            # Force reportlab fallback path to verify fast headless vector PDF conversion works reliably.
            with patch.object(file_transform, "_convert_word_to_pdf_com", return_value=False):
                res, _ = jt._dispatch_tool(dj, "transform_and_send_file", {"path": str(src_docx), "target_format": "pdf"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["format"], "pdf")
            self.assertEqual(res["via"], "docx_reportlab")
            out_p = pathlib.Path(res["output_path"])
            self.assertTrue(out_p.is_file())
            self.assertTrue(out_p.read_bytes().startswith(b"%PDF-"))
            txt = pypdf.PdfReader(str(out_p)).pages[0].extract_text()
            self.assertIn("Project Report", txt)


if __name__ == "__main__":
    unittest.main()
