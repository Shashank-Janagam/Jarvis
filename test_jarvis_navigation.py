"""Offline checks. No real input, network or screenshot capture."""
import contextlib
import io
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

import desktop_jarvis as j
import jarvis_navigation as nav


class Navigation(unittest.TestCase):
    def setUp(self):
        nav.ROUTES.clear()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.object(j.explore,"inspect",return_value=[]))
        self.inputs = []
        self.plan = Mock()
        self.verifier = Mock(return_value={"verified":True, "proof":"Selected Astra"})
        self.hwnd = 9
        self.view = [{"name":"Model", "type":"Button"}]
        def controls(scope, **kw):
            if scope == "taskbar":
                return []
            return self.view[:kw["max_items"]]
        def action(name, args):
            self.inputs.append(name)
            return {"ok": True, "type":"Button","clicked":args.get("name"), "screen_changed":True}, None
        self.stack.enter_context(patch.multiple(j, _plan_next_step=self.plan, _call_planner_json=self.verifier,
            _active_window_title=lambda:"Testing", _uia_fg_hwnd=lambda:self.hwnd,
            capture_screen_jpeg_b64=lambda **kw:"image", get_som_tags_summary=lambda:[],
            _collect_ui_elements=controls, _collect_screen_text=lambda **kw:[],
            _screen_patch=lambda *a: j.np.zeros((12,12)), _dispatch_tool=action,
            pyautogui=SimpleNamespace(size=lambda:(1920,1080),getAllTitles=lambda:["Testing"])))
        self.done = {"action":"done","evidence":"Astra selected"}
        self.click = {"action":"click_ui_element","args":{"name":"Model"}}

    def test_hidden_menu(self):
        self.view += [{"name":str(i)*35,"type":"Button"} for i in range(248)]
        self.view.append({"name":"Astra","type":"MenuItem"})
        self.plan.side_effect=[self.click,{"action":"hover_screen","args":{"x":300,"y":500}},
            {"action":"scroll_screen","args":{"amount":-120,"x":450,"y":400}},
            {"action":"failed"}, {"action":"click_ui_element","args":{"name":"Astra"}},self.done]
        result,_=j.execute_goal_loop("select Astra")
        self.assertTrue(result["ok"])
        ctx=self.plan.call_args_list[4].args[2]
        self.assertEqual(json.loads(nav.context_payload(ctx))["active_ui_elements"][-1][1],"Astra")
        self.assertEqual(len(self.inputs),4)
        self.plan.side_effect=[self.done]
        j.execute_goal_loop("select Astra")
        self.assertIn("Model", self.plan.call_args.args[2]["previous_verified_route"])

    def test_false_success(self):
        self.plan.return_value=self.done
        self.verifier.return_value={"verified":False}
        self.assertFalse(j.execute_goal_loop("select Astra")[0]["ok"])
        self.assertFalse(nav.ROUTES)

    def test_changed_window(self):
        def changed(*args):
            self.hwnd += 1
            return self.click
        self.plan.side_effect=changed
        self.assertFalse(j.execute_goal_loop("switch model",2)[0]["ok"])
        self.assertFalse(self.inputs)

    def test_hidden_target_reveal_then_verify(self):
        target = j.explore.Path("reveal", "Archive reports", (31,))
        panel = j.explore.Path("scroll", "Reports", (30,), "down", 0)
        self.plan.side_effect = [{"action":"failed"}, {"action":"failed"}, self.done]
        with patch.object(j.explore,"inspect",return_value=[panel,target]), \
             patch.object(j.explore,"perform",return_value=True) as perform:
            result,_ = j.execute_goal_loop("Find Archive reports")
        self.assertTrue(result["ok"])
        self.assertEqual(perform.call_args.args[1], target)
        self.assertEqual(self.plan.call_args.args[3][-1]["result"]["operation"],"reveal")
        self.assertEqual(self.inputs, [])

    def test_navigation_changes_pane_when_stuck(self):
        paths = [j.explore.Path("scroll","Users",(11,),"down",0),
                 j.explore.Path("scroll","Other",(12,),"right",0)]
        self.plan.side_effect = [{"action":"explore","args":{"target":"Users"}},
                                 {"action":"failed","reason":"missing"},self.done]
        with patch.object(j.explore,"inspect",return_value=paths), \
             patch.object(j.explore,"perform",side_effect=[False,True]) as perform:
            result,_ = j.execute_goal_loop("Find users")
        self.assertEqual([call.args[1] for call in perform.call_args_list],paths)
        self.assertTrue(result["ok"])

    def test_backtrack_only_own_menu(self):
        opened = j.explore.Path("expand","More options",(81,))
        close = j.explore.Path("collapse","More options",(81,))
        unrelated = j.explore.Path("collapse","Unrelated menu",(82,))
        self.plan.side_effect = [{"action":"explore"}, {"action":"failed"}, self.done]
        with patch.object(j.explore,"inspect",side_effect=[[unrelated,opened],[unrelated,close],[]]), \
             patch.object(j.explore,"perform",return_value=True) as perform:
            j.execute_goal_loop("Find export")
        self.assertEqual([call.args[1] for call in perform.call_args_list],[opened,close])

    def test_ambiguous_is_not_an_exploration_request(self):
        self.plan.return_value={"action":"failed","reason":"ambiguous"}
        with patch.object(j.explore,"perform") as perform:
            result,_=j.execute_goal_loop("Open Alex")
            perform.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(self.plan.call_count,1)

    def test_custom_pane_scroll_and_rediscovery(self):
        self.view = [dict(name=f"Tile {i}",type="ListItem",cx=300+300*i,cy=550) for i in range(4)]
        self.plan.side_effect = [{"action":"failed"},{"action":"failed"},self.done]
        with patch.object(j,"_dispatch_tool",return_value=({"ok":True},None)) as tool:
            result,_=j.execute_goal_loop("Find a hidden tile")
        self.assertTrue(result["ok"])
        self.assertEqual(tool.call_args.args[0],"scroll_screen")
        self.assertEqual(tool.call_args.args[1]["direction"],"horizontal")
        self.assertGreater(tool.call_args.args[1]["amount"],0)

    def test_fallback_avoids_unrelated_actions(self):
        state = j.explore.Explorer("open settings")
        buttons = [dict(name=n,type="Button",cx=50,cy=100) for n in
                   ("Delete","Send","Buy","More options","More options")]
        self.assertIsNone(state.fallback(buttons,1000,800))

    def test_repeat(self):
        self.plan.return_value=self.click
        self.assertFalse(j.execute_goal_loop("switch model",5)[0]["ok"])
        self.assertEqual(len(self.inputs),1)

    def test_disabled_and_moved(self):
        with patch.object(j.auto, "ControlFromPoint") as hit, patch.object(j.ctypes.windll.user32,"WindowFromPoint",return_value=9):
            hit.return_value=SimpleNamespace(IsEnabled=False)
            self.assertIn("disabled",j._check_point(1,1))
            hit.return_value=SimpleNamespace(IsEnabled=True,ControlTypeName="ButtonControl",Name="Delete")
            self.assertIn("changed",j._check_point(1,1,"Model"))

    def test_watch(self):
        w=nav.Watches()
        w.thread=SimpleNamespace(is_alive=lambda:True)
        with patch.object(j,"_emit_watch_notice") as notice, patch.object(j,"_uia_is_hwnd_slow",return_value=False):
            for phrase in ("Test","Testing","Model"):
                w.handle(j,"watch_task",{"condition":phrase})
            w.scan(j)
            w.scan(j)
            self.assertEqual(notice.call_count,2)
            self.assertEqual(w.handle(j,"stop_watch",{})["stopped"],1)

    def test_new_notification_sender_and_message(self):
        w=nav.Watches()
        w.thread=SimpleNamespace(is_alive=lambda:True)
        events=[{"id":"old","source":"WhatsApp","senders":["WhatsApp","Sai Teja"],
                 "labels":["Notification","WhatsApp","Sai Teja","Hello there"]}]
        with patch.object(j,"_collect_notification_events",side_effect=lambda:events[:]), \
             patch.object(j,"_emit_watch_notice") as notice:
            w.handle(j,"watch_task",{"condition":"message from Sai Teja containing Hello"})
            w.scan(j)  # existing toast is the baseline
            self.assertEqual(notice.call_count,0)
            events[0] = {"id":"new","source":"WhatsApp","senders":["WhatsApp","Sai Teja"],
                         "labels":["Notification","WhatsApp","Sai Teja","Hello again"]}
            w.scan(j)
            self.assertEqual(notice.call_count,1)
            w.scan(j)
            self.assertEqual(notice.call_count,1)
            w.scan(j)
            self.assertEqual(notice.call_count,1)

    def test_notification_avoids_message_body_as_sender(self):
        event={"id":"x","source":"WhatsApp","senders":["WhatsApp","Alice"],
               "labels":["Notification","WhatsApp","Alice","Message mentions Bob"]}
        self.assertFalse(nav.notification_matches("message from Bob",event,j._semantic_name_score))
        self.assertTrue(nav.notification_matches("message from Alice",event,j._semantic_name_score))
        self.assertFalse(nav.notification_matches("message from Alice containing Secret",event,j._semantic_name_score))
        self.assertTrue(nav.notification_matches("message from Alice containing Bob",event,j._semantic_name_score))

    def test_notification_between_registration_and_first_poll(self):
        w=nav.Watches()
        w.thread=SimpleNamespace(is_alive=lambda:True)
        events=[{"id":"old","source":"Whatsapp","senders":["Whatsapp","Alice"],
                 "labels":["Whatsapp","Alice","Old message"]}]
        with patch.object(j,"_collect_notification_events",side_effect=lambda:events[:]), \
             patch.object(j,"_emit_watch_notice") as notice:
            w.handle(j,"watch_task",{"condition":"notification from WhatsApp"})
            events.append({"id":"new","source":"Whatsapp","senders":["Whatsapp","Bob"],
                           "labels":["Whatsapp","Bob","New message"]})
            w.scan(j)
            self.assertEqual(notice.call_count,1)

    def test_github_success_sends_note_once(self):
        w = nav.Watches()
        w.thread = SimpleNamespace(is_alive=lambda: True)
        events = []
        call = Mock(return_value=({"ok": True, "sent": True,
                                   "submission_verified": True}, None))
        notice = Mock()
        with patch.object(j, "_collect_notification_events", side_effect=lambda: events[:]), \
             patch.object(j, "run_tool", call), \
             patch.object(j, "_emit_watch_notice", notice):
            created = w.handle(j, "watch_task", {
                "condition": "GitHub Actions succeeded",
                "contact": "Sai Teja", "message": "The build succeeded"
            })
            self.assertTrue(created["ok"])
            events.append({"id": "run-1", "source": "Github",
                           "senders": ["Github", "Build workflow"],
                           "labels": ["Github", "Build workflow", "Completed successfully"]})
            w.scan(j)
            for _ in range(100):
                if notice.called:
                    break
                threading.Event().wait(.01)
            self.assertTrue(notice.called)
            self.assertIn("Submitted note", notice.call_args.args[0])
            w.scan(j)
            call.assert_called_once_with("send_chat_message", {
                "contact": "Sai Teja", "message": "The build succeeded",
                "app": "whatsapp", "send": True
            })

    def test_watch_does_not_claim_failed_send(self):
        w = nav.Watches()
        w.jobs[1] = dict(condition="Build passed", action="", contact="Sai Teja",
                         message="Done", app="whatsapp", pending=True)
        w.running = 1
        with patch.object(j, "run_tool", return_value=({"ok": True, "sent": True,
                                                        "submission_verified": False}, None)), \
             patch.object(j, "_emit_watch_notice") as notice:
            w.act(j, 1)
            self.assertIn("unverified", notice.call_args.args[0])
            self.assertNotIn("Submitted", notice.call_args.args[0])

    def test_watch_requires_exact_note_fields(self):
        w = nav.Watches()
        self.assertFalse(w.handle(j, "watch_task", {
            "condition": "GitHub Actions succeeded", "contact": "Sai Teja"})["ok"])
        self.assertFalse(w.handle(j, "watch_task", {
            "condition": "GitHub Actions succeeded", "message": "Done"})["ok"])
        self.assertFalse(nav.notification_matches(
            "GitHub Actions succeeded",
            {"source": "Github", "senders": ["Github"],
             "labels": ["Github", "Workflow completed"]}, j._semantic_name_score))

    def test_direct_github_run_baseline_then_send(self):
        w = nav.Watches()
        w.thread = SimpleNamespace(is_alive=lambda: True)
        old = {"id": 21, "name": "CI", "head_branch": "main",
               "conclusion": "success", "run_number": 21}
        new = {"id": 22, "name": "CI", "head_branch": "main",
               "conclusion": "success", "run_number": 22}
        runs = [[old], [new, old]]
        send = Mock(return_value=({"ok": True, "sent": True,
                                   "submission_verified": True}, None))
        with patch.object(nav, "github_runs", side_effect=lambda repo: runs.pop(0)), \
             patch.object(j, "run_tool", send), \
             patch.object(j, "_emit_watch_notice") as notice:
            result = w.handle(j, "watch_github_action", {
                "repository": "owner/repository", "workflow": "CI",
                "branch": "main", "contact": "Sai Teja", "message": "CI passed"
            })
            self.assertTrue(result["ok"])
            self.assertEqual(w.jobs[result["id"]]["seen_run_ids"], {"21"})
            json.dumps(w.handle(j, "list_watches", {}))
            w.jobs[result["id"]]["last_poll"] = 0
            w.scan(j)
            for _ in range(100):
                if notice.called:
                    break
                threading.Event().wait(.01)
            self.assertTrue(notice.called)
            send.assert_called_once()
            self.assertEqual(w.handle(j, "list_watches", {})["watches"], {})

    def test_github_requires_repository_and_real_success(self):
        self.assertEqual(nav.github_successes([
            {"id": 1, "name": "CI", "head_branch": "main", "conclusion": "failure"},
            {"id": 2, "name": "CI", "head_branch": "dev", "conclusion": "success"},
        ], "CI", "main"), {})
        w = nav.Watches()
        with patch.object(nav, "github_runs", side_effect=ValueError("Bad repository")):
            result = w.handle(j, "watch_github_action", {
                "repository": "bad", "contact": "Sai Teja", "message": "Done"})
            self.assertFalse(result["ok"])

    def test_action_queue(self):
        w=nav.Watches()
        w.thread=SimpleNamespace(is_alive=lambda:True)
        w.handle(j,"watch_task",{"condition":"Testing","action":"open app"})
        event=threading.Event()
        with patch.object(j,"execute_goal_loop",return_value=({"ok":True},None)) as goal, patch.object(j,"_emit_watch_notice",side_effect=lambda x:event.set()), patch.object(j,"_uia_is_hwnd_slow",return_value=False):
            j.GOAL_ACTIVE.set()
            try:
                w.scan(j)
                goal.assert_not_called()
            finally:
                j.GOAL_ACTIVE.clear()
            w.scan(j)
            self.assertTrue(event.wait(2))
            w.scan(j)
            goal.assert_called_once_with("open app")

    def test_prep(self):
        warm=nav.Preparation()
        with patch.object(j,"_uia_is_hwnd_slow",return_value=False):
            warm.start(j,"switch the")
            for _ in range(100):
                if not warm.running:
                    break
                threading.Event().wait(.005)
            self.assertEqual(warm.take(9,"Testing"),self.view)
            self.assertIsNone(warm.take(9,"Testing"))
            self.assertEqual(self.inputs,[])

    def test_model_path(self):
        selector=("Select ChatGPT model","ButtonControl",750,550)
        parent=("Select model","MenuItemControl",690,400)
        target=("GPT-6.3 Astra","RadioButtonControl",600,320)
        selected=("6.3 Astra","TextControl",732,550)
        views=[[selector],[selector,parent],[selector,target],[selector,selected]]
        pointer=Mock()
        pointer.onScreen.return_value=True
        with patch.object(j,"_active_window_title",return_value="ChatGPT - Google Chrome"), patch.object(j,"_check_point",return_value=None), patch.object(nav,"selector_rows",side_effect=views), patch.object(j,"pyautogui",pointer):
            res,_=j.execute_goal_loop("Switch to GPT-6.3 Astra")
            self.assertEqual(res["evidence"],"6.3 Astra")
            self.assertEqual([call.args for call in pointer.click.call_args_list],[(750,550),(690,400),(600,320)])
            self.plan.assert_not_called()

    def test_require_selected_value(self):
        selector=("Select ChatGPT model","ButtonControl",750,550)
        other=("6.2 Sol","TextControl",730,550)
        entry=("GPT-6.3 Astra","RadioButtonControl",500,300)
        self.assertNotEqual(nav.model_step([selector,other,entry],"6.3 astra")[0],"verified")
        self.assertEqual(nav._model_target("Switch to GPT 6.3 Astra and submit"),"")
        self.assertFalse(nav._model_equal("6.30 Astra","6.3"))

    def test_unverified_action_and_cancel(self):
        def cancel(*args):
            j.cancel_active_goal()
            return self.click
        self.plan.side_effect=cancel
        result,_=j.execute_goal_loop("change settings")
        self.assertTrue(result["cancelled"])
        self.assertFalse(self.inputs)
        j.GOAL_CANCEL.clear()

    def test_live_tool_schema(self):
        names=[t['name'] for t in j.TOOLS[0]['functionDeclarations']]
        for name in (*nav.WATCH_NAMES,'hover_screen','execute_goal'):
            self.assertEqual(names.count(name),1)
        self.assertIn("default 12", str(j.TOOLS))

    def test_done_rejected_when_remaining_steps_returned_then_completes(self):
        seen_history = []
        plans = [self.done, self.click, self.done]
        def fake_plan(g, img, ctx, hist):
            seen_history.append(list(hist))
            return plans.pop(0)
        self.plan.side_effect = fake_plan
        self.verifier.side_effect = [
            {"verified": True, "proof": "Opened dialog", "remaining_steps": ["Click 'Delete for me'"]},
            {"verified": True, "proof": "Message deleted", "remaining_steps": ["None"]},
        ]
        res, _ = j.execute_goal_loop("delete message for me")
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["evidence"], "Message deleted")
        self.assertEqual(len(self.inputs), 1)
        hist_after_reject = seen_history[1]
        self.assertEqual(hist_after_reject[-1]["action"], "verify_completion")
        self.assertEqual(hist_after_reject[-1]["result"]["remaining_steps"], ["Click 'Delete for me'"])

    def test_done_blocked_by_open_confirmation_popup(self):
        self.view = [
            {"name": "Delete for me", "type": "Button", "cx": 500, "cy": 500},
            {"name": "Cancel", "type": "Button", "cx": 600, "cy": 500},
        ]
        seen_history = []
        plans = [self.done, {"action": "click_ui_element", "args": {"name": "Delete for me"}}, self.done]
        def fake_plan(g, img, ctx, hist):
            seen_history.append(list(hist))
            return plans.pop(0)
        def click_and_close(name, args):
            self.inputs.append(name)
            self.view = [{"name": "Chat", "type": "Text"}]
            return {"ok": True, "clicked": args.get("name"), "screen_changed": True}, None
        self.plan.side_effect = fake_plan
        self.verifier.return_value = {"verified": True, "proof": "Popup closed and deleted", "remaining_steps": []}
        with patch.object(j, "_dispatch_tool", side_effect=click_and_close):
            res, _ = j.execute_goal_loop("delete message")
        self.assertTrue(res["ok"])
        self.assertEqual(self.verifier.call_count, 1)  # blocked first done deterministically before calling verifier
        hist = seen_history[1]
        self.assertTrue(hist[-1]["result"]["confirmation_popup_open"])
        self.assertTrue(any("Delete for me" in s for s in hist[-1]["result"]["remaining_steps"]))

    def test_non_blocking_cart_cue_passed_to_verifier(self):
        self.view = [{"name": "Proceed to Buy", "type": "Button", "cx": 800, "cy": 400}]
        self.plan.side_effect = [self.done]
        self.verifier.return_value = {"verified": True, "proof": "Cart page open with Proceed to Buy", "remaining_steps": []}
        res, _ = j.execute_goal_loop("open cart and stop before buying")
        self.assertTrue(res["ok"])
        payload = json.loads(self.verifier.call_args.args[2])
        self.assertIn("possible_popup", payload)
        self.assertIn("Proceed to Buy", payload["possible_popup"]["prompt"])

    def test_done_rejected_empty_proof_and_caps_honestly(self):
        self.plan.return_value = self.done
        self.verifier.return_value = {"verified": True, "proof": ""}
        res, _ = j.execute_goal_loop("select Astra", max_steps=8)
        self.assertFalse(res["ok"])
        self.assertEqual(self.verifier.call_count, 3)  # initial + 2 rechecks

    def test_verifier_receives_active_controls_when_visible_text_empty(self):
        self.view = [{"name": f"Control {i}", "type": "Button"} for i in range(30)]
        self.plan.side_effect = [self.done]
        self.verifier.return_value = {"verified": True, "proof": "Control 0 visible", "remaining_steps": []}
        res, _ = j.execute_goal_loop("check controls")
        self.assertTrue(res["ok"])
        payload = json.loads(self.verifier.call_args.args[2])
        self.assertEqual(payload["labels"], [])
        self.assertEqual(len(payload["active_controls"]), 30)
        self.assertEqual(payload["open_windows"], ["Testing"])
        self.assertNotIn("evidence", payload)
        self.assertNotIn("history", payload)

    def test_done_paused_on_late_steering_during_verification(self):
        self.plan.side_effect = [self.done, self.click, self.done]
        calls = {"n": 0}
        def fake_verify(*args, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                j.steer_active_goal("Also click Model")
            return {"verified": True, "proof": "Complete", "remaining_steps": []}
        self.verifier.side_effect = fake_verify
        res, _ = j.execute_goal_loop("switch model")
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.inputs), 1)
        self.assertIn("Also click Model", self.plan.call_args_list[1].args[0])

    def test_repeated_remaining_steps_returns_incomplete_summary(self):
        self.plan.return_value = self.done
        self.verifier.return_value = {"verified": False, "proof": "", "remaining_steps": ["Click Send button"]}
        res, _ = j.execute_goal_loop("send draft message", max_steps=6)
        self.assertFalse(res["ok"])
        self.assertEqual(res["remaining_steps"], ["Click Send button"])
        self.assertIn("Click Send button", res["summary"])

if __name__ == "__main__":
    unittest.main()
