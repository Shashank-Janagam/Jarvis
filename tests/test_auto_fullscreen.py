"""Unit tests for auto-fullscreen on video play."""

from __future__ import annotations

import types
import unittest
from unittest import mock

import desktop_jarvis as dj
import jarvis_tools as jt


class AutoFullscreenTests(unittest.TestCase):
    def _fake_dj(self, *, title: str, already_fs: bool = False, mode: str = "drive", url: str = "https://www.youtube.com/watch?v=abc"):
        pressed = []
        return pressed, types.SimpleNamespace(
            _VIDEO_SITE_HINTS=dj._VIDEO_SITE_HINTS,
            _active_window_title=lambda: title,
            _is_browser_fullscreen=lambda scope="active": already_fs,
            modes_mod=types.SimpleNamespace(get_mode=lambda: mode),
            cdp=types.SimpleNamespace(is_connected=lambda timeout=0.08: True, snapshot=lambda: {"url": url}),
            pyautogui=types.SimpleNamespace(
                press=lambda k: pressed.append(k),
                size=lambda: (1920, 1080),
                getActiveWindow=lambda: types.SimpleNamespace(width=1200, height=700),
            ),
        )

    def test_youtube_windowed_enters_fullscreen(self):
        pressed, fake = self._fake_dj(title="Inception Trailer - YouTube - Google Chrome")
        self.assertTrue(jt._auto_fullscreen_video_if_needed(fake))
        self.assertEqual(pressed, ["f"])

    def test_skips_when_already_fullscreen(self):
        pressed, fake = self._fake_dj(title="Inception Trailer - YouTube - Google Chrome", already_fs=True)
        self.assertFalse(jt._auto_fullscreen_video_if_needed(fake))
        self.assertEqual(pressed, [])

    def test_skips_spotify_reels_shorts_and_background_mode(self):
        for title, mode, url in (
            ("Spotify", "drive", ""),
            ("Instagram - Google Chrome", "drive", "https://www.instagram.com/reels/123/"),
            ("YouTube Shorts - Google Chrome", "drive", "https://www.youtube.com/shorts/xyz"),
            ("YouTube - Google Chrome", "drive", "https://www.youtube.com/shorts/xyz"),
            ("Netflix - Google Chrome", "background", "https://www.netflix.com/watch/1"),
        ):
            pressed, fake = self._fake_dj(title=title, mode=mode, url=url)
            self.assertFalse(jt._auto_fullscreen_video_if_needed(fake), (title, mode, url))
            self.assertEqual(pressed, [])

    def test_youtube_control_play_auto_fullscreens_once_and_pause_does_not(self):
        with mock.patch.object(dj, "_active_window_title", return_value="Interstellar - YouTube - Google Chrome"), \
             mock.patch.object(dj, "_dispatch_tool", side_effect=lambda *a, **kw: ({"ok": True}, None)), \
             mock.patch.object(jt, "_auto_fullscreen_video_if_needed", return_value=True) as m_fs:
            r_play, _ = dj._youtube_control("play")
            self.assertTrue(r_play.get("auto_fullscreen"))
            m_fs.assert_called_once()

            m_fs.reset_mock()
            r_pause, _ = dj._youtube_control("pause")
            self.assertNotIn("auto_fullscreen", r_pause)
            m_fs.assert_not_called()

    def test_youtube_control_skips_duplicate_when_hotkey_already_fullscreend(self):
        with mock.patch.object(dj, "_active_window_title", return_value="Interstellar - YouTube - Google Chrome"), \
             mock.patch.object(dj, "_dispatch_tool", return_value=({"ok": True, "auto_fullscreen": True}, None)), \
             mock.patch.object(jt, "_auto_fullscreen_video_if_needed", return_value=True) as m_fs:
            r_play, _ = dj._youtube_control("play")
            self.assertTrue(r_play.get("auto_fullscreen"))
            m_fs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
