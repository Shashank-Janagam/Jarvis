"""Speech recognition hook (Vosk offline/early engine removed — Gemini Live handles speech)."""
import asyncio


class Recognizer:
    """Stub kept for interface compatibility; Vosk has been removed."""

    def __init__(self):
        raise RuntimeError("Local Vosk speech recognition has been removed.")

    def feed(self, pcm):
        return None


_DEFAULT_RECOGNIZER = Recognizer


class LocalSpeech:
    """Lightweight no-op mic hook (stays idle unless Recognizer is explicitly injected)."""

    def __init__(self):
        self.queue = asyncio.Queue(maxsize=96)
        self.generation = 0
        self.enabled = True
        self.ready = True
        self.paused = False

    def push(self, chunk, paused):
        if not self.enabled or not self.ready or (paused and self.paused):
            return
        full = self.queue.full()
        self.paused = paused
        if paused or full:
            self.generation += 1
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(None)
        if not paused:
            self.queue.put_nowait(chunk)

    async def listen(self, on_partial):
        if Recognizer is _DEFAULT_RECOGNIZER:
            self.enabled = False
            self.ready = False
            while not self.queue.empty():
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            await asyncio.Event().wait()
            return
        try:
            decoder = await asyncio.to_thread(Recognizer)
            self.ready = True
            while not self.queue.empty() and self.queue.qsize() > 16:
                self.queue.get_nowait()
            while True:
                chunk = await self.queue.get()
                generation = self.generation
                text = await asyncio.to_thread(decoder.feed, chunk)
                if text and generation == self.generation and not self.paused:
                    on_partial(text)
        except Exception:
            self.enabled = False
            self.ready = False
            await asyncio.Event().wait()
