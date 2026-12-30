"""Offline, partial English speech recognition. The main model handles full commands."""
import asyncio
import json
import sys
from pathlib import Path

DEPS = Path(__file__).resolve().parent / ".jarvis_deps"
MODEL_IN = DEPS / "vosk-model-small-en-in-0.4"
MODEL_US = DEPS / "vosk-model-small-en-us-0.15"
MODEL = MODEL_IN if MODEL_IN.is_dir() else MODEL_US


COMMAND_GRAMMAR = sorted({
    "open", "launch", "switch", "go", "to", "hey", "jarvis", "please", "can", "could", "would", "you",
    "and", "then", "search", "type", "find", "look", "up", "send", "write", "for", "in", "on",
    "no", "wait", "instead", "actually", "don't", "dont", "not",
    "volume", "down", "increase", "decrease", "raise", "lower", "louder", "quieter", "turn",
    "scroll", "back", "previous", "page", "reopen", "closed",
    "settings", "history", "extensions", "downloads", "bookmarks", "tab", "tabs", "menu", "window", "properties",
    "chrome", "google", "edge", "microsoft", "brave", "firefox", "mozilla", "coc", "browser",
    "whatsapp", "what's", "what", "app", "notepad", "note", "pad", "paint", "calculator", "calc",
    "spotify", "spot", "if", "i", "discord", "telegram", "slack", "teams", "zoom", "vlc",
    "explorer", "file", "files", "task", "manager", "vscode", "vs", "code", "visual", "studio",
    "netflix", "net", "flix", "flicks", "prime", "video", "chatgpt", "chat", "gpt", "g", "p", "t",
    "notion", "obsidian", "postman",
    "word", "excel", "power", "point", "powerpoint", "powershell", "cmd", "command", "prompt", "terminal", "windows",
    "youtube", "tube", "instagram", "insta", "gram", "gmail", "mail", "github", "git", "hub",
    "swiggy", "zomato", "blinkit", "amazon", "flipkart", "flip", "cart", "kart", "bookmyshow", "book", "my", "show",
    "linkedin", "linked", "hotstar", "hot", "star", "jiohotstar", "irctc", "stockify", "paperbull",
    "azure", "portal", "web", "[unk]",
})


def _active_grammar(model) -> list[str]:
    find = getattr(model, "vosk_model_find_word", None)
    if not callable(find):
        return COMMAND_GRAMMAR
    filtered = [w for w in COMMAND_GRAMMAR if w == "[unk]" or find(w) != -1]
    return filtered if len(filtered) > 10 else COMMAND_GRAMMAR


class Recognizer:
    def __init__(self):
        if not getattr(sys, "frozen", False) and str(DEPS) not in sys.path:
            sys.path.append(str(DEPS))
        import vosk
        vosk.SetLogLevel(-1)
        model_dir = MODEL_IN if MODEL_IN.is_dir() else MODEL_US
        self.model_name = model_dir.name
        self.model = vosk.Model(str(model_dir))
        try:
            grammar = _active_grammar(self.model)
            self.engine = vosk.KaldiRecognizer(self.model, 16000, json.dumps(grammar))
        except Exception:
            self.engine = vosk.KaldiRecognizer(self.model, 16000)
        self.last = ""

    def feed(self, pcm):
        if pcm is None:
            self.engine.Reset()
            self.last = ""
        elif self.engine.AcceptWaveform(pcm):
            # The utterance has ended. Leave final recognition to Gemini.
            self.engine.Result()
            self.last = ""
        else:
            text = json.loads(self.engine.PartialResult()).get("partial", "")
            if text and text != self.last:
                self.last = text
                return text


class LocalSpeech:
    """A bounded, independent copy of mic audio. Never block uploads on decoding."""
    def __init__(self):
        self.queue = asyncio.Queue(maxsize=96)
        self.generation = 0
        self.enabled = True
        self.ready = True
        self.paused = False
        self._last_overflow_log = 0.0

    def push(self, chunk, paused):
        if not self.enabled or not self.ready or (paused and self.paused):
            return
        full = self.queue.full()
        self.paused = paused
        if paused or full:
            if full and not paused:
                import time as _t
                now = _t.monotonic()
                if now - self._last_overflow_log >= 5.0:
                    self._last_overflow_log = now
                    print("[EARLY] local queue overflow; reset", flush=True)
            self.generation += 1
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(None)
        if not paused:
            self.queue.put_nowait(chunk)

    async def listen(self, on_partial):
        try:
            decoder = await asyncio.to_thread(Recognizer)
            self.ready = True
            while not self.queue.empty() and self.queue.qsize() > 16:
                self.queue.get_nowait()
            print(f"[EARLY] Local English recognition ready ({decoder.model_name})", flush=True)
            while True:
                chunk = await self.queue.get()
                generation = self.generation
                text = await asyncio.to_thread(decoder.feed, chunk)
                if text and generation == self.generation and not self.paused:
                    on_partial(text)
        except Exception as exc:
            self.enabled = False
            self.ready = False
            print(f"[EARLY] Using remote transcription only: {exc}", flush=True)
            # This task is part of a FIRST_COMPLETED session. Keep it alive.
            await asyncio.Event().wait()
