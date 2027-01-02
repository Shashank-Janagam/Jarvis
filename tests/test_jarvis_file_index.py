"""Offline unit tests for jarvis_file_index, state persistence, Settings UI, and Jarvis tools.

Uses isolated temp folders only — never touches real personal folders or %APPDATA%.
"""
import os
import pathlib
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_file_index as fi
import jarvis_settings_ui as ui
import jarvis_state as st


def _make_pdf(path: pathlib.Path, text: str) -> None:
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


def _make_docx(path: pathlib.Path, paragraph: str, table_cell: str = "") -> None:
    import docx
    d = docx.Document()
    d.add_paragraph(paragraph)
    if table_cell:
        t = d.add_table(rows=1, cols=1)
        t.cell(0, 0).text = table_cell
    d.save(str(path))


def _make_pptx(path: pathlib.Path, slide_text: str) -> None:
    from pptx import Presentation
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Review Deck"
    slide.placeholders[1].text = slide_text
    prs.save(str(path))


def _make_xlsx(path: pathlib.Path, sheet_name: str, rows: list[list[str]]) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for r in rows:
        ws.append(r)
    wb.save(str(path))
    wb.close()


class FileIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.allowed = self.root / "allowed"
        self.outside = self.root / "outside"
        self.allowed.mkdir()
        self.outside.mkdir()
        self.db_path = self.root / "file_index.db"
        self.idx = fi.FileIndex()
        self.idx.enable(db_path=self.db_path, allowed_folders=[str(self.allowed)])

    def test_indexes_and_searches_pdf_docx_pptx_xlsx_and_code(self):
        _make_pdf(self.allowed / "research_paper.pdf", "Neural network pruning cuts latency on edge devices.")
        _make_docx(self.allowed / "architecture.docx", "Project Apollo uses federated aggregation.", table_cell="Quarterly budget 42000")
        _make_pptx(self.allowed / "Paperbull_Review_1.pptx", "Transformer quantization benchmarks for sprint one.")
        _make_xlsx(self.allowed / "expenses.xlsx", "Q4", [["Vendor", "Amount"], ["Acme Cloud", "18500"]])
        code_dir = self.allowed / "repo"
        code_dir.mkdir()
        (code_dir / "auth_service.py").write_text(
            "def verify_jwt_token(raw):\n    # check issuer claim\n    return bool(raw)\n",
            encoding="utf-8",
        )
        # Ignored directory and sensitive files must NEVER be indexed.
        nm = self.allowed / "node_modules"
        nm.mkdir()
        (nm / "ignored.js").write_text("neural network pruning decoy", encoding="utf-8")
        (self.allowed / ".env").write_text("GEMINI_API_KEY=AIzaSyDummyKey12345678901234567890", encoding="utf-8")
        (self.allowed / "credentials.json").write_text('{"secret":"topsecretvalue"}', encoding="utf-8")

        scan = self.idx.scan()
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["indexed"], 4)

        r_pdf = self.idx.search("neural network pruning", file_types="pdf")
        self.assertEqual(r_pdf["matches"][0]["name"], "research_paper.pdf")
        self.assertIn("content", r_pdf["matches"][0]["matched_in"])
        self.assertIn("pruning", r_pdf["matches"][0]["snippet"].lower())

        r_docx = self.idx.search("quarterly budget 42000", file_types="word")
        self.assertEqual(r_docx["matches"][0]["name"], "architecture.docx")

        r_pptx = self.idx.search("paper bull review one", file_types="ppt")
        self.assertEqual(r_pptx["matches"][0]["name"], "Paperbull_Review_1.pptx")

        r_xlsx = self.idx.search("acme cloud", file_types="excel")
        self.assertEqual(r_xlsx["matches"][0]["name"], "expenses.xlsx")

        # Coding/config files (.py, .json, .js) must NOT be indexed or vectorized.
        self.assertEqual(self.idx.search("verify_jwt_token", file_types="py")["matches"], [])
        self.assertEqual(self.idx.search("auth_service")["matches"], [])

        # Sensitive & ignored files absent.
        self.assertEqual(self.idx.search("topsecretvalue")["matches"], [])
        self.assertEqual(self.idx.search("AIzaSyDummyKey")["matches"], [])

    def test_incremental_update_and_delete(self):
        note = self.allowed / "notes.txt"
        note.write_text("alpha topic initial", encoding="utf-8")
        self.idx.scan()
        self.assertEqual(len(self.idx.search("alpha topic")["matches"]), 1)

        # Ensure mtime advances reliably.
        note.write_text("omega topic updated", encoding="utf-8")
        os.utime(note, (time.time() + 2, time.time() + 2))
        s2 = self.idx.scan()
        self.assertEqual(s2["indexed"], 1)
        self.assertEqual(self.idx.search("alpha topic")["matches"], [])
        self.assertEqual(self.idx.search("omega topic")["matches"][0]["name"], "notes.txt")

        note.unlink()
        s3 = self.idx.scan()
        self.assertEqual(s3["removed"], 1)
        self.assertEqual(self.idx.search("omega topic")["matches"], [])

    def test_security_allowlist_secret_masking_and_open_blocking(self):
        secret_note = self.allowed / "config_notes.txt"
        secret_note.write_text(
            "api_key = supersecret12345\npassword: mypass9999\ntoken=AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz12345\n",
            encoding="utf-8",
        )
        outside_doc = self.outside / "private.txt"
        outside_doc.write_text("outside allowed folder", encoding="utf-8")
        env_file = self.allowed / ".env"
        env_file.write_text("SECRET=abc", encoding="utf-8")
        exe_file = self.allowed / "installer.exe"
        exe_file.write_bytes(b"MZ")
        pdf_file = self.allowed / "guide.pdf"
        _make_pdf(pdf_file, "Sample handbook guide.")
        self.idx.scan()

        snip = self.idx.read_snippet(str(secret_note))
        self.assertTrue(snip["ok"])
        self.assertNotIn("supersecret12345", snip["snippet"])
        self.assertNotIn("mypass9999", snip["snippet"])
        self.assertNotIn("AIzaSyAbCdEf", snip["snippet"])
        self.assertIn("[REDACTED]", snip["snippet"])

        self.assertFalse(self.idx.read_snippet(str(outside_doc))["ok"])
        self.assertFalse(self.idx.read_snippet(str(env_file))["ok"])
        self.assertFalse(self.idx.open_file(str(outside_doc))["ok"])
        self.assertFalse(self.idx.open_file(str(env_file))["ok"])

        bad_open = self.idx.open_file(str(exe_file))
        self.assertFalse(bad_open["ok"])
        self.assertTrue(bad_open.get("blocked_executable"))

        with patch("jarvis_file_index.os.startfile", create=True) as mock_start:
            ok_open = self.idx.open_file(str(pdf_file))
            self.assertTrue(ok_open["ok"])
            mock_start.assert_called_once_with(str(pdf_file.resolve()))

        # Refuses drive root additions.
        drive_root = pathlib.Path(self.allowed.anchor)
        self.assertFalse(self.idx.add_folder(str(drive_root))["ok"])

    def test_ambiguous_flag_on_close_matches(self):
        (self.allowed / "report_draft_v1.txt").write_text("quarterly sales summary report", encoding="utf-8")
        (self.allowed / "report_draft_v2.txt").write_text("quarterly sales summary report", encoding="utf-8")
        self.idx.scan()
        res = self.idx.search("quarterly sales summary")
        self.assertTrue(res["ambiguous"])
        self.assertEqual(len(res["matches"]), 2)

    def test_live_filename_fallback_while_scanning_and_doc_tiebreaker(self):
        pdf_path = self.allowed / "Infosys resume.pdf"
        _make_pdf(pdf_path, "Infosys candidate resume")
        # Simulate startup right before background scan has committed any rows.
        self.idx._scanning = True
        try:
            res = self.idx.search("Infosys resume", folder="allowed")
        finally:
            self.idx._scanning = False
        self.assertTrue(res["ok"])
        self.assertTrue(res["scanning"])
        self.assertEqual(res["matches"][0]["name"], "Infosys resume.pdf")
        self.assertIn("live", res["matches"][0]["matched_in"])

        # After scan, exact doc stem 'resume.pdf' ranks #1 ahead of both partial PDF and TXT; .json is ignored.
        (self.allowed / "resume_001.txt").write_text("resume draft", encoding="utf-8")
        (self.allowed / "resume_001.json").write_text('{"status":"resume"}', encoding="utf-8")
        _make_pdf(self.allowed / "resume.pdf", "Resume content")
        self.idx.scan()
        res2 = self.idx.search("resume")
        names = [m["name"] for m in res2["matches"]]
        self.assertEqual(names[0], "resume.pdf")
        self.assertLess(names.index("Infosys resume.pdf"), names.index("resume_001.txt"))
        self.assertNotIn("resume_001.json", names)

    def test_roman_academic_query_and_duplicate_copy_dedup(self):
        dl = self.allowed / "Downloads"
        docs = self.allowed / "Documents"
        dl.mkdir()
        docs.mkdir()
        _make_pdf(dl / "B.Tech IV I course file.pdf", "Course outcomes")
        _make_pdf(docs / "B.Tech IV I course file.pdf", "Course outcomes")
        # Force identical size & content so duplicate collapse kicks in.
        (docs / "B.Tech IV I course file.pdf").write_bytes((dl / "B.Tech IV I course file.pdf").read_bytes())
        self.idx.scan()
        res = self.idx.search("BTech fourth year course file")
        self.assertEqual(res["matches"][0]["name"], "B.Tech IV I course file.pdf")
        self.assertFalse(res["ambiguous"])
        self.assertEqual(len(res["matches"]), 1)
        self.assertEqual(len(res["matches"][0].get("duplicate_folders") or []), 1)

    def test_one_letter_typo_beats_partial_token_match(self):
        _make_pdf(self.allowed / "SRE-Intern-JD.pdf", "Site reliability engineering intern role")
        _make_pdf(self.allowed / "Campus JD-SDE_SDET merged.pdf", "Campus SDE SDET intern JD")
        self.idx.scan()
        res = self.idx.search("SDE-Intern-Jd")
        self.assertEqual(res["matches"][0]["name"], "SRE-Intern-JD.pdf")
        self.assertFalse(res["ambiguous"])

    def test_indexes_opens_and_shares_images_and_videos(self):
        img_p = self.allowed / "birthday_banner.png"
        vid_p = self.allowed / "college_trip.mp4"
        img_p.write_bytes(b"\x89PNG\r\n\x1a\nfakeimg")
        vid_p.write_bytes(b"\x00\x00\x00\x18ftypmp42fakevid")

        scan = self.idx.scan()
        self.assertEqual(scan["indexed"], 2)

        r_img = self.idx.search("birthday banner", file_types="image")
        self.assertEqual(r_img["matches"][0]["name"], "birthday_banner.png")
        r_vid = self.idx.search("college trip", file_types="video")
        self.assertEqual(r_vid["matches"][0]["name"], "college_trip.mp4")

        snip = self.idx.read_snippet(str(img_p))
        self.assertFalse(snip["ok"])
        self.assertTrue(snip.get("is_media"))

        with patch("jarvis_file_index.os.startfile", create=True) as mock_start:
            self.assertTrue(self.idx.open_file(str(vid_p))["ok"])
            mock_start.assert_called_once_with(str(vid_p.resolve()))

        with patch.object(dj, "file_index") as mod_fi, \
             patch.object(dj, "_send_chat_message_fast", return_value=({"ok": True, "app": "WhatsApp"}, None)), \
             patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Saiteja")), \
             patch.object(dj, "_screen_thumb", side_effect=[1, 2, 2, 2, 3]), \
             patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
             patch.object(dj, "_find_wa_green_send_button", return_value=None), \
             patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
             patch.object(dj.file_dlg, "run_clipboard_action", autospec=True, return_value={"ok": True}) as mock_paste, \
             patch.object(dj.pyautogui, "press") as mock_press, \
             patch.object(dj, "_verify_after_action", side_effect=lambda p, **kw: (p, None)):
            mod_fi.INDEX = self.idx
            mod_fi.VIDEO_EXTS = fi.VIDEO_EXTS
            res_ok, _ = dj._share_file_verified(str(vid_p), "Saiteja")
            self.assertTrue(res_ok["ok"])
            self.assertTrue(res_ok["shared"])
            mock_paste.assert_called_once_with(action="paste", file_query=str(vid_p.resolve()))
            mock_press.assert_called_once_with("enter")

    def test_state_persistence_tools_share_guard_and_settings_tab(self):
        state_file = self.root / "state.json"
        store = st.JarvisStateStore()
        store.enable(state_file)
        store.set_allowed_folders([str(self.allowed)])
        store2 = st.JarvisStateStore()
        store2.enable(state_file)
        self.assertEqual(store2.get_allowed_folders(), [str(self.allowed)])

        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        for tool in ("find_file", "read_file_snippet", "open_file", "share_file"):
            self.assertIn(tool, names)

        # share_file refuses files outside allowed folders or sensitive files before touching WhatsApp.
        with patch.object(dj, "file_index") as mod_fi, \
             patch.object(dj, "_send_chat_message_fast") as mock_chat:
            mod_fi.INDEX = self.idx
            outside_f = self.outside / "nope.pdf"
            _make_pdf(outside_f, "nope")
            res, _ = dj._share_file_verified(str(outside_f), "Saiteja")
            self.assertFalse(res["ok"])
            mock_chat.assert_not_called()

            # Valid allowed file verifies header -> pastes via CF_HDROP -> sends after preview change.
            good_f = self.allowed / "sendme.pdf"
            _make_pdf(good_f, "Ready to share.")
            mock_chat.return_value = ({"ok": True, "app": "WhatsApp", "header_verified": "Saiteja"}, None)
            with patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Saiteja")), \
                 patch.object(dj, "_screen_thumb", side_effect=[1, 2, 2, 2, 3]), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj, "_find_wa_green_send_button", return_value=None), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
                 patch.object(dj.file_dlg, "run_clipboard_action", autospec=True, return_value={"ok": True}) as mock_paste, \
                 patch.object(dj.pyautogui, "press") as mock_press, \
                 patch.object(dj, "_verify_after_action", side_effect=lambda p, **kw: (p, None)):
                res_ok, _ = dj._share_file_verified(str(good_f), "Saiteja")
                self.assertTrue(res_ok["ok"])
                self.assertTrue(res_ok["shared"])
                mock_paste.assert_called_once_with(action="paste", file_query=str(good_f.resolve()))
                mock_press.assert_called_once_with("enter")

        # Settings UI Files and folders tab builds and loads cleanly.
        root_tk = tk.Tk()
        root_tk.withdraw()
        try:
            with patch.object(st, "STATE", store2):
                win = ui.JarvisSettingsWindow(parent=root_tk)
                self.assertIn("files", win._pages)
                win._select_tab("files")
                win.win.destroy()
        finally:
            root_tk.destroy()


class FileIndexOcrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.allowed = self.root / "allowed"
        self.allowed.mkdir()
        self.db_path = self.root / "file_index.db"
        self.idx = fi.FileIndex()
        self.idx.enable(db_path=self.db_path, allowed_folders=[str(self.allowed)])

    @staticmethod
    def _make_png(path: pathlib.Path, size: tuple[int, int] = (320, 180)) -> None:
        from PIL import Image
        Image.new("RGB", size, (255, 255, 255)).save(str(path), format="PNG")

    @staticmethod
    def _make_scanned_pdf(path: pathlib.Path, pages: int = 7) -> None:
        import fitz
        from PIL import Image
        import io
        buf = io.BytesIO()
        Image.new("RGB", (200, 200), (255, 255, 255)).save(buf, format="PNG")
        img_bytes = buf.getvalue()
        doc = fitz.open()
        for _ in range(pages):
            p = doc.new_page(width=200, height=200)
            p.insert_image(fitz.Rect(0, 0, 200, 200), stream=img_bytes)
        doc.save(str(path))
        doc.close()

    def test_image_ocr_search_secret_masking_and_filename_ranking(self):
        import sqlite3
        shot = self.allowed / "shot_2026.png"
        named = self.allowed / "azure_deployment_notes.txt"
        vid = self.allowed / "azure_demo.mp4"
        self._make_png(shot)
        named.write_text("unrelated body", encoding="utf-8")
        vid.write_bytes(b"\x00\x00\x00\x18ftypmp42fakevid")

        ocr_calls = []

        def fake_ocr(img):
            ocr_calls.append(img.size)
            return (
                "Azure deployment error 503 on node pool\n"
                "Year 2026 release checklist\n"
                "Your OTP is 482910\n"
                "api_key = supersecret98765\n"
                "token AIzaSyDummyOcrKey12345678901234567890"
            )

        self.idx.set_ocr_fn(fake_ocr)
        s = self.idx.scan()
        self.assertTrue(s["ok"])
        self.assertEqual(s["ocr_indexed"], 1)
        self.assertEqual(len(ocr_calls), 1)  # Video must NEVER be OCR'd.

        # Confirm metadata table stays lean and secrets/OTPs are masked in SQLite before storage.
        conn = sqlite3.connect(str(self.db_path))
        try:
            f_cols = [r[1] for r in conn.execute("PRAGMA table_info(files)").fetchall()]
            self.assertNotIn("content_text", f_cols)
            stored = conn.execute(
                "SELECT content_text FROM file_contents WHERE path = ?",
                (str(shot.resolve()),),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertIn("Azure deployment error", stored)
        self.assertIn("2026", stored)  # Year on a separate line is preserved!
        self.assertNotIn("482910", stored)
        self.assertIn("[REDACTED_CODE]", stored)
        self.assertNotIn("supersecret98765", stored)
        self.assertNotIn("AIzaSyDummyOcrKey", stored)

        # Search finds screenshot by printed text and flags OCR match.
        res = self.idx.search("Azure deployment error", file_types="screenshot")
        self.assertEqual(res["matches"][0]["name"], "shot_2026.png")
        self.assertEqual(res["matches"][0]["matched_in"], "content (ocr)")
        self.assertNotIn("482910", res["matches"][0]["snippet"])

        # read_snippet serves masked cached OCR text for images.
        snip = self.idx.read_snippet(str(shot), query="Azure")
        self.assertTrue(snip["ok"])
        self.assertTrue(snip.get("ocr"))
        self.assertNotIn("482910", snip["snippet"])

        # Filename match still outranks OCR content match.
        ranked = self.idx.search("azure deployment")
        names = [m["name"] for m in ranked["matches"]]
        self.assertEqual(names[0], "azure_deployment_notes.txt")
        self.assertIn("shot_2026.png", names)

    def test_scanned_pdf_ocr_page_cap_and_caps_for_large_or_tiny_images(self):
        pdf = self.allowed / "scanned_invoice.pdf"
        tiny = self.allowed / "icon.png"
        big = self.allowed / "huge_raw.png"
        self._make_scanned_pdf(pdf, pages=7)
        self._make_png(tiny, size=(32, 32))
        self._make_png(big, size=(320, 180))

        calls = []

        def fake_ocr(img):
            calls.append(img.size)
            return f"Scanned invoice page marker {len(calls)}"

        self.idx.set_ocr_fn(fake_ocr)
        with patch.object(fi, "MAX_OCR_IMAGE_BYTES", 100):
            s = self.idx.scan()
        self.assertTrue(s["ok"])
        # Only 5 PDF pages OCR'd (MAX_OCR_PDF_PAGES=5); tiny icon and >MAX_OCR_IMAGE_BYTES image skipped.
        self.assertEqual(len(calls), fi.MAX_OCR_PDF_PAGES)

        res = self.idx.search("scanned invoice page marker 3", file_types="pdf")
        self.assertEqual(res["matches"][0]["name"], "scanned_invoice.pdf")
        self.assertIn("(ocr)", res["matches"][0]["matched_in"])
        self.assertIn("[Page 3 OCR]", res["matches"][0]["snippet"])

        # Second scan skips already OCR'd scanned PDF in 0 OCR calls.
        calls.clear()
        s2 = self.idx.scan()
        self.assertEqual(s2["indexed"], 0)
        self.assertEqual(len(calls), 0)

    def test_legacy_db_migration_retries_existing_images_and_transient_error(self):
        import sqlite3
        shot = self.allowed / "legacy_shot.png"
        self._make_png(shot)
        # Simulate pre-OCR database lacking file_contents.ocr_done.
        legacy_db = self.root / "legacy.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            "CREATE TABLE files (path TEXT PRIMARY KEY, name TEXT NOT NULL, stem TEXT NOT NULL, "
            "ext TEXT NOT NULL, folder TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, "
            "name_norm TEXT NOT NULL, indexed_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE file_contents (path TEXT PRIMARY KEY, content_text TEXT NOT NULL, content_norm TEXT NOT NULL)"
        )
        st_info = shot.stat()
        conn.execute(
            "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(shot.resolve()), shot.name, shot.stem, ".png", str(self.allowed), int(st_info.st_size), float(st_info.st_mtime), "legacy shot", time.time()),
        )
        conn.execute("INSERT INTO file_contents VALUES (?, ?, ?)", (str(shot.resolve()), "", ""))
        conn.commit()
        conn.close()

        idx2 = fi.FileIndex()
        idx2.enable(db_path=legacy_db, allowed_folders=[str(self.allowed)])

        # Transient error (None) must NOT mark ocr_done=1.
        idx2.set_ocr_fn(lambda _img: None)
        idx2.scan()
        self.assertEqual(idx2.search("quarterly receipt")["matches"], [])

        # Next scan retries and succeeds.
        idx2.set_ocr_fn(lambda _img: "Quarterly receipt total 500")
        s_ok = idx2.scan()
        self.assertEqual(s_ok["ocr_indexed"], 1)
        self.assertEqual(idx2.search("quarterly receipt")["matches"][0]["name"], "legacy_shot.png")

        # Subsequent scan skips it as unchanged.
        calls = []
        idx2.set_ocr_fn(lambda _img: calls.append(1) or "should not run")
        s_skip = idx2.scan()
        self.assertEqual(s_skip["unchanged"], 1)
        self.assertEqual(calls, [])

    def test_ocr_disabled_skips_image_ocr(self):
        shot = self.allowed / "disabled_shot.png"
        self._make_png(shot)
        called = []
        self.idx.set_ocr_fn(lambda _img: called.append(1) or "hidden words")
        self.idx.set_ocr_enabled(False)
        self.idx.scan()
        self.assertEqual(called, [])
        self.assertEqual(self.idx.search("hidden words")["matches"], [])

    def test_concurrent_scan_and_watcher_flush_do_not_lock_db(self):
        import threading
        for i in range(6):
            self._make_png(self.allowed / f"concurrent_{i}.png")
        extra = self.allowed / "live_note.txt"
        extra.write_text("concurrent watcher test payload", encoding="utf-8")

        def slow_ocr(_img):
            time.sleep(0.05)
            return "concurrent ocr payload"

        self.idx.set_ocr_fn(slow_ocr)
        errors: list[Exception] = []
        scan_res: list[dict] = []

        def run_scan():
            try:
                scan_res.append(self.idx.scan(force=True))
            except Exception as exc:
                errors.append(exc)

        def run_flushes():
            try:
                for i in range(8):
                    target = self.allowed / (f"concurrent_{i % 6}.png" if i % 2 else "live_note.txt")
                    with self.idx._pending_lock:
                        self.idx._pending_paths.add(str(target))
                    self.idx._flush_pending()
                    time.sleep(0.02)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=run_scan)
        t2 = threading.Thread(target=run_flushes)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(scan_res and scan_res[0]["ok"])
        self.assertEqual(len(self.idx.search("concurrent ocr payload", file_types="image")["matches"]), 6)
        self.assertEqual(len(self.idx.search("concurrent watcher test payload", file_types="txt")["matches"]), 1)

    def test_open_and_snippet_recover_unique_hallucinated_subfolder_only(self):
        pics = self.allowed / "Pictures"
        pics.mkdir()
        real_img = pics / "20260209_150420.heic"
        real_img.write_bytes(b"fakeheicdata")
        self.idx.set_ocr_fn(lambda _img: "practice questions list")
        # Force a cached OCR entry directly so test doesn't depend on Pillow HEIC decoder.
        self.idx.scan()
        with self.idx._db_write_lock:
            conn = self.idx._connect()
            try:
                conn.execute(
                    "UPDATE file_contents SET content_text = ?, content_norm = ?, ocr_done = 1 WHERE path = ?",
                    ("practice questions list", "practice questions list", str(real_img.resolve())),
                )
                conn.commit()
            finally:
                conn.close()

        wrong_path = str(pics / "Gallery" / "20260209_150420.heic")
        with patch("jarvis_file_index.os.startfile", create=True) as mock_start:
            res = self.idx.open_file(wrong_path)
            self.assertTrue(res["ok"])
            self.assertEqual(res["opened"], str(real_img.resolve()))
            self.assertEqual(res["resolved_from"], wrong_path)
            mock_start.assert_called_once_with(str(real_img.resolve()))

        snip = self.idx.read_snippet(wrong_path, query="questions")
        self.assertTrue(snip["ok"])
        self.assertTrue(snip.get("ocr"))
        self.assertEqual(snip["path"], str(real_img.resolve()))

        # Must NEVER recover if caller asks outside allowed folders.
        outside_fake = str(self.root / "outside" / "20260209_150420.heic")
        self.assertFalse(self.idx.open_file(outside_fake)["ok"])

        # Must refuse if two different files share the same basename (ambiguous).
        other_dir = self.allowed / "Other"
        other_dir.mkdir()
        (other_dir / "20260209_150420.heic").write_bytes(b"differentheic")
        self.idx.scan()
        self.assertFalse(self.idx.open_file(wrong_path)["ok"])

    def test_open_file_verifies_window_and_falls_back_to_explorer_and_allows_folders(self):
        sub = self.allowed / "GalleryFolder"
        sub.mkdir()
        photo = sub / "sample.heic"
        photo.write_bytes(b"fakeheic")

        # Allowed folder opens via explorer_folder; outside folder is blocked.
        with patch.object(self.idx, "_reveal_in_explorer", return_value=(123, "GalleryFolder - File Explorer")) as mock_rev:
            res_dir = self.idx.open_file(str(sub))
            self.assertTrue(res_dir["ok"])
            self.assertEqual(res_dir["via"], "explorer_folder")
            self.assertTrue(res_dir["verified"])
            mock_rev.assert_called_once_with(sub.resolve(), is_dir=True)
        outside_dir = self.root / "outside_dir"
        outside_dir.mkdir()
        self.assertFalse(self.idx.open_file(str(outside_dir))["ok"])

        # When os.startfile silently opens no window (e.g. PCGallery on .heic), fall back honestly to Explorer select.
        with patch("jarvis_file_index.os.startfile", create=True), \
             patch.object(self.idx, "_is_real_startfile", return_value=True), \
             patch.object(self.idx, "_snapshot_visible_windows", return_value=({10: "Chrome"}, 10)), \
             patch.object(self.idx, "_get_default_app_name", return_value="Gallery"), \
             patch.object(self.idx, "_wait_and_focus_opened_window", return_value=(0, "")), \
             patch.object(self.idx, "_reveal_in_explorer", return_value=(456, "GalleryFolder - File Explorer")) as mock_sel:
            res_fb = self.idx.open_file(str(photo))
            self.assertTrue(res_fb["ok"])
            self.assertEqual(res_fb["via"], "explorer_select")
            self.assertTrue(res_fb["verified"])
            self.assertIn("Gallery", res_fb["warning"])
            mock_sel.assert_called_once_with(photo.resolve(), is_dir=False)

        # _wait_and_focus_opened_window detects title-matching new window and focuses it.
        with patch.object(fi.FileIndex, "_snapshot_visible_windows", side_effect=[({10: "Chrome"}, 10), ({10: "Chrome", 20: "sample.heic - Photos"}, 10)]), \
             patch.object(fi.FileIndex, "_focus_window_hwnd") as mock_focus, \
             patch("jarvis_file_index.time.sleep"):
            h, t = self.idx._wait_and_focus_opened_window({10: "Chrome"}, 10, "sample.heic", "sample", timeout=0.5)
            self.assertEqual((h, t), (20, "sample.heic - Photos"))
            mock_focus.assert_called_once_with(20)


if __name__ == "__main__":
    unittest.main()
