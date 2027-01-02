"""Unit tests for the localhost-only Chrome CDP controller and site search fast-paths."""
import unittest
from unittest.mock import Mock, patch

import jarvis_cdp as cdp
import desktop_jarvis as j


class CdpTests(unittest.TestCase):
    def test_site_search_urls(self):
        self.assertEqual(cdp.site_search_url("amazon", "wireless mouse"), "https://www.amazon.in/s?k=wireless+mouse")
        self.assertEqual(cdp.site_search_url("YouTube", "telugu songs"), "https://www.youtube.com/results?search_query=telugu+songs")
        self.assertEqual(cdp.site_search_url("flipkart", "laptop"), "https://www.flipkart.com/search?q=laptop")
        self.assertEqual(cdp.site_search_url("blinkit", "milk"), "https://blinkit.com/s/?q=milk")
        self.assertIsNone(cdp.site_search_url("unknown", "milk"))

    def test_safe_http_url_blocks_non_http(self):
        self.assertEqual(cdp._safe_http_url("https://www.amazon.in"), "https://www.amazon.in")
        self.assertEqual(cdp._safe_http_url("portal.azure.com"), "https://portal.azure.com")
        for bad in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "chrome://settings", "data:text/html,hi", ""):
            self.assertIsNone(cdp._safe_http_url(bad), bad)

    def test_cdp_tools_registered_and_isolated(self):
        names = {t["name"] for t in j.TOOLS[0]["functionDeclarations"]}
        for expected in ("cdp_open", "cdp_snapshot", "cdp_click", "cdp_type", "cdp_select", "cdp_scroll", "cdp_navigate"):
            self.assertIn(expected, names)
        self.assertEqual(cdp.HOST, "127.0.0.1")
        self.assertIn(".jarvis_chrome_profile", str(cdp.PROFILE_DIR))

    def test_cdp_navigate_disallowed_url_rejected(self):
        res = cdp.navigate("file:///C:/Windows/System32/cmd.exe")
        self.assertFalse(res["ok"])

    def test_cdp_search_calls_navigate_with_direct_url(self):
        with patch.object(cdp, "navigate", return_value={"ok": True}) as nav:
            res = cdp.search("amazon", "shoes")
        self.assertTrue(res["ok"])
        nav.assert_called_once_with("https://www.amazon.in/s?k=shoes", port=cdp.DEFAULT_PORT)

        with patch.object(cdp, "is_connected", return_value=False), \
             patch.object(cdp, "navigate", return_value={"ok": True}) as nav:
            res_bms = cdp.search("bookmyshow", "Mysaa")
        self.assertTrue(res_bms["ok"])
        nav.assert_called_once_with("https://in.bookmyshow.com", port=cdp.DEFAULT_PORT)

    def test_cdp_click_and_snapshot_when_disconnected(self):
        with patch.object(cdp, "is_connected", return_value=False):
            self.assertFalse(cdp.snapshot()["ok"])
            self.assertFalse(cdp.click("1")["ok"])
            self.assertFalse(cdp.type_text("hi")["ok"])
            self.assertFalse(cdp.scroll("down")["ok"])
            self.assertFalse(cdp.select_option("", "State Bank of India")["ok"])

    def test_planner_post_json_uses_keepalive_session(self):
        fake_resp = Mock(status_code=200)
        fake_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"action":"done"}'}]}}]
        }
        fake_sess = Mock()
        fake_sess.post.return_value = fake_resp
        with patch.object(j._PLANNER_HTTP_TLS, "session", fake_sess, create=True):
            out = j._planner_post_json("https://example.invalid/gen", b"{}", timeout=12)
        self.assertEqual(out, {"action": "done"})
        fake_sess.post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
