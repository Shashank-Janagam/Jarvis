"""Unit tests for semantic search (embeddings), multi-tab DOM reader, and site playbooks."""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import desktop_jarvis as dj
import jarvis_cdp as cdp
import jarvis_embeddings as emb
import jarvis_ext_bridge as ext
import jarvis_file_index as fi
import jarvis_playbooks as pb
import jarvis_planner as pl
import jarvis_state as st


class EmbeddingsAndSemanticSearchTests(unittest.TestCase):
    def test_vector_pack_unpack_and_cosine(self):
        v1 = emb.normalize_vec([3.0, 4.0, 0.0])
        blob = emb.pack_vec(v1)
        self.assertEqual(len(blob), 12)
        u1 = emb.unpack_vec(blob)
        self.assertAlmostEqual(emb.cosine_similarity(v1, u1), 1.0, places=5)
        self.assertAlmostEqual(emb.cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, places=5)

    def test_file_index_hybrid_semantic_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            allowed = root / "docs"
            allowed.mkdir()
            f_redis = allowed / "backend_cv.txt"
            f_other = allowed / "cooking_notes.txt"
            f_redis.write_text("Built low-latency caching tier with Upstash and Redis pipelines.", encoding="utf-8")
            f_other.write_text("Pasta recipe with basil, olive oil, and garlic.", encoding="utf-8")

            idx = fi.FileIndex()
            idx.enable(db_path=root / "index.db", allowed_folders=[str(allowed)])
            scan = idx.scan()
            self.assertEqual(scan["indexed"], 2)

            # Fake deterministic 3D embeddings: backend_cv aligns with query, cooking_notes orthogonal.
            def fake_batch(texts, keys, **kw):
                out = []
                for t in texts:
                    if "redis" in t.lower() or "caching" in t.lower():
                        out.append(emb.normalize_vec([1.0, 0.1, 0.0]))
                    else:
                        out.append(emb.normalize_vec([0.0, 1.0, 0.0]))
                return out, "gemini-embedding-2"

            def fake_embed(text, keys, **kw):
                return emb.normalize_vec([1.0, 0.05, 0.0]), "gemini-embedding-2"

            with patch.object(emb, "batch_embed_texts", side_effect=fake_batch) as mock_b, \
                 patch.object(emb, "embed_text", side_effect=fake_embed):
                er = idx.index_embeddings(keys=["k1"])
                self.assertTrue(er["ok"])
                self.assertEqual(er["embedded"], 2)
                mock_b.assert_called_once()

                # Query shares ZERO keywords with filename or file text ('distributed memory store').
                res = idx.search("distributed memory store", keys=["k1"])
                self.assertTrue(res["ok"])
                self.assertTrue(res["semantic_used"])
                self.assertGreaterEqual(len(res["matches"]), 1)
                self.assertEqual(res["matches"][0]["name"], "backend_cv.txt")
                self.assertIn("semantic", res["matches"][0]["matched_in"])

    def test_multimodal_image_embeddings(self):
        from PIL import Image
        import base64, io

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            allowed = root / "pics"
            allowed.mkdir()
            photo = allowed / "IMG_9999.png"
            Image.new("RGBA", (800, 600), (220, 40, 40, 255)).save(photo)
            bad = allowed / "broken.jpg"
            bad.write_bytes(b"not-an-image")

            b64 = emb.image_to_embed_jpeg_b64(photo, max_dim=384)
            self.assertIsNotNone(b64)
            thumb = Image.open(io.BytesIO(base64.b64decode(b64)))
            self.assertLessEqual(max(thumb.size), 384)
            self.assertIsNone(emb.image_to_embed_jpeg_b64(bad))

            # Verify OCR-empty image routes to embed_image_multimodal and stores vec_kind='image'.
            doc = allowed / "notes.txt"
            doc.write_text("Project roadmap and architecture milestones.", encoding="utf-8")
            idx = fi.FileIndex()
            idx.enable(db_path=root / "index.db", allowed_folders=[str(allowed)])
            idx.scan()

            with patch.object(emb, "batch_embed_texts", return_value=([emb.normalize_vec([0.0, 1.0, 0.0])], "gemini-embedding-2")) as mock_txt, \
                 patch.object(emb, "embed_image_multimodal", return_value=(emb.normalize_vec([1.0, 0.0, 0.0]), "gemini-embedding-2")) as mock_img:
                res = idx.index_embeddings(keys=["k1"])
                self.assertTrue(res["ok"])
                self.assertEqual(res["images_embedded"], 1)
                self.assertEqual(mock_txt.call_count, 1)
                self.assertEqual(mock_img.call_count, 1)
                conn = idx._connect()
                try:
                    kinds = {pathlib.Path(p).name: k for p, k in conn.execute("SELECT path, vec_kind FROM file_embeddings").fetchall()}
                finally:
                    conn.close()
                self.assertEqual(kinds.get("IMG_9999.png"), "image")
                self.assertEqual(kinds.get("notes.txt"), "text")

                # Query matching image vector returns the textless photo even with generic IMG_9999 filename.
                with patch.object(emb, "embed_text", return_value=(emb.normalize_vec([0.99, 0.01, 0.0]), "gemini-embedding-2")):
                    sr = idx.search("red graphic banner", file_types="image", keys=["k1"])
                    self.assertTrue(sr["semantic_used"])
                    self.assertEqual(sr["matches"][0]["name"], "IMG_9999.png")
                    self.assertIn("semantic", sr["matches"][0]["matched_in"])

    def test_state_search_memories_caches_vectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            store.remember("Prefers Prasad's IMAX for evening movies", key="cinema")
            store.remember("Uses VS Code Dark Modern theme", key="editor")

            def fake_batch(texts, keys, **kw):
                return [
                    emb.normalize_vec([1.0, 0.0] if "movie" in t.lower() or "imax" in t.lower() else [0.0, 1.0])
                    for t in texts
                ], "gemini-embedding-2"

            def fake_embed(text, keys, **kw):
                return emb.normalize_vec([0.98, 0.05]), "gemini-embedding-2"

            with patch.object(emb, "batch_embed_texts", side_effect=fake_batch) as mock_b, \
                 patch.object(emb, "embed_text", side_effect=fake_embed):
                r1 = store.search_memories("favorite theater", keys=["k1"])
                self.assertTrue(r1["semantic_used"])
                self.assertEqual(r1["matches"][0]["key"], "cinema")
                self.assertEqual(mock_b.call_count, 1)

                # Second call must reuse in-RAM cached document vectors.
                r2 = store.search_memories("weekend film spot", keys=["k1"])
                self.assertTrue(r2["semantic_used"])
                self.assertEqual(mock_b.call_count, 1)


