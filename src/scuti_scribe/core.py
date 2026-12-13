"""The Scribe: transcribe audio through one connector, optionally clean it."""

from __future__ import annotations

import asyncio

from .audio import decode
from .cleanup import CleanupOptions, CleanupConnector, OllamaCleanup
from .connectors import SpeechConnector, WhisperConnector
from .errors import AudioRejected, EngineFailed
from .live import LiveSession
from .models import Segment, Transcript
from .voicegate import VoiceGate


class Scribe:
    """Speech to text on one connector, with optional cleanup and a main-voice gate.

    Defaults: the built-in Whisper model (base.en int8) in ``models_dir`` and
    :class:`OllamaCleanup` for cleanup. Model libraries are optional extras;
    :mod:`scuti_scribe` imports with neither installed.
    """

    def __init__(
        self,
        connector: SpeechConnector | None = None,
        *,
        models_dir: str = "models",
        cleanup: CleanupConnector | None = None,
        ffmpeg: str = "ffmpeg",
        max_seconds: float = 150,
        timeout_s: float = 110,
        max_concurrent: int = 1,
        voice_gate: VoiceGate | None = None,
    ) -> None:
        self._connector = connector if connector is not None else WhisperConnector(models_dir)
        self._cleanup = cleanup if cleanup is not None else OllamaCleanup()
        self._ffmpeg = ffmpeg
        self._max_seconds = max_seconds
        self._timeout_s = timeout_s
        self._slots = asyncio.Semaphore(max_concurrent)
        self._voice_gate = voice_gate

    async def decode(self, source) -> bytes:
        """Decode *source* (a path or raw audio bytes) to 16 kHz mono s16le PCM."""
        return await decode(source, ffmpeg=self._ffmpeg, max_seconds=self._max_seconds, timeout_s=self._timeout_s)

    async def transcribe_pcm(self, pcm: bytes, *, language: str | None = None,
                             voice_gate: bool | None = None) -> Transcript:
        """Transcribe *pcm* (16 kHz mono s16le) through the connector."""
        gate = self._voice_gate if voice_gate is None else (self._voice_gate if voice_gate else None)
        if gate is not None:
            try:
                pcm = await asyncio.to_thread(gate, pcm)
            except Exception:
                pass
        async with self._slots:
            return await self._connector.transcribe(pcm, language=language)

    async def transcribe(self, source, *, language: str | None = None,
                         voice_gate: bool | None = None) -> Transcript:
        """Decode *source* (a path or raw audio bytes) and transcribe it."""
        pcm = await self.decode(source)
        return await self.transcribe_pcm(pcm, language=language, voice_gate=voice_gate)

    async def clean(self, text: str, options: CleanupOptions = CleanupOptions()) -> tuple[str, str | None]:
        """Clean *text* with *options*.

        Returns ``(text, note)``: the cleaned text on success, otherwise the raw text
        with a note explaining why cleanup was skipped or failed. Never raises.
        """
        try:
            if not await self._cleanup.ready():
                return text, "Cleanup skipped: no cleanup service is connected."
            cleaned = await self._cleanup.clean(text, options)
            return cleaned, None
        except Exception:
            return text, "Cleanup failed, so this is the raw transcript."

    async def identity(self, voice_gate: bool | None = None) -> str | None:
        """Who is transcribing: the connector and model, plus the voice gate tag when active."""
        name = await self._connector.identity()
        gate = self._voice_gate if voice_gate is None else (self._voice_gate if voice_gate else None)
        if gate is not None and gate.active:
            tag = gate.tag
            return f"{name}+{tag}" if name and tag else name
        return name

    async def ready(self) -> bool:
        """Whether this Scribe can transcribe right now. Never raises."""
        try:
            return await self._connector.ready()
        except Exception:
            return False

    async def download(self) -> None:
        """Pull the built-in model weights; EngineFailed when there is nothing to pull."""
        pull = getattr(self._connector, "download", None)
        if pull is None:
            raise EngineFailed("This connection has nothing to download.")
        await pull()

    def live(
        self,
        *,
        language: str | None = None,
        window_seconds: float = 30,
        voice_gate: bool | None = None,
    ) -> LiveSession:
        """Open a live dictation session on this connector."""
        gate: VoiceGate | None = None
        if voice_gate is False:
            gate = None
        elif self._voice_gate is not None:
            gate = self._voice_gate
        return LiveSession(
            self._connector,
            language=language,
            window_seconds=window_seconds,
            max_seconds=self._max_seconds,
            voice_gate=gate,
            slots=self._slots,
        )
