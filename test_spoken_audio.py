"""Offline speech regression. No microphone, speaker, network or desktop actions."""
import base64
import subprocess
import sys
import unittest

import desktop_jarvis as jarvis
from jarvis_speech import MODEL, Recognizer


@unittest.skipUnless(sys.platform == "win32" and MODEL.is_dir(), "Requires Windows and local speech model")
class OfflineSpeech(unittest.TestCase):
    def test_paint_is_identified_while_audio_is_still_coming_in(self):
        # Generate PCM in memory with Windows' built-in speech synthesizer.
        script = """
        $ErrorActionPreference = 'Stop'
        Add-Type -AssemblyName System.Speech
        $voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $audio = New-Object System.IO.MemoryStream
        $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,
            [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
            [System.Speech.AudioFormat.AudioChannel]::Mono)
        $voice.SetOutputToAudioStream($audio, $format)
        $voice.Speak('Open Paint and search for something about space and astronomy')
        $voice.SetOutputToNull()
        [Convert]::ToBase64String($audio.ToArray())
        $voice.Dispose()
        """
        output = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive",
                                          "-Command", script], timeout=15)
        decoder = Recognizer()
        pcm = base64.b64decode(output)
        chunk_size = jarvis.BLOCK_SIZE * 2
        for start in range(0, len(pcm), chunk_size):
            partial = decoder.feed(pcm[start:start + chunk_size])
            if partial and jarvis._early_app([partial]) == "paint":
                self.assertLess(start + chunk_size, len(pcm) - 2 * jarvis.INPUT_RATE)
                return
        self.fail("No actionable Paint prefix during the command")
