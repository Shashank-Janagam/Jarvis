"""Unit tests for delete_chat_message (hidden right-click / hover menu in WhatsApp & chat apps)."""
import types
import unittest
from unittest.mock import patch

import desktop_jarvis as j


class DeleteChatMessageTests(unittest.TestCase):
    def test_tool_registered_and_prompt_updated(self):
        names = {t["name"] for t in j.TOOLS[0]["functionDeclarations"]}
        self.assertIn("delete_chat_message", names)
        self.assertIn("delete_chat_message", j.SYSTEM_INSTRUCTION)
        self.assertIn("delete_chat_message", j.PLANNER_PROMPT)

    def test_right_click_delete_for_everyone_success(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        clicks = []
        stage = [0]
        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 0 and "delete" in labels:
                return {"name": "Delete", "cx": 820, "cy": 540}
            if stage[0] == 1 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 760, "cy": 520}
            return None
        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (820, 540):
                stage[0] = 1
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "typo msg", "norm": "typo msg", "cx": 900, "cy": 600, "source": "uia"}]),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="typo msg", scope="everyone", contact="Saiteja")
        self.assertTrue(res["ok"])
        self.assertEqual(res["scope"], "everyone")
        self.assertEqual(res["confirm_clicked"], "Delete for everyone")
        self.assertEqual(clicks[0], (900, 600, "right"))
        self.assertEqual(clicks[1], (820, 540, "left"))
        self.assertEqual(clicks[2], (760, 520, "left"))

    def test_refuses_silent_downgrade_when_everyone_unavailable(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        pressed = []
        stage = [0]
        def _fake_menu_missing(labels, exact_only=False, **kw):
            if stage[0] == 0 and "delete" in labels:
                return {"name": "Delete", "cx": 820, "cy": 540}
            if stage[0] == 1 and "delete for me" in labels:
                return {"name": "Delete for me", "cx": 760, "cy": 560}
            return None
        def _fake_click_missing(x, y, button="left"):
            if (x, y) == (820, 540):
                stage[0] = 1
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click_missing),
            patch.object(j.pyautogui, "press", side_effect=lambda k: pressed.append(k)),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "old msg", "norm": "old msg", "cx": 900, "cy": 600, "source": "uia"}]),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu_missing),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "capture_screen_jpeg_b64", return_value=""),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="old msg", scope="everyone")
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("scope_unavailable"))
        self.assertIn("escape", pressed)

    def test_refuses_ambiguous_different_messages(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(
                j, "_find_chat_bubble_candidates",
                return_value=[
                    {"text": "call me later", "norm": "call me later", "cx": 900, "cy": 600, "source": "uia"},
                    {"text": "call mom now", "norm": "call mom now", "cx": 900, "cy": 500, "source": "uia"},
                ],
            ),
            patch.object(j, "capture_screen_jpeg_b64", return_value=""),
        ):
            res, _ = j._delete_chat_message_fast(message="call", scope="me")
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("ambiguous"))

    def test_detect_open_confirmation_popup_generalized(self):
        # WhatsApp delete popup
        wa_items = [
            {"name": "Delete message?", "type": "Text", "cx": 700, "cy": 420},
            {"name": "Delete for everyone", "type": "Button", "cx": 700, "cy": 490},
            {"name": "Delete for me", "type": "Button", "cx": 700, "cy": 540},
            {"name": "Cancel", "type": "Button", "cx": 700, "cy": 590},
        ]
        pop = j._detect_open_confirmation_popup(wa_items)
        self.assertIsNotNone(pop)
        self.assertIn("Delete for everyone", [b["name"] for b in pop["buttons"]])

        # Generic Cancel + Discard / Move to Trash popup
        gen_items = [
            {"name": "Discard", "type": "Button", "cx": 650, "cy": 500},
            {"name": "Cancel", "type": "Button", "cx": 760, "cy": 500},
        ]
        pop2 = j._detect_open_confirmation_popup(gen_items)
        self.assertIsNotNone(pop2)
        self.assertIn("Discard", [b["name"] for b in pop2["buttons"]])

        # Normal page without confirmation popup
        normal_items = [
            {"name": "Home", "type": "Button", "cx": 100, "cy": 50},
            {"name": "Search", "type": "Edit", "cx": 500, "cy": 50},
        ]
        self.assertIsNone(j._detect_open_confirmation_popup(normal_items))

        # _verify_after_action marks action_completed=False when popup appears
        with (
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_active_window_title", return_value="WhatsApp"),
            patch.object(j, "_detect_open_confirmation_popup", return_value=pop),
            patch.object(j, "capture_screen_jpeg_b64", return_value=""),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._verify_after_action({"ok": True})
        self.assertTrue(res.get("confirmation_popup_open"))
        self.assertFalse(res.get("action_completed"))
        self.assertIn("do NOT claim", res.get("next_action_required", ""))

        # Prompts include generalized rule
        self.assertIn("CONFIRMATION POPUPS & TWO-STEP ACTIONS", j.SYSTEM_INSTRUCTION)
        self.assertIn("CONFIRMATION POPUPS & TWO-STEP ACTIONS", j.PLANNER_PROMPT)

    def test_whatsapp_2026_multiselect_dustbin_then_popup(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=2880, height=1800)
        clicks = []
        stage = [0]

        def _fake_collect(scope="active", max_depth=24, max_items=200, query=None):
            if stage[0] == 1:
                items = [
                    {"name": "Cancel selection", "type": "Button", "cx": 862, "cy": 1648},
                    {"name": "Delete", "type": "Button", "cx": 2628, "cy": 1648},
                ]
                if query:
                    ql = query.lower()
                    return [e for e in items if ql in e["name"].lower()]
                return items
            return []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 0 and "delete" in labels:
                return {"name": "Delete", "cx": 2724, "cy": 961}
            if stage[0] == 2 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 1440, "cy": 819}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (2724, 961):
                stage[0] = 1
            elif (x, y) == (2628, 1648):
                stage[0] = 2

        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "14:40 Read", "norm": "14 40 read", "cx": 2700, "cy": 1058, "source": "uia"}]),
            patch.object(j, "_collect_ui_elements", side_effect=_fake_collect),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(clicks, [
            (2700, 1058, "right"),   # bubble
            (2724, 961, "left"),     # context menu Delete
            (2628, 1648, "left"),    # bottom bar Delete dustbin
            (1440, 819, "left"),     # popup Delete for everyone
        ])

    def test_already_in_multiselect_clicks_dustbin_then_confirms(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=2880, height=1800)
        clicks = []
        stage = [1]

        def _fake_collect(scope="active", max_depth=24, max_items=200, query=None):
            if stage[0] == 1:
                items = [
                    {"name": "Cancel selection", "type": "Button", "cx": 862, "cy": 1648},
                    {"name": "Delete", "type": "Button", "cx": 2628, "cy": 1648},
                ]
                return [e for e in items if not query or query.lower() in e["name"].lower()]
            return []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 2 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 1440, "cy": 819}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (2628, 1648):
                stage[0] = 2

        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_collect_ui_elements", side_effect=_fake_collect),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(clicks, [(2628, 1648, "left"), (1440, 819, "left")])

    def test_never_claims_deleted_if_popup_still_open(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=2880, height=1800)
        calls = [0]
        def _fake_menu(labels, exact_only=False, **kw):
            calls[0] += 1
            if "delete" in labels:
                return {"name": "Delete", "cx": 2724, "cy": 961}
            if "delete for me" in labels:
                return {"name": "Delete for me", "cx": 1440, "cy": 905}
            return None

        still_pop = {"prompt": "Delete for me", "buttons": [{"name": "Delete for me", "x": 500, "y": 503}]}
        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "hi", "norm": "hi", "cx": 2700, "cy": 1058, "source": "uia"}]),
            patch.object(j, "_collect_ui_elements", return_value=[]),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=still_pop),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "capture_screen_jpeg_b64", return_value=""),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="hi", scope="me")

        self.assertFalse(res["ok"])
        self.assertFalse(res.get("deleted"))
        self.assertTrue(res.get("confirmation_popup_open"))

    def test_whatsapp_text_message_cancel_delete_bar(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=2880, height=1800)
        clicks = []
        stage = [1]

        def _fake_collect(scope="active", max_depth=24, max_items=200, query=None):
            if stage[0] == 1:
                items = [
                    {"name": "Cancel delete", "type": "Button", "cx": 862, "cy": 1648},
                    {"name": "Delete", "type": "Button", "cx": 2800, "cy": 1648},
                ]
                return [e for e in items if not query or query.lower() in e["name"].lower()]
            return []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 2 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 1440, "cy": 819}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (2800, 1648):
                stage[0] = 2

        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_collect_ui_elements", side_effect=_fake_collect),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(clicks, [(2800, 1648, "left"), (1440, 819, "left")])

    def test_left_half_window_and_labeled_menuitem_dustbin(self):
        # Window tiled on left half (cx=1080 < sw*0.50, cy=1280 < sh*0.85) with 'Delete 1 message' MenuItem.
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1200, height=1400)
        clicks = []
        stage = [1]

        def _fake_collect(scope="active", max_depth=24, max_items=200, query=None):
            if stage[0] == 1:
                items = [
                    {"name": "Cancel selection", "type": "Button", "cx": 180, "cy": 1280},
                    {"name": "Delete 1 message", "type": "MenuItem", "cx": 1080, "cy": 1280},
                ]
                return [e for e in items if not query or query.lower() in e["name"].lower()]
            return []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 2 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 600, "cy": 680}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (1080, 1280):
                stage[0] = 2

        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_collect_ui_elements", side_effect=_fake_collect),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(clicks, [(1080, 1280, "left"), (600, 680, "left")])

    def test_direct_uia_fallback_finds_dustbin_when_collect_empty(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1600, height=1200)
        clicks = []
        stage = [1]

        class _FakeRect:
            left, top, right, bottom = 0, 0, 1600, 1200

        class _FakeRoot:
            BoundingRectangle = _FakeRect()
            def Exists(self, *a): return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _fake_cached(root, types_t, budget=0.14, max_scan=360):
            if stage[0] == 1:
                return [
                    ("Cancel delete", "ButtonControl", 220, 1080),
                    ("Delete", "ButtonControl", 1480, 1080),
                ]
            return []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 2 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 800, "cy": 580}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (1480, 1080):
                stage[0] = 2

        fake_auto = types.SimpleNamespace(UIAutomationInitializerInThread=lambda: _FakeCtx())
        with (
            patch.object(j.pyautogui, "size", return_value=(2880, 1800)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_collect_ui_elements", return_value=[]),
            patch.object(j, "_uia_root", return_value=_FakeRoot()),
            patch.object(j, "_browser_document_root", return_value=None),
            patch.object(j, "_uia_find_all_cached", side_effect=_fake_cached),
            patch.object(j, "auto", fake_auto),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(clicks, [(1480, 1080, "left"), (800, 580, "left")])

    def test_header_bounds_skips_chrome_toolbar_and_noise(self):
        import jarvis_whatsapp as jw

        class _DocRect:
            left, top, right, bottom = 0, 128, 1920, 1040

        doc = types.SimpleNamespace(BoundingRectangle=_DocRect())
        min_x, min_y, max_x, max_y = jw._header_bounds_from_doc_or_win(j, 1920, 1080, doc=doc)
        self.assertEqual(min_y, 128)
        self.assertGreater(max_y, 200)
        self.assertLess(min_x, max_x)
        self.assertTrue(jw._is_browser_chrome_noise("Bookmark this tab"))
        self.assertTrue(jw._is_browser_chrome_noise("https://web.whatsapp.com"))
        self.assertFalse(jw._is_browser_chrome_noise("Contact info Saiteja"))

    def test_delete_auto_opens_contact_chat_on_header_mismatch(self):
        import jarvis_whatsapp as jw

        win = types.SimpleNamespace(title="WhatsApp - Google Chrome", left=0, top=0, width=1400, height=900)
        hdr_calls = {"n": 0}
        opened = []

        def _fake_hdr(contact, sw, sh):
            hdr_calls["n"] += 1
            return (True, "Contact info Saiteja") if hdr_calls["n"] >= 2 else (False, "Other Chat")

        def _fake_open(_dj, contact, message, app="whatsapp", send=True, open_only=False):
            opened.append((contact, open_only))
            return {"ok": True}, None

        stage = [0]

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 0 and "delete" in labels:
                return {"name": "Delete", "cx": 820, "cy": 540}
            if stage[0] == 1 and "delete for everyone" in labels:
                return {"name": "Delete for everyone", "cx": 760, "cy": 520}
            return None

        def _fake_click(x, y, button="left"):
            if (x, y) == (820, 540):
                stage[0] = 1

        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", side_effect=_fake_hdr),
            patch.object(jw, "_send_chat_message_fast", side_effect=_fake_open),
            patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "hi", "norm": "hi", "cx": 900, "cy": 600, "source": "uia"}]),
            patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
            patch.object(j, "_detect_open_confirmation_popup", return_value=None),
            patch.object(j, "_screen_thumb", return_value=None),
            patch.object(j, "_verify_after_action", side_effect=lambda p, **kw: (p, None)),
            patch.object(j.time, "sleep"),
        ):
            res, _ = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertEqual(opened, [("Saiteja", True)])

    def test_delete_aborts_immediately_on_kill_seq_change(self):
        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        clicks = []
        orig_kseq = j._KILL_SEQ

        def _bump_on_find(*a, **kw):
            j._KILL_SEQ += 1
            return [{"text": "hi", "norm": "hi", "cx": 900, "cy": 600, "source": "uia"}]

        try:
            with (
                patch.object(j.pyautogui, "size", return_value=(1400, 900)),
                patch.object(j.pyautogui, "moveTo"),
                patch.object(j.pyautogui, "click", side_effect=lambda *a, **kw: clicks.append(a)),
                patch.object(j, "_find_desktop_app_window", return_value=win),
                patch.object(j, "_activate_window"),
                patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
                patch.object(j, "_find_chat_bubble_candidates", side_effect=_bump_on_find),
                patch.object(j, "_collect_ui_elements", return_value=[]),
                patch.object(j.time, "sleep"),
            ):
                res, _ = j._delete_chat_message_fast(message="hi", scope="everyone", contact="Saiteja")
        finally:
            j._KILL_SEQ = orig_kseq

        self.assertFalse(res["ok"])
        self.assertTrue(res.get("cancelled"))
        self.assertEqual(clicks, [])

    def test_inspect_wa_message_bubbles_fast_newest_first_and_filters(self):
        import sys
        import jarvis_whatsapp as jw

        class _Rect:
            def __init__(self, l, t, r, b):
                self.left, self.top, self.right, self.bottom = l, t, r, b

        class _Ctrl:
            def __init__(self, ct_name, name, rc, children=()):
                self.ControlTypeName = ct_name
                self.Name = name
                self.BoundingRectangle = rc
                self._children = list(children)
            def GetChildren(self):
                return self._children

        class _El:
            def __init__(self, ct, name, rc, offscreen=False, ctrl=None):
                self.CachedControlType = ct
                self.CachedName = name
                self.CachedBoundingRectangle = rc
                self.CachedIsOffscreen = offscreen
                self.ctrl = ctrl

        class _Arr:
            def __init__(self, items):
                self._items = items
                self.Length = len(items)
            def GetElement(self, i):
                return self._items[i]

        class _CacheReq:
            def AddProperty(self, prop):
                pass

        class _FakeUia:
            def CreatePropertyCondition(self, pid, val):
                return (pid, val)
            def CreateOrConditionFromArray(self, arr):
                return ("or", arr)
            def CreateCacheRequest(self):
                return _CacheReq()

        CT_DATA, CT_EDIT, CT_BTN = 50029, 50004, 50000
        fake_mod = types.SimpleNamespace(
            PropertyId=types.SimpleNamespace(
                ControlTypeProperty=1,
                NameProperty=2,
                BoundingRectangleProperty=3,
                IsOffscreenProperty=4,
            ),
            ControlType=types.SimpleNamespace(
                DataItemControl=CT_DATA,
                EditControl=CT_EDIT,
                ButtonControl=CT_BTN,
            ),
        )
        fake_pkg = types.SimpleNamespace(uiautomation=fake_mod)

        # Older outgoing match (should NOT be picked because we exit early on the newest matching outgoing row)
        row_old = _Ctrl("DataItemControl", "", _Rect(480, 260, 1360, 340), [
            _Ctrl("TextControl", "hello old", _Rect(980, 270, 1280, 305)),
            _Ctrl("ImageControl", "Read", _Rect(1290, 305, 1310, 325)),
        ])
        # Newer outgoing deleted placeholder (must be skipped)
        row_deleted = _Ctrl("DataItemControl", "", _Rect(480, 360, 1360, 440), [
            _Ctrl("TextControl", "You deleted this message", _Rect(950, 370, 1300, 405)),
            _Ctrl("ImageControl", "Read", _Rect(1305, 405, 1325, 425)),
        ])
        # Newer outgoing valid match (MUST be picked first!)
        row_new = _Ctrl("DataItemControl", "", _Rect(480, 460, 1360, 540), [
            _Ctrl("TextControl", "hello new", _Rect(980, 470, 1280, 505)),
            _Ctrl("ImageControl", "Delivered", _Rect(1290, 505, 1310, 525)),
        ])
        # Newest incoming message (must be skipped when for_everyone=True)
        row_incoming = _Ctrl("DataItemControl", "", _Rect(480, 560, 1360, 640), [
            _Ctrl("TextControl", "hello incoming", _Rect(520, 570, 760, 605)),
        ])

        elements = [
            _El(CT_BTN, "Contact info Saiteja", _Rect(460, 20, 760, 70)),
            _El(CT_EDIT, "Type a message", _Rect(540, 820, 1280, 870)),
            _El(CT_DATA, "", _Rect(480, 260, 1360, 340), ctrl=row_old),
            _El(CT_DATA, "", _Rect(480, 360, 1360, 440), ctrl=row_deleted),
            _El(CT_DATA, "", _Rect(480, 460, 1360, 540), ctrl=row_new),
            _El(CT_DATA, "", _Rect(480, 560, 1360, 640), ctrl=row_incoming),
        ]
        visited = []

        class _RawRoot:
            def FindAllBuildCache(self, scope, cond, cr):
                return _Arr(elements)

        class _FakeRoot:
            Element = _RawRoot()
            BoundingRectangle = _Rect(0, 0, 1400, 900)
            def Exists(self, *a):
                return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _create_ctrl(el):
            visited.append(el.ctrl)
            return el.ctrl

        fake_auto = types.SimpleNamespace(
            UIAutomationInitializerInThread=lambda: _FakeCtx(),
            Control=types.SimpleNamespace(CreateControlFromElement=_create_ctrl),
        )
        with (
            patch.dict(sys.modules, {"uiautomation": fake_pkg, "uiautomation.uiautomation": fake_mod}),
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j, "_uia_root", return_value=_FakeRoot()),
            patch.object(j, "_browser_document_root", return_value=None),
            patch.object(j, "_get_fast_uia", return_value=_FakeUia()),
            patch.object(j, "auto", fake_auto),
        ):
            tgt, pane_x, ok = jw._inspect_wa_message_bubbles_fast(j, message_query="hello", for_everyone=True)

        self.assertTrue(ok)
        self.assertEqual(pane_x, 460)
        self.assertIsNotNone(tgt)
        self.assertEqual(tgt["text"], "hello new")
        self.assertTrue(tgt["is_out"])
        self.assertEqual(tgt["row_box"], (480, 460, 1360, 540))
        self.assertIn("box", tgt)
        # Early exit: row_old must never even be walked!
        self.assertNotIn(row_old, visited)

    def test_fast_delete_skips_screenshot_and_verify_after_action(self):
        import jarvis_whatsapp as jw

        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        stage = [0]
        close_polls = [0]
        clicks = []
        clock = [100.0]

        def _mono():
            clock[0] += 0.05
            return clock[0]

        class _FakeRect:
            left, top, right, bottom = 0, 0, 1400, 900

        class _FakeRoot:
            BoundingRectangle = _FakeRect()
            def Exists(self, *a): return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _fake_cached(root, types_t, budget=0.08, max_scan=80, include_unnamed=False):
            if stage[0] == 1:
                if "MenuItemControl" in types_t:
                    return [("Delete", "MenuItemControl", 1220, 520)]
                return []
            if stage[0] == 2:
                return [("Delete for everyone", "ButtonControl", 700, 480), ("Cancel", "ButtonControl", 820, 480)]
            if stage[0] == 3:
                close_polls[0] += 1
                if close_polls[0] == 1:
                    return [("Delete for everyone", "ButtonControl", 700, 480)]
                # Chat bubble mentions "delete for everyone" — must NOT falsely flag modal still open!
                return [("you said delete for everyone", "ButtonControl", 1050, 400)]
            return []

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if button == "right":
                stage[0] = 1
            elif (x, y) == (1220, 520):
                stage[0] = 2
            elif (x, y) == (700, 480):
                stage[0] = 3

        fake_auto = types.SimpleNamespace(UIAutomationInitializerInThread=lambda: _FakeCtx())
        fast_tgt = {
            "text": "oops",
            "norm": "oops",
            "is_out": True,
            "has_media": False,
            "box": (980, 500, 1260, 545),
            "row_box": (480, 495, 1360, 550),
            "cx": 1120,
            "cy": 522,
            "source": "fast_uia",
        }
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_uia_fg_hwnd", return_value=999),
            patch.object(jw, "_webview2_child_hwnd", return_value=(12345, False)),
            patch.object(jw, "_inspect_wa_message_bubbles_fast", return_value=(fast_tgt, 460, True)),
            patch.object(j, "_uia_root", return_value=_FakeRoot()),
            patch.object(j, "_browser_document_root", return_value=None),
            patch.object(j, "_uia_find_all_cached", side_effect=_fake_cached),
            patch.object(j, "auto", fake_auto),
            patch.object(j, "_verify_after_action") as mock_verify,
            patch.object(j, "capture_screen_jpeg_b64") as mock_cap,
            patch.object(j.time, "monotonic", side_effect=_mono),
            patch.object(j.time, "sleep"),
        ):
            res, img = j._delete_chat_message_fast(message="oops", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertIsNone(img)
        self.assertEqual(res["via"], "right_click_bubble")
        self.assertEqual(close_polls[0], 2)
        mock_verify.assert_not_called()
        mock_cap.assert_not_called()

    def test_select_messages_fallback_clicks_menu_checkbox_and_confirms(self):
        import jarvis_whatsapp as jw

        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        stage = [0]
        clicks = []
        clock = [200.0]

        def _mono():
            clock[0] += 0.05
            return clock[0]

        class _FakeRect:
            left, top, right, bottom = 0, 0, 1400, 900

        class _FakeRoot:
            BoundingRectangle = _FakeRect()
            def Exists(self, *a): return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _fake_cached(root, types_t, budget=0.08, max_scan=80, include_unnamed=False):
            if stage[0] == 1 and "ButtonControl" in types_t and "MenuItemControl" not in types_t:
                return [("Menu", "ButtonControl", 1350, 80)]
            if stage[0] == 2 and "MenuItemControl" in types_t:
                return [("Select messages", "MenuItemControl", 1260, 140)]
            if stage[0] == 3 and "CheckBoxControl" in types_t:
                return [("", "CheckBoxControl", 540, 620)]
            if stage[0] == 4:
                return [("Cancel selection", "ButtonControl", 540, 840), ("Delete", "ButtonControl", 1300, 840)]
            if stage[0] == 5:
                return [("Delete for everyone", "ButtonControl", 700, 480), ("Cancel", "ButtonControl", 820, 480)]
            return []

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if button == "right":
                stage[0] = 1
            elif (x, y) == (1350, 80):
                stage[0] = 2
            elif (x, y) == (1260, 140):
                stage[0] = 3
            elif (x, y) == (540, 620):
                stage[0] = 4
            elif (x, y) == (1300, 840):
                stage[0] = 5
            elif (x, y) == (700, 480):
                stage[0] = 6

        fake_auto = types.SimpleNamespace(UIAutomationInitializerInThread=lambda: _FakeCtx())
        fast_tgt = {
            "text": "stubborn msg",
            "norm": "stubborn msg",
            "is_out": True,
            "has_media": False,
            "box": (980, 600, 1260, 640),
            "row_box": (480, 595, 1360, 645),
            "cx": 1120,
            "cy": 620,
            "source": "fast_uia",
        }
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
            patch.object(j, "_uia_fg_hwnd", return_value=999),
            patch.object(jw, "_webview2_child_hwnd", return_value=(12345, False)),
            patch.object(jw, "_inspect_wa_message_bubbles_fast", return_value=(fast_tgt, 460, True)),
            patch.object(j, "_collect_ui_elements", return_value=[]),
            patch.object(j, "_wait_for_menu_or_dialog_item", return_value=None),
            patch.object(j, "_uia_root", return_value=_FakeRoot()),
            patch.object(j, "_browser_document_root", return_value=None),
            patch.object(j, "_uia_find_all_cached", side_effect=_fake_cached),
            patch.object(j, "auto", fake_auto),
            patch.object(j, "capture_screen_jpeg_b64") as mock_cap,
            patch.object(j.time, "monotonic", side_effect=_mono),
            patch.object(j.time, "sleep"),
        ):
            res, img = j._delete_chat_message_fast(message="stubborn msg", scope="everyone", contact="Saiteja")

        self.assertTrue(res["ok"])
        self.assertIsNone(img)
        self.assertEqual(res["via"], "select_messages_fallback")
        self.assertIn((1350, 80, "left"), clicks)   # Header Menu
        self.assertIn((1260, 140, "left"), clicks)  # Select messages
        self.assertIn((540, 620, "left"), clicks)   # Row CheckBox
        self.assertIn((1300, 840, "left"), clicks)  # Selection Bar Delete
        self.assertIn((700, 480, "left"), clicks)   # Delete for everyone
        mock_cap.assert_not_called()

    def test_stale_goal_cancel_does_not_abort_direct_delete_or_wait(self):
        import jarvis_tools as jt

        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        stage = [0]
        clicks = []

        def _fake_menu(labels, exact_only=False, **kw):
            if stage[0] == 0 and "delete" in labels:
                return {"name": "Delete", "cx": 820, "cy": 540}
            if stage[0] == 1 and "delete for me" in labels:
                return {"name": "Delete for me", "cx": 760, "cy": 520}
            return None

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if (x, y) == (820, 540):
                stage[0] = 1

        was_active = j.GOAL_ACTIVE.is_set()
        was_cancel = j.GOAL_CANCEL.is_set()
        orig_kseq = j._KILL_SEQ
        try:
            j.GOAL_ACTIVE.clear()
            j.GOAL_CANCEL.set()  # Stale leftover from an earlier Esc×2
            with (
                patch.object(j.pyautogui, "size", return_value=(1400, 900)),
                patch.object(j.pyautogui, "moveTo"),
                patch.object(j.pyautogui, "click", side_effect=_fake_click),
                patch.object(j.pyautogui, "press"),
                patch.object(j, "_find_desktop_app_window", return_value=win),
                patch.object(j, "_activate_window"),
                patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")),
                patch.object(j, "_find_chat_bubble_candidates", return_value=[{"text": "hi", "norm": "hi", "cx": 900, "cy": 600, "source": "uia"}]),
                patch.object(j, "_find_menu_or_dialog_item", side_effect=_fake_menu),
                patch.object(j, "_detect_open_confirmation_popup", return_value=None),
                patch.object(j, "_screen_thumb", return_value=None),
                patch.object(j.time, "sleep"),
            ):
                res, img = j._delete_chat_message_fast(message="last", scope="me", contact="Saiteja")
            self.assertTrue(res["ok"])
            self.assertIsNone(img)
            self.assertEqual(clicks, [(900, 600, "right"), (820, 540, "left"), (760, 520, "left")])

            # wait_for_screen also ignores stale GOAL_CANCEL when no goal is active, but honors kill_seq changes.
            with patch.object(j, "_screen_thumb_gray", return_value=None), patch.object(j.time, "sleep"):
                w_ok, _ = jt._dispatch_tool(j, "wait_for_screen", {"max_seconds": 0.25})
            self.assertNotEqual(w_ok.get("cancelled"), True)

            w_kill, _ = j._wait_for_screen_settle(max_seconds=1.0, kill_seq=j._KILL_SEQ - 1)
            self.assertFalse(w_kill["ok"])
            self.assertTrue(w_kill["cancelled"])
            self.assertTrue(bool(w_kill.get("error")))
        finally:
            j._KILL_SEQ = orig_kseq
            if was_active:
                j.GOAL_ACTIVE.set()
            else:
                j.GOAL_ACTIVE.clear()
            if was_cancel:
                j.GOAL_CANCEL.set()
            else:
                j.GOAL_CANCEL.clear()

    def test_sequential_delete_three_messages_without_selection_mode(self):
        import jarvis_whatsapp as jw

        win = types.SimpleNamespace(title="WhatsApp", left=0, top=0, width=1400, height=900)
        remaining = [
            {"text": "msg 3", "combined": "msg 3", "is_out": True, "has_media": False, "box": (980, 500, 1260, 545), "row_box": (480, 495, 1360, 550), "cx": 1120, "cy": 522, "source": "fast_uia"},
            {"text": "msg 2", "combined": "msg 2", "is_out": True, "has_media": False, "box": (980, 400, 1260, 445), "row_box": (480, 395, 1360, 450), "cx": 1120, "cy": 422, "source": "fast_uia"},
            {"text": "msg 1", "combined": "msg 1", "is_out": True, "has_media": False, "box": (980, 300, 1260, 345), "row_box": (480, 295, 1360, 350), "cx": 1120, "cy": 322, "source": "fast_uia"},
        ]
        stage = [0]
        clicks = []
        clock = [300.0]

        def _mono():
            clock[0] += 0.05
            return clock[0]

        class _FakeRect:
            left, top, right, bottom = 0, 0, 1400, 900

        class _FakeRoot:
            BoundingRectangle = _FakeRect()
            def Exists(self, *a): return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _fake_scan(_dj, message_query="", for_everyone=True):
            return (remaining[0], 460, True) if remaining else (None, 460, True)

        def _fake_cached(root, types_t, budget=0.08, max_scan=80, include_unnamed=False):
            if stage[0] == 1 and "MenuItemControl" in types_t:
                return [("Delete", "MenuItemControl", 1220, 460)]
            if stage[0] == 2:
                return [("Delete for everyone", "ButtonControl", 700, 480), ("Cancel", "ButtonControl", 820, 480)]
            return []

        def _fake_click(x, y, button="left"):
            clicks.append((x, y, button))
            if button == "right":
                stage[0] = 1
            elif (x, y) == (1220, 460):
                stage[0] = 2
            elif (x, y) == (700, 480):
                stage[0] = 0
                if remaining:
                    remaining.pop(0)

        fake_auto = types.SimpleNamespace(UIAutomationInitializerInThread=lambda: _FakeCtx())
        with (
            patch.object(j.pyautogui, "size", return_value=(1400, 900)),
            patch.object(j.pyautogui, "moveTo"),
            patch.object(j.pyautogui, "click", side_effect=_fake_click),
            patch.object(j.pyautogui, "press"),
            patch.object(j, "_find_desktop_app_window", return_value=win),
            patch.object(j, "_activate_window"),
            patch.object(j, "_verify_chat_header_matches", return_value=(True, "Saiteja")) as mock_hdr,
            patch.object(j, "_uia_fg_hwnd", return_value=999),
            patch.object(jw, "_webview2_child_hwnd", return_value=(12345, False)),
            patch.object(jw, "_inspect_wa_message_bubbles_fast", side_effect=_fake_scan),
            patch.object(jw, "_try_wa_select_messages_multi") as mock_multi_sel,
            patch.object(jw, "_try_wa_select_messages_delete") as mock_single_sel,
            patch.object(j, "_collect_ui_elements", return_value=[]),
            patch.object(j, "_uia_root", return_value=_FakeRoot()),
            patch.object(j, "_browser_document_root", return_value=None),
            patch.object(j, "_uia_find_all_cached", side_effect=_fake_cached),
            patch.object(j, "auto", fake_auto),
            patch.object(j, "capture_screen_jpeg_b64") as mock_cap,
            patch.object(j.time, "monotonic", side_effect=_mono),
            patch.object(j.time, "sleep"),
        ):
            res, img = j._delete_chat_message_fast(message="last", scope="everyone", contact="Saiteja", count=3)

        self.assertTrue(res["ok"])
        self.assertIsNone(img)
        self.assertEqual(res["deleted_count"], 3)
        self.assertEqual(res["requested_count"], 3)
        self.assertEqual(res["deleted"], ["msg 3", "msg 2", "msg 1"])
        self.assertEqual(res["via"], "sequential_fast_delete")
        # Header verified ONCE; Selection Mode NEVER called!
        self.assertEqual(mock_hdr.call_count, 1)
        mock_multi_sel.assert_not_called()
        mock_single_sel.assert_not_called()
        mock_cap.assert_not_called()
        self.assertEqual(clicks, [
            (1234, 520, "right"), (1220, 460, "left"), (700, 480, "left"),  # msg 3
            (1234, 420, "right"), (1220, 460, "left"), (700, 480, "left"),  # msg 2
            (1234, 320, "right"), (1220, 460, "left"), (700, 480, "left"),  # msg 1
        ])

    def test_guard_blocks_duplicate_delete_chat_message_without_faking_ok(self):
        seen = {}
        first = j._guard_turn_tool_call("delete_chat_message", {"message": "last", "scope": "me"}, seen, {}, set(), False)
        second = j._guard_turn_tool_call("delete_chat_message", {"message": "last", "scope": "me"}, seen, {}, set(), False)
        self.assertIsNone(first)
        self.assertIsNotNone(second)
        self.assertFalse(second["ok"])
        self.assertIn("count=N", second["error"])


if __name__ == "__main__":
    unittest.main()
