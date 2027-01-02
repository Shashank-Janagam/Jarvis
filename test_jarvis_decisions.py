import os
import unittest
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_decisions as dec


class DecisionsTests(unittest.TestCase):
    def setUp(self):
        with dec._LOCK:
            dec._COOLDOWN.clear()
            dec._CURSOR = 0

    def test_pick_dom_step_accepts_safe_high_conf_click_and_rejects_unsafe_or_low_conf(self):
        dom = {
            "ok": True,
            "url": "https://in.bookmyshow.com/movies/hyderabad/mysaa/ET00515083",
            "title": "Mysaa",
            "modal_open": True,
            "has_canvas": False,
            "is_loading": False,
            "needs_vision": False,
            "text_excerpt": "Select language and format TELUGU 2D HINDI 2D",
            "scroll": {"can_down": False, "can_up": False},
            "items": [
                {"id": 1, "tag": "button", "role": "button", "label": "Close", "section": ""},
                {"id": 2, "tag": "div", "role": "button", "label": "TELUGU - 2D", "section": "TELUGU"},
                {"id": 3, "tag": "div", "role": "button", "label": "HINDI - 2D", "section": "HINDI"},
            ],
        }
        with patch.object(dec, "call_decisions", return_value=(
            {
                "next_action": {"type": "choice", "choice": "click_2", "confidence": 0.96},
                "safe_direct_click": {"type": "noul", "noul": 0.95},
            },
            "gemini-decision-2",
        )):
            step = dec.pick_dom_step("Book Mysaa Telugu", dom, [], ["k1"])
        self.assertIsNotNone(step)
        self.assertEqual(step["action"], "cdp_click")
        self.assertEqual(step["args"], {"target": "2", "index": 1})
        self.assertTrue(step["_via_decision"])

        # Low confidence -> None (falls back to generative planner)
        with patch.object(dec, "call_decisions", return_value=(
            {
                "next_action": {"type": "choice", "choice": "click_2", "confidence": 0.55},
                "safe_direct_click": {"type": "noul", "noul": 0.95},
            },
            "gemini-decision-2",
        )):
            self.assertIsNone(dec.pick_dom_step("Book Mysaa Telugu", dom, [], ["k1"]))

        # Unsafe click -> None
        with patch.object(dec, "call_decisions", return_value=(
            {
                "next_action": {"type": "choice", "choice": "click_2", "confidence": 0.99},
                "safe_direct_click": {"type": "noul", "noul": 0.40},
            },
            "gemini-decision-2",
        )):
            self.assertIsNone(dec.pick_dom_step("Pay now", dom, [], ["k1"]))

        # need_vision -> see_screen
        with patch.object(dec, "call_decisions", return_value=(
            {
                "next_action": {"type": "choice", "choice": "need_vision", "confidence": 0.92},
                "safe_direct_click": {"type": "noul", "noul": 0.90},
            },
            "gemini-decision-2",
        )):
            self.assertEqual(dec.pick_dom_step("Pick seat", dom, [], ["k1"])["action"], "see_screen")

        # Canvas DOM skips Decisions API completely
        dom_canvas = dict(dom, has_canvas=True)
        with patch.object(dec, "call_decisions") as mock_call:
            self.assertIsNone(dec.pick_dom_step("Pick seat", dom_canvas, [], ["k1"]))
            mock_call.assert_not_called()

    def test_verify_completion_fast_thresholds(self):
        with patch.object(dec, "call_decisions", return_value=(
            {
                "all_complete": {"noul": 0.95},
                "popup_open": {"noul": 0.02},
                "still_loading": {"noul": 0.01},
                "wrong_selection": {"noul": 0.03},
            },
            "gemini-decision-2",
        )):
            v = dec.verify_completion_fast("Open Mysaa", "img_b64", "{}", ["k1"])
        self.assertTrue(v["verified"])

        with patch.object(dec, "call_decisions", return_value=(
            {
                "all_complete": {"noul": 0.15},
                "popup_open": {"noul": 0.96},
                "still_loading": {"noul": 0.02},
                "wrong_selection": {"noul": 0.05},
            },
            "gemini-decision-2",
        )):
            v_pop = dec.verify_completion_fast("Book Mysaa", "img_b64", "{}", ["k1"])
        self.assertFalse(v_pop["verified"])
        self.assertTrue(v_pop["remaining_steps"])

        # Uncertain -> None (delegate to full generative verifier)
        with patch.object(dec, "call_decisions", return_value=(
            {
                "all_complete": {"noul": 0.72},
                "popup_open": {"noul": 0.25},
                "still_loading": {"noul": 0.05},
                "wrong_selection": {"noul": 0.10},
            },
            "gemini-decision-2",
        )):
            self.assertIsNone(dec.verify_completion_fast("Book Mysaa", "img_b64", "{}", ["k1"]))

    def test_call_decisions_falls_back_to_second_model(self):
        seen = []
        def fake_post(url, payload, timeout=4.0):
            seen.append(payload["model"])
            if payload["model"].endswith("gemini-decision-2"):
                return 503, None, "overloaded"
            return 200, {"answers": {"ok": {"type": "noul", "noul": 0.99}}}, ""
        with patch.object(dec, "_post_decisions", side_effect=fake_post), \
             patch.dict(os.environ, {"DESKTOP_DECISION_MODELS": "gemini-decision-2,gemini-decision-1"}):
            ans, used = dec.call_decisions("hi", {"ok": {"type": "noul", "instructions": "ok?"}}, ["k1"])
        self.assertEqual(used, "gemini-decision-1")
        self.assertEqual(ans["ok"]["noul"], 0.99)
        self.assertEqual(seen, ["models/gemini-decision-2", "models/gemini-decision-1"])

    def test_planner_uses_canvas_specialist_and_gemma_text_fallback(self):
        tried_models = []
        def fake_post(url, body, timeout=5):
            m = url.split("/models/")[1].split(":")[0]
            tried_models.append(m)
            return {"action": "wait", "thought": m}
        with patch.dict(os.environ, {
            "DESKTOP_PLANNER_MODELS": "gemini-3.1-flash-lite",
            "DESKTOP_CANVAS_MODELS": "gemini-robotics-er-2-preview",
            "DESKTOP_TEXT_FALLBACK_MODELS": "gemma-4-31b-it",
            "DESKTOP_PLANNER_HEDGE_SECS": "0",
        }), patch.object(dj, "load_gemini_keys", return_value=["k1"]), \
             patch.object(dj, "_planner_post_json", side_effect=fake_post), \
             patch.object(dec, "pick_dom_step", return_value=None):
            # Canvas step prepends robotics model
            dj._plan_next_step("pick seat", "img", {"cdp_dom": {"has_canvas": True}}, [])
            self.assertEqual(tried_models[0], "gemini-robotics-er-2-preview")

            # DOM-only text step falls back to Gemma 4 when primary fails
            tried_models.clear()
            def fake_fail_first(url, body, timeout=5):
                m = url.split("/models/")[1].split(":")[0]
                tried_models.append(m)
                if m == "gemini-3.1-flash-lite":
                    raise TimeoutError("timed out")
                return {"action": "wait", "thought": m}
            with patch.object(dj, "_planner_post_json", side_effect=fake_fail_first):
                res = dj._plan_next_step("click next", None, {"cdp_dom": {"has_canvas": False}}, [])
            self.assertEqual(res["thought"], "gemma-4-31b-it")
            self.assertEqual(tried_models, ["gemini-3.1-flash-lite", "gemma-4-31b-it"])

    def test_pick_dom_step_filters_busy_60_item_page_instead_of_bypassing(self):
        items = [
            {"id": i, "tag": "div", "role": "button", "label": f"Nav item {i}", "section": ""}
            for i in range(1, 56)
        ]
        # Put a text input and goal-matching button near the end (index > 45).
        items.append({"id": 56, "tag": "input", "role": "textbox", "label": "Search movies", "section": ""})
        items.append({"id": 57, "tag": "button", "role": "button", "label": "Book tickets Mysaa", "section": "Telugu"})
        items.append({"id": 58, "tag": "a", "role": "link", "label": "Footer link", "section": ""})
        dom = {
            "ok": True,
            "url": "https://in.bookmyshow.com/movies/hyderabad/mysaa/ET00515083",
            "title": "Mysaa",
            "modal_open": False,
            "has_canvas": False,
            "is_loading": False,
            "needs_vision": False,
            "text_excerpt": "Mysaa",
            "scroll": {"can_down": True, "can_up": False},
            "items": items,
        }
        seen_criteria = {}
        def fake_call(inp, questions, keys):
            seen_criteria.update(questions["next_action"]["criteria"])
            return {
                "next_action": {"type": "choice", "choice": "click_57", "confidence": 0.91},
                "safe_direct_click": {"type": "noul", "noul": 0.95},
            }, "gemini-decision-2"
        with patch.object(dec, "call_decisions", side_effect=fake_call):
            step = dec.pick_dom_step("Book tickets for Mysaa", dom, [], ["k1"])
        self.assertIsNotNone(step)
        self.assertEqual(step["action"], "cdp_click")
        self.assertEqual(step["args"], {"target": "57", "index": 1})
        self.assertIn("click_57", seen_criteria)
        self.assertNotIn("click_56", seen_criteria)
        click_keys = [k for k in seen_criteria if k.startswith("click_")]
        self.assertLessEqual(len(click_keys), 45)

    def test_verify_visual_condition_fast_and_check_visual_condition_integration(self):
        with patch.object(dec, "call_decisions", return_value=({"matched": {"noul": 0.94}}, "gemini-decision-2")):
            self.assertEqual(dec.verify_visual_condition_fast("VM stopped", "Azure", "img", ["k1"])[0], True)
        with patch.object(dec, "call_decisions", return_value=({"matched": {"noul": 0.08}}, "gemini-decision-2")):
            self.assertEqual(dec.verify_visual_condition_fast("VM stopped", "Azure", "img", ["k1"])[0], False)
        with patch.object(dec, "call_decisions", return_value=({"matched": {"noul": 0.50}}, "gemini-decision-2")):
            self.assertIsNone(dec.verify_visual_condition_fast("VM stopped", "Azure", "img", ["k1"]))

        import numpy as np
        from PIL import Image
        fake_img = Image.fromarray(np.zeros((100, 100, 3), dtype=np.uint8))
        with patch.object(dj.ImageGrab, "grab", return_value=fake_img), \
             patch.object(dj, "load_gemini_keys", return_value=["k1"]), \
             patch.object(dec, "verify_visual_condition_fast", return_value=(True, "gemini-decision-2: matched (95%)")), \
             patch.object(dj, "_post_fast_json_raw", side_effect=AssertionError("Should not hit generative fallback")):
            matched, reason = dj._check_visual_condition("Popup closed", "Chrome")
        self.assertTrue(matched)
        self.assertIn("gemini-decision-2", reason)

    def test_plan_next_step_uses_tighter_dom_timeout_and_local_instant_commands(self):
        seen_timeouts = []
        def fake_post(url, system_prompt, img_b64, prompt_text, model_name, temperature, timeout, max_tokens=320):
            seen_timeouts.append((img_b64 is not None, timeout))
            return {"action": "wait", "thought": "ok"}
        with patch.dict(os.environ, {
            "DESKTOP_PLANNER_MODELS": "gemini-3.5-flash-lite",
            "DESKTOP_PLANNER_TIMEOUT": "5",
            "DESKTOP_PLANNER_DOM_TIMEOUT": "3.5",
            "DESKTOP_PLANNER_HEDGE_SECS": "0",
        }), patch.object(dj, "load_gemini_keys", return_value=["k1"]), \
             patch.object(dj, "_post_planner_with_thinking_fallback", side_effect=fake_post), \
             patch.object(dec, "pick_dom_step", return_value=None):
            dj._plan_next_step("click next", None, {"cdp_dom": {"items": []}}, [])
            dj._plan_next_step("click next", "img_b64", {"cdp_dom": {"items": []}}, [])
        self.assertEqual(seen_timeouts, [(False, 3.5), (True, 5.0)])

        self.assertIsNone(dj._local_instant_command(["open chrome"], include_open=False))
        self.assertEqual(dj._local_instant_command(["open chrome"], include_open=True)[:2], ("open_app", {"name": "chrome"}))
        self.assertEqual(dj._local_instant_command(["open bookmyshow"], include_open=True)[:2], ("open_app", {"name": "bookmyshow"}))
        self.assertEqual(dj._local_instant_command(["mute"], include_open=False)[2], "vol_mute")
        self.assertEqual(dj._local_instant_command(["refresh page"], include_open=False)[2], "refresh")
        self.assertEqual(dj._local_instant_command(["close tab"], include_open=True)[2], "close_tab")
        self.assertEqual(dj._instant_action_key("open_app", {"name": "BookMyShow"}), "open:bookmyshow")


if __name__ == "__main__":
    unittest.main()
