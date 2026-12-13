"""Live dictation state: bounded PCM buffer and word-agreement commits.

Keeps the old LocalAgreement behaviour: commit on matching words with timestamps,
trim the PCM, and error when nothing agrees at the window bound. `append` is safe
while `step` is running (a threading lock guards the shared buffer). Knows nothing
about WebSockets.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import AbstractAsyncContextManager, nullcontext

from .audio import PCM_BYTES_PER_SECOND
from .connectors import SpeechConnector
from .errors import AudioRejected
from .models import Segment, Transcript
from .voicegate import VoiceGate


class LocalAgreement:
    """Bounded agreement state: which trailing words the last pass agreed on."""

    def __init__(self, max_seconds: float = 150, window_seconds: float = 30):
        self.pcm = b""
        self.total_bytes = 0
        self._max_bytes = int(max_seconds * PCM_BYTES_PER_SECOND)
        self._window_bytes = int(window_seconds * PCM_BYTES_PER_SECOND)
        self._previous: list[Segment] = []
        self._committed: list[str] = []

    def append(self, data: bytes) -> None:
        if len(data) % 2:
            raise AudioRejected("PCM frames must contain complete 16-bit samples.")
        if self.total_bytes + len(data) > self._max_bytes:
            raise AudioRejected("That audio is too long.")
        if len(self.pcm) + len(data) > self._window_bytes:
            raise AudioRejected("Speech could not stabilize. Stop and try a shorter dictation.")
        self.total_bytes += len(data)
        self.pcm += data

    def _words(self, result: Transcript) -> list[Segment]:
        # Only genuine word timestamps (or single-word segments) permit trimming.
        if result.words:
            return result.words
        if all(len(s.text.split()) == 1 for s in result.segments):
            return result.segments
        return []

    def update(self, result: Transcript) -> str:
        """Compare trailing words against the previous pass; commit matches and trim PCM.

        Returns the running text (committed words plus the latest transcript text).
        """
        words = self._words(result)
        count = 0
        # The newest word may be cut off mid-word, so it is never committed on this pass.
        for old, new in zip(self._previous, words[:-1]):
            if old.text.casefold().strip() != new.text.casefold().strip():
                break
            count += 1
        text = " ".join([*self._committed, result.text]).strip()
        if count:
            end = min(len(self.pcm), max(0, int(words[count - 1].end_s * PCM_BYTES_PER_SECOND)))
            end -= end % 2
            if end:
                self._committed.extend(w.text for w in words[:count])
                self.pcm = self.pcm[end:]
                shift = end / PCM_BYTES_PER_SECOND
                self._previous = [
                    Segment(w.start_s - shift, w.end_s - shift, w.text) for w in words[count:]
                ]
                return text
        self._previous = words
        return text

    def finish(self, text: str) -> str:
        return " ".join([*self._committed, text]).strip()


class LiveSession:
    """One live dictation pass: append PCM, transcribe in steps, finish when done."""

    def __init__(
        self,
        connector: SpeechConnector,
        *,
        language: str | None = None,
        window_seconds: float = 30,
        max_seconds: float = 150,
        voice_gate: VoiceGate | None = None,
        slots: AbstractAsyncContextManager | None = None,
    ) -> None:
        self._connector = connector
        self._language = language
        self._state = LocalAgreement(max_seconds=max_seconds, window_seconds=window_seconds)
        self._voice_gate = voice_gate
        self._lock = threading.Lock()
        self._closed = False
        self._slots = slots or nullcontext()  # shared with Scribe, so dictation obeys max_concurrent

    async def _transcribe(self, pcm: bytes) -> Transcript:
        if self._voice_gate is not None:
            try:
                pcm = await asyncio.to_thread(self._voice_gate, pcm)
            except Exception:
                pass
        async with self._slots:
            return await self._connector.transcribe(pcm, language=self._language)

    @property
    def seconds(self) -> float:
        with self._lock:
            return len(self._state.pcm) / PCM_BYTES_PER_SECOND

    def append(self, data: bytes) -> None:
        """Add PCM bytes. Raises :class:`AudioRejected` over the max-seconds bound."""
        if self._closed:
            raise AudioRejected("This dictation is already finished.")
        with self._lock:
            self._state.append(data)

    async def step(self) -> str:
        """Transcribe the buffered PCM once and return the agreed partial text."""
        with self._lock:
            pcm = bytes(self._state.pcm)
            if not pcm:
                return self._state.finish("")
        result = await self._transcribe(pcm)
        with self._lock:
            return self._state.update(result)

    async def finish(self) -> str:
        """Transcribe the remaining PCM and return the final text."""
        with self._lock:
            self._closed = True
            pcm = bytes(self._state.pcm)
        if pcm:
            result = await self._transcribe(pcm)
            with self._lock:
                return self._state.finish(result.text)
        with self._lock:
            return self._state.finish("")
