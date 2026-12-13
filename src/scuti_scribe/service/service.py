"""Upload, transcribe and cache: per-request orchestration around the Scribe package."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from scuti_scribe import CleanupOptions, Scribe
from scuti_scribe.errors import AudioRejected, EngineFailed, ScribeError

from .backend import ScribeSelection
from .config import Settings
from .contract import SegmentOut, TranscribeResult
from .errors import FileNotFound, IdentityRequired, QuotaExceeded
from .store import AudioStore, StoredAudio


class ScribeService:
    def __init__(
        self,
        settings: Settings,
        selection: ScribeSelection,
        store: AudioStore,
    ) -> None:
        self._settings = settings
        self._selection = selection
        self._store = store
        self._slots = asyncio.Semaphore(settings.concurrency)
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._inflight: set[asyncio.Task] = set()
        self._live = 0
        self._partials = 0
        self._reservations: dict[object, tuple[str, int]] = {}
        self._quota_lock = asyncio.Lock()

    # ------------------------------------------------------------------ capacity

    def acquire_live(self) -> bool:
        if self._live >= self._settings.stream_capacity:
            return False
        self._live += 1
        return True

    def release_live(self) -> None:
        self._live -= 1

    def acquire_partial(self) -> bool:
        if self._partials >= self._settings.stream_capacity:
            return False
        self._partials += 1
        return True

    def release_partial(self) -> None:
        self._partials -= 1

    # ------------------------------------------------------------------ transient quota

    async def reserve(self, key: object, owner: str, size: int) -> None:
        async with self._quota_lock:
            total = size + sum(n for k, (who, n) in self._reservations.items() if k is not key and who == owner)
            await asyncio.to_thread(self._store.check_quota, owner, total)
            self._reservations[key] = (owner, size)

    def unreserve(self, key: object) -> None:
        self._reservations.pop(key, None)

    def _gate(self, voice_gate: bool | None) -> bool:
        """The caller's choice, else the service setting."""
        return self._settings.voice_gate if voice_gate is None else voice_gate

    # ------------------------------------------------------------------ decode + transcribe

    async def _decode_path(self, path: Path) -> bytes:
        scribe, _, _ = await self._selection.current()
        return await scribe.decode(path)

    async def _decode_bytes(self, data: bytes) -> bytes:
        staging = self._settings.staging_dir
        await asyncio.to_thread(staging.mkdir, parents=True, exist_ok=True)

        def write() -> Path:
            handle = tempfile.NamedTemporaryFile(dir=staging, delete=False)
            with handle:
                handle.write(data)
            return Path(handle.name)

        path = await asyncio.to_thread(write)
        try:
            return await self._decode_path(path)
        finally:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    async def _run(
        self,
        owner: str,
        stored: StoredAudio,
        voice_gate: bool | None,
        model: str | None,
    ) -> tuple[dict, bool]:
        scribe, _, _ = await self._selection.current(voice_gate=voice_gate, model=model)
        name = await scribe.identity(self._gate(voice_gate))
        cache_key = f"{name}:{model or 'whisper'}" if name else None

        transcript = None
        cached = False
        if cache_key is not None:
            saved = await asyncio.to_thread(self._store.get_transcript, owner, stored.file_id, cache_key)
            if saved is not None:
                transcript = saved
                cached = True

        if transcript is None:
            pcm = await self._decode_path(stored.path)
            transcript = await self._infer(scribe, pcm, voice_gate, model)
            if cache_key is not None:
                await asyncio.to_thread(self._store.put_transcript, owner, stored.file_id, cache_key, transcript)

        return transcript, cached

    async def _infer(self, scribe: Scribe, pcm: bytes, voice_gate: bool | None, model: str | None) -> dict:
        started = False

        async def run() -> dict:
            nonlocal started
            async with self._slots:
                started = True
                transcript = await scribe.transcribe_pcm(pcm, language=None, voice_gate=self._gate(voice_gate))
                return transcript

        task = asyncio.create_task(run())
        self._inflight.add(task)

        def completed(done: asyncio.Task) -> None:
            self._inflight.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(completed)
        try:
            transcript = await asyncio.wait_for(asyncio.shield(task), self._settings.timeout_s)
        except TimeoutError as error:
            if not started:
                task.cancel()
            raise EngineFailed(f"Speech model {model} timed out." if model else "Transcription took too long. Try a shorter file.") from error
        except asyncio.CancelledError:
            if not started:
                task.cancel()
            raise
        except EngineFailed:
            raise
        except Exception:
            raise EngineFailed(f"Speech model {model} failed. Try again." if model else "Transcription failed. Try again.") from None

        return {
            "text": transcript.text,
            "language": transcript.language,
            "model": transcript.model or "whisper",
            "segments": [
                {"start_s": s.start_s, "end_s": s.end_s, "text": s.text}
                for s in transcript.segments
            ],
        }

    # ------------------------------------------------------------------ public API

    async def infer(self, pcm: bytes, voice_gate: bool | None = None, model: str | None = None) -> dict:
        scribe, _, _ = await self._selection.current(voice_gate=voice_gate, model=model)
        return await self._infer(scribe, pcm, voice_gate, model)

    async def live(self, voice_gate: bool | None, window_seconds: float):
        """A dictation session on the current speech model; it shares that Scribe's inference slot."""
        scribe, _, _ = await self._selection.current()
        return scribe.live(window_seconds=window_seconds, voice_gate=self._gate(voice_gate))

    async def partial(self, owner: str, data: bytes, voice_gate: bool | None = None,
                      model: str | None = None) -> tuple[str, float, str]:
        key = object()
        try:
            await self.reserve(key, owner, len(data))
            pcm = await self._decode_bytes(data)
            await self.reserve(key, owner, max(len(data), len(pcm)))
            duration = len(pcm) / 32000  # PCM_BYTES_PER_SECOND
            if duration > min(150, self._settings.max_seconds):
                raise AudioRejected("That audio is too long.")
            scribe, _, _ = await self._selection.current(voice_gate=voice_gate, model=model)
            transcript = await self._infer(scribe, pcm, voice_gate, model)
            return transcript["text"], duration, transcript["model"]
        finally:
            self.unreserve(key)

    async def upload(self, owner: str, filename: str, data: bytes) -> tuple[StoredAudio, float]:
        if not owner:
            raise IdentityRequired("Scribe needs to know who is asking.")
        duration = len(await self._decode_bytes(data)) / 32000
        if duration > self._settings.max_seconds:
            raise AudioRejected(f"That audio is longer than {self._settings.max_seconds} seconds.")
        file_id = AudioStore.file_id(owner, data)
        async with self._quota_lock:
            reserved = sum(n for who, n in self._reservations.values() if who == owner)
            await asyncio.to_thread(self._store.check_quota, owner, reserved + len(data))
            stored = await asyncio.to_thread(self._store.put, owner, file_id, data, filename, duration)
        return stored, self._store.expires_at(stored)

    async def transcribe(
        self,
        owner: str,
        file_id: str,
        timestamps: bool,
        cleanup: CleanupOptions | None = None,
        voice_gate: bool | None = None,
        model: str | None = None,
    ) -> TranscribeResult:
        if not owner:
            raise IdentityRequired("Scribe needs to know who is asking.")
        key = (owner, file_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                stored = await asyncio.to_thread(self._store.get, owner, file_id)
                if stored is None:
                    raise FileNotFound("That audio file expired or does not exist. Attach it again.")
                payload, cached = await self._run(owner, stored, voice_gate, model)
        finally:
            if not lock.locked() and not getattr(lock, "_waiters", None):
                self._locks.pop(key, None)

        text = payload["text"]
        note = ""
        gate_on = False
        if self._gate(voice_gate):
            scribe, _, _ = await self._selection.current(model=model)
            gate_on = bool(getattr(getattr(scribe, "_voice_gate", None), "active", False))
            if not gate_on and voice_gate:
                note += " Voice gate skipped: no voice is set up on this service."

        if cleanup is not None:
            scribe, _, _ = await self._selection.current(voice_gate=voice_gate, model=model)
            cleaned, clean_note = await scribe.clean(text, cleanup)
            if clean_note:
                note = clean_note
            else:
                text = cleaned

        segments = [SegmentOut(**s) for s in payload["segments"]] if timestamps else None
        return TranscribeResult(
            text=text,
            duration_s=stored.duration_s,
            language=payload["language"],
            segments=segments,
            cached=cached,
            model=payload.get("model", "whisper"),
            cleaned=cleanup is not None and "Cleanup" not in note,
            voice_gate=gate_on,
            message=f"Transcribed {stored.duration_s:.0f} s of audio ({len(text.split())} words).{note}",
        )
