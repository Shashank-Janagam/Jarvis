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


if __name__ == "__main__":
    unittest.main()
