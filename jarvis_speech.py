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


OFFLINE_COMMAND_WORDS = frozenset(COMMAND_GRAMMAR) | frozenset({
    "a", "all", "an", "app", "application", "audio", "battery", "bluetooth", "brightness",
    "close", "code", "cpu", "crop", "current", "dark", "date", "decrease", "document",
    "documents", "downloads", "driving", "duck", "eight", "eighty", "exit", "fifty",
    "file", "files", "find", "first", "five", "focus", "forget", "forty", "four",
    "fourth", "from", "full", "get", "higher", "hundred", "image", "in", "increase",
    "infosys", "is", "it", "jarvis", "launch", "licence", "license", "light", "list",
    "locate", "lock", "lower", "max", "me", "memories", "memory", "min", "mode",
    "more", "music", "mute", "my", "next", "nine", "ninety", "notepad", "notes", "off",
    "on", "one", "open", "organize", "other", "others", "owes", "pan", "pause", "pc",
    "pdf", "photo", "photos", "picture", "play", "popup", "power", "previous", "quit",
    "ram", "recall", "remember", "remove", "resume", "save", "screen", "screenshot",
    "second", "seven", "seventy", "show", "shut", "six", "sixty", "snip", "song",
    "sound", "spotify", "start", "status", "stop", "switch", "take", "ten", "that",
    "the", "third", "thirty", "three", "time", "to", "today", "toggle", "track",
    "turn", "twenty", "two", "unmute", "up", "usage", "video", "volume", "what",
    "when", "who", "wifi", "window", "zero", "card", "aadhaar", "book", "clean",
})


def _build_offline_grammar(model, extra_words=()) -> list[str]:
    import re as _re_g

    raw_words: set[str] = {w for w in OFFLINE_COMMAND_WORDS if w != "[unk]"}
    for phrase in extra_words or ():
        for tok in _re_g.findall(r"[a-z]{2,}", str(phrase or "").lower()):
            raw_words.add(tok)
    find = getattr(model, "vosk_model_find_word", None)
    if callable(find):
        kept = sorted(w for w in raw_words if find(w) != -1)
    else:
        kept = sorted(raw_words)
    if len(kept) > 900:
        priority = sorted(w for w in OFFLINE_COMMAND_WORDS if w != "[unk]" and w in kept)
        rest = [w for w in kept if w not in OFFLINE_COMMAND_WORDS]
        kept = priority + rest[: max(0, 900 - len(priority))]
    kept.append("[unk]")
    return kept


def _clean_vosk_text(raw: str) -> str:
    tokens = [t for t in str(raw or "").split() if t.lower() != "[unk]"]
    return " ".join(tokens).strip()


class OfflineVoskRecognizer:
    """Constrained dynamic-grammar offline English/Indian-English recognizer using the bundled Vosk model."""

    def __init__(self, sample_rate: int = 16000, extra_words=()):
        if not getattr(sys, "frozen", False) and str(DEPS) not in sys.path:
            sys.path.append(str(DEPS))
        import vosk

        vosk.SetLogLevel(-1)
        model_dir = MODEL_IN if MODEL_IN.is_dir() else MODEL_US
        if not model_dir.is_dir():
            raise FileNotFoundError(f"Vosk model directory not found: {model_dir}")
        self.model_name = model_dir.name
        self.model = vosk.Model(str(model_dir))
        grammar = _build_offline_grammar(self.model, extra_words=extra_words)
        self.grammar_size = len(grammar)
        try:
            self.engine = vosk.KaldiRecognizer(self.model, int(sample_rate), json.dumps(grammar))
        except Exception:
            self.engine = vosk.KaldiRecognizer(self.model, int(sample_rate))

    def feed(self, pcm: bytes | None) -> str | None:
        if pcm is None:
            self.engine.Reset()
            return None
        if not pcm:
            return None
        if self.engine.AcceptWaveform(pcm):
            txt = _clean_vosk_text(json.loads(self.engine.Result()).get("text") or "")
            return txt if len(txt) >= 2 else None
        return None

    def flush(self) -> str | None:
        txt = _clean_vosk_text(json.loads(self.engine.FinalResult()).get("text") or "")
        return txt if len(txt) >= 2 else None


class OfflineVoskBridge:
    """Background daemon bridge matching OfflineVoiceBridge's start()/feed_pcm()/stop() interface."""

    _NOISE = frozenset({
        "the", "a", "an", "uh", "um", "hmm", "hm", "ah", "eh", "oh", "huh",
        "open", "close", "find", "locate", "focus", "mute", "unmute", "my", "to", "in",
    })

    def __init__(self, *, on_command, sample_rate: int = 16000, extra_words_fn=None):
        import queue as _q
        import threading as _th

        self._on_command = on_command
        self._sample_rate = int(sample_rate)
        self._extra_words_fn = extra_words_fn
        self._pcm_q = _q.Queue(maxsize=220)
        self._stop_evt = _th.Event()
        self._thread = None
        self._last_cmd = ("", 0.0)
        self.backend = "none"
        self.model_name = ""

    def start(self) -> bool:
        import threading as _th

        if self._thread is not None:
            return False
        if not getattr(sys, "frozen", False) and str(DEPS) not in sys.path:
            sys.path.append(str(DEPS))
        model_dir = MODEL_IN if MODEL_IN.is_dir() else MODEL_US
        if not model_dir.is_dir():
            return False
        try:
            import vosk  # noqa: F401
        except Exception:
            return False
        self._stop_evt.clear()
        self.model_name = model_dir.name
        self.backend = "vosk"
        self._thread = _th.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        return True

    def feed_pcm(self, chunk: bytes) -> None:
        import queue as _q

        if self._stop_evt.is_set() or self.backend != "vosk" or not chunk:
            return
        try:
            self._pcm_q.put_nowait(chunk)
        except _q.Full:
            pass

    def _emit(self, raw_txt: str) -> None:
        import time as _t

        txt = _clean_vosk_text(raw_txt)
        low = txt.lower()
        if len(txt) < 2 or low in self._NOISE:
            return
        now = _t.monotonic()
        if self._last_cmd[0] == low and (now - self._last_cmd[1]) < 1.2:
            return
        self._last_cmd = (low, now)
        try:
            self._on_command(txt)
        except Exception:
            pass

    def _run_loop(self) -> None:
        import queue as _q

        extra: list[str] = []
        if callable(self._extra_words_fn):
            try:
                extra = list(self._extra_words_fn() or [])
            except Exception:
                extra = []
        try:
            rec = OfflineVoskRecognizer(sample_rate=self._sample_rate, extra_words=extra)
            self.model_name = rec.model_name
            print(f"[OFFLINE VOICE] Vosk ready ({rec.model_name}, grammar={rec.grammar_size} words).", flush=True)
        except Exception as exc:
            print(f"[OFFLINE VOICE] Vosk init failed: {exc}", flush=True)
            self.backend = "none"
            return
        while not self._stop_evt.is_set():
            try:
                item = self._pcm_q.get(timeout=0.15)
            except _q.Empty:
                continue
            if item is None:
                break
            try:
                txt = rec.feed(item)
            except Exception:
                continue
            if txt:
                self._emit(txt)
        try:
            tail = rec.flush()
            if tail and not self._stop_evt.is_set():
                self._emit(tail)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop_evt.set()
        self.backend = "none"
        try:
            self._pcm_q.put_nowait(None)
        except Exception:
            pass
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=1.5)
