import unittest
from unittest.mock import Mock

import overlay as ui


class CloudControls(unittest.TestCase):
    def test_audio_buttons(self):
        panel = ui.Overlay.__new__(ui.Overlay)
        panel.anim = 0
        panel.draw = Mock()
        for layout in ("center", "left", "right"):
            panel.layout = layout
            panel.session = Mock(state="Listening")
            panel.mic_muted = panel.muted = False
            pos = ui._layout_coords(layout)
            panel.anim = 0
            hidden = ui.render_frame(ui.EXPANDED_WIDTH, "Listening", True, progress=0, layout=layout)
            for x in (pos["mic_x"], pos["speaker_x"]):
                self.assertEqual(hidden.getpixel((x, ui.CONTROL_Y))[3], 0)
                self.assertIsNone(panel._hit_zone(x, ui.CONTROL_Y))
            self.assertEqual(panel._hit_zone(pos["icon_cx"] + ui.STOP_OFFSET, ui.CONTROL_Y), "stop")
            panel.anim = 1
            frame = ui.render_frame(ui.EXPANDED_WIDTH, "Listening", True, progress=1, layout=layout)
            for kind in ("mic", "speaker"):
                x = pos[kind + "_x"]
                self.assertEqual(frame.getpixel((x, ui.CONTROL_Y))[3], 255)
                self.assertEqual(panel._hit_zone(x, ui.CONTROL_Y), kind)
                panel._activate_zone(kind)
            panel.session.set_mic_muted.assert_called_once_with(True)
            panel.session.set_muted.assert_called_once_with(True)
            self.assertEqual(panel._hit_zone(pos["icon_cx"] + ui.STOP_OFFSET, 137), "stop")
            panel._activate_zone("stop")
            panel.session.stop.set.assert_called_once()

    def test_idle_has_no_status_pill(self):
        frame = ui.render_frame(ui.EXPANDED_WIDTH, "", True, progress=1)
        self.assertIsNone(frame.crop((frame.width//2-2, 130, frame.width//2+2, frame.height)).getbbox())

    def test_type_button_and_input_bar_and_queue(self):
        import tkinter as tk
        import desktop_jarvis as dj
        import jarvis_input as jin
        import jarvis_menu as jm

        # Clicking the 'Talk or type' pill text area activates inline typing; white circle sends when non-empty.
        panel = ui.Overlay.__new__(ui.Overlay)
        panel.layout = "center"
        panel.session = Mock(state="Listening")
        panel.anim = 1
        panel.draw = Mock()
        panel._toggle_input_bar = Mock()
        pos = ui._layout_coords("center", active=True)
        frame = ui.render_frame(ui.EXPANDED_WIDTH, "Listening", True, progress=1, wave_idx=0)
        self.assertEqual(frame.getpixel((pos["icon_cx"], ui.CONTROL_Y))[3], 255)
        self.assertEqual(panel._hit_zone(pos["icon_cx"] - 40, ui.CONTROL_Y), "type")
        panel._activate_zone("type")
        panel._toggle_input_bar.assert_called_once()

        # Render typing send-mode pill cleanly.
        frame_send = ui.render_frame(ui.EXPANDED_WIDTH, "Listening", True, progress=1, typing_open=True, typing_has_text=True)
        self.assertEqual(frame_send.getpixel((pos["icon_cx"] + ui.STOP_OFFSET, ui.CONTROL_Y))[3], 255)

        # Context menu renders keyboard icon cleanly.
        m_img = jm.render_context_menu([{"label": "Type Command...", "icon": "keyboard"}], hover_idx=0, status_text="Listening")
        self.assertGreater(m_img.width, 100)

        # User text queue round-trip + Session.send_text().
        dj.clear_pending_user_text()
        sess = ui.Session(live=True, muted=False, mic_muted=True)
        self.assertTrue(sess.send_text("  Open   Notepad  "))
        self.assertEqual(sess.state, "Working")
        self.assertEqual(dj._drain_user_text(), ["Open Notepad"])
        self.assertFalse(sess.send_text("   "))

        # InlinePillInput open/change/submit/history/close lifecycle.
        root = tk.Tk()
        root.withdraw()
        got = []
        closed = []
        changes = []
        try:
            bar = jin.InlinePillInput(
                root, on_submit=got.append, on_close=lambda: closed.append(True), on_change=changes.append,
            )
            bar.open(500, 200, 154, 28)
            self.assertTrue(bar.is_open())
            bar._clear_placeholder()
            bar._entry.insert(0, "Play music")
            bar._notify_change()
            self.assertTrue(bar.has_text())
            bar.submit()
            self.assertFalse(bar.has_text())
            bar._clear_placeholder()
            bar._entry.insert(0, "Mute speaker")
            bar.submit()
            bar._history_step(-1)
            self.assertEqual(bar._raw_text(), "Mute speaker")
            bar._history_step(-1)
            self.assertEqual(bar._raw_text(), "Play music")
            bar.close()
            self.assertFalse(bar.is_open())
        finally:
            root.destroy()
        self.assertEqual(got, ["Play music", "Mute speaker"])
        self.assertEqual(closed, [True])
        self.assertIn(True, changes)
        self.assertIn(False, changes)

    def test_action_ring_queue(self):
        import jarvis_action_ring as ar

        ar.drain_click_rings()
        ar.queue_click_ring(320, 240, "#38bdf8")
        ev = ar.drain_click_rings()
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0][:3], (320, 240, "#38bdf8"))
        # Render ring frame cleanly
        img = ar._render_ring_frame(4, "#38bdf8")
        self.assertEqual(img.size, (ar._RING_SIZE, ar._RING_SIZE))
        self.assertIsNotNone(img.getbbox())