class MultiTabSynthesisTests(unittest.TestCase):
    def test_cdp_read_tabs_skips_sensitive_tabs(self):
        pages = [
            {"title": "Laptop A - Amazon", "url": "https://www.amazon.in/dp/A", "webSocketDebuggerUrl": "ws://1"},
            {"title": "HDFC NetBanking Login", "url": "https://netbanking.hdfcbank.com/login", "webSocketDebuggerUrl": "ws://2"},
            {"title": "Laptop B - Flipkart", "url": "https://www.flipkart.com/p/B", "webSocketDebuggerUrl": "ws://3"},
        ]

        async def fake_cdp_call(ws_url, cmds, timeout=3.5):
            label = "Laptop A specs ₹65,000" if ws_url == "ws://1" else "Laptop B specs ₹62,000"
            return [{"result": {"value": {"ok": True, "title": label, "url": ws_url, "text": label, "headings": [], "tables": []}}}]

        with patch.object(cdp, "is_connected", return_value=True), \
             patch.object(cdp, "_list_pages", return_value=pages), \
             patch.object(cdp, "_cdp_call", side_effect=fake_cdp_call):
            res = cdp.read_tabs(query="", max_tabs=5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["tab_count"], 3)
            self.assertFalse(res["tabs"][0]["skipped_sensitive"])
            self.assertTrue(res["tabs"][1]["skipped_sensitive"])
            self.assertEqual(res["tabs"][1]["text"], "")
            self.assertFalse(res["tabs"][2]["skipped_sensitive"])

    def test_facade_routes_read_tabs_and_tool_registered(self):
        tool_names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        self.assertIn("cdp_read_tabs", tool_names)
        self.assertIn("get_site_playbook", tool_names)

        bridge = MagicMock()
        bridge.is_connected.return_value = True
        bridge.read_tabs.return_value = {"ok": True, "tab_count": 2, "tabs": []}
        facade = ext.WebDomFacade(bridge, cdp)
        res = facade.read_tabs(query="github", max_tabs=4, max_chars_per_tab=1200)
        self.assertTrue(res["ok"])
        bridge.read_tabs.assert_called_once_with(query="github", max_tabs=4, max_chars_per_tab=1200)


class SitePlaybooksTests(unittest.TestCase):
    def test_match_and_user_override(self):
        hit = pb.match_playbook(url="https://in.bookmyshow.com/movies/hyderabad/mysaa/ET00515083")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["id"], "bookmyshow")
        self.assertTrue(hit["stop_before_payment"])
        hint = pb.format_playbook_hint(hit)
        self.assertIn("Select language and format", hint)
        self.assertIn("HARD STOP", hint)

        hit_az = pb.match_playbook(goal="Check if my Azure portal VM is running")
        self.assertEqual(hit_az["id"], "azure_portal")

        with tempfile.TemporaryDirectory() as tmp:
            up = pathlib.Path(tmp) / "playbooks.json"
            saved = pb.save_user_playbook(
                {"id": "custom_lms", "domains": ["lms.college.edu"], "rules": ["Open Assignments tab first."]},
                user_path=up,
            )
            self.assertTrue(saved["ok"])
            hit_custom = pb.match_playbook(url="https://lms.college.edu/home", user_path=up)
            self.assertEqual(hit_custom["id"], "custom_lms")

    def test_planner_injects_playbook_hint(self):
        captured = {}

        def fake_post(url, sys_p, img, prompt_text, model_name, temp, to, max_tokens=384):
            captured["prompt"] = prompt_text
            return {"action": "cdp_click", "args": {"target": "2D", "index": 1}, "thought": "inside modal"}

        with patch.object(dj, "load_gemini_keys", return_value=["k1"]), \
             patch.object(dj.decisions, "is_enabled", return_value=False), \
             patch.object(dj, "_post_planner_with_thinking_fallback", side_effect=fake_post), \
             patch.dict("os.environ", {"DESKTOP_PLANNER_HEDGE_SECS": "0"}):
            pl._plan_next_step(
                dj,
                "Book 2 Telugu tickets for Mysaa",
                None,
                {"active_window": "Mysaa - BookMyShow - Chrome", "cdp_dom": {"url": "https://in.bookmyshow.com/movies/hyderabad/mysaa", "items": []}},
                [],
            )
        self.assertIn("SITE PLAYBOOK (bookmyshow):", captured["prompt"])


if __name__ == "__main__":
    unittest.main()
