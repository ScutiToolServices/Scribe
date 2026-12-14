"""Resolve the saved speech and cleanup slots without owning any synthesis logic."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from scuti_scribe import (
    AnthropicCleanup, HttpCleanup, HttpConnector, OllamaCleanup, OpenAICleanup, OpenAIConnector, Scribe, VoiceGate,
)
from scuti_tool_common.admin import Backends, ProbeError

from .config import Settings


SPEECH_SLOT = "speech"
CLEANUP_SLOT = "cleanup"
SPEECH_APIS = ("localrouter", "openai")
CLEANUP_APIS = ("localrouter", "openai", "anthropic")
_CLEANERS = {"openai": OpenAICleanup, "anthropic": AnthropicCleanup}
_DEFAULT = ("localrouter", "")
_WHISPER_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")


async def probe_speech(url: str, token: str) -> str:
    """The admin page's Test button for the speech slot: reachable, then identify the active model."""
    try:
        async with asyncio.timeout(5):
            model = await HttpConnector(url, token=token).model()
    except TimeoutError:
        raise ProbeError("Could not reach that address.") from None
    except Exception:
        raise ProbeError("Could not identify the speech model at that address.") from None
    return f"Connected; active speech model: {model}"


async def probe_cleanup(url: str, token: str) -> str:
    """The admin page's Test button for the cleanup slot: reachable, then the model is available."""
    try:
        async with asyncio.timeout(5):
            ready = await HttpCleanup(url, token=token).ready()
    except TimeoutError:
        raise ProbeError("Could not reach that address.") from None
    except Exception:
        raise ProbeError("Could not reach the cleanup service at that address.") from None
    if not ready:
        raise ProbeError("The cleanup service is reachable but its model is not available.")
    return "Connected; cleanup model available."


class ScribeSelection:
    """One Scribe per connector configuration, so the shared inference slot holds across calls.

    A slot with no address saved runs the built-in (Whisper weights in the state folder, Ollama cleanup at the
    default URL); a saved address swaps in the HTTP connector. The voice gate is rebuilt only when the threshold
    or voiceprint files change.
    """

    def __init__(self, settings: Settings, backends: Backends, scribe_factory: Callable[[], Scribe] | None) -> None:
        self._settings = settings
        self._backends = backends
        self._models_dir: Path = settings.state_dir / "models"
        self._injected = scribe_factory() if scribe_factory else None
        self._max_concurrent: int | None = None
        self._current_scribe: tuple[tuple, Scribe] | None = None

    async def initialize(self) -> None:
        # Concurrency is restart-only, like Bard.
        if self._max_concurrent is None:
            self._max_concurrent = await asyncio.to_thread(lambda: self._settings.concurrency)

    def _options(self) -> tuple:
        return (
            self._settings.ffmpeg,
            self._settings.max_seconds,
            self._settings.timeout_s,
            self._max_concurrent or 1,
            self._settings.voice_gate_threshold,
            self._settings.ollama_url,  # a changed setting or voice file needs a new Scribe
            self._voice_stamp(),
        )

    def _voice_stamp(self) -> tuple[int, int]:
        voice_dir = self._settings.voice_dir
        try:
            return ((voice_dir / "speaker.onnx").stat().st_mtime_ns, (voice_dir / "main.npy").stat().st_mtime_ns)
        except OSError:
            return (0, 0)

    def _make_scribe(self, speech_remote, cleanup_remote, options, providers=(_DEFAULT, _DEFAULT)) -> Scribe:
        # Speech: built-in Whisper connector when no address is saved; the HTTP connector when one is.
        (speech_api, speech_model), (cleanup_api, cleanup_model) = providers
        connector = None
        if speech_remote is not None:
            url, token = speech_remote
            connector = (OpenAIConnector(speech_model, token, url, timeout_s=options[2]) if speech_api == "openai"
                         else HttpConnector(url, token=token, timeout_s=options[2]))
        # Cleanup: a service at the saved address; Ollama at the configured URL when there is none.
        if cleanup_remote is not None:
            url, token = cleanup_remote
            cleanup = (_CLEANERS[cleanup_api](cleanup_model, token, url, timeout_s=options[2])
                       if cleanup_api in _CLEANERS else HttpCleanup(url, token=token, timeout_s=options[2]))
        else:
            cleanup = OllamaCleanup(self._settings.ollama_url or "http://127.0.0.1:11434")
        return Scribe(
            connector,
            models_dir=str(self._models_dir / "whisper"),
            cleanup=cleanup,
            ffmpeg=options[0],
            max_seconds=options[1],
            timeout_s=options[2],
            max_concurrent=options[3],
            # VoiceGate adds voice/ itself.
            voice_gate=VoiceGate(self._settings.data_dir, options[4]),
        )

    async def current(self, voice_gate=None, model=None) -> tuple[Scribe, bool, str]:
        """(scribe, is_remote, model_name) for the current slot configuration."""
        await self.initialize()
        if self._injected is not None:
            return self._injected, False, "whisper"
        speech_remote = await self._backends.call(self._backends.get, SPEECH_SLOT)
        cleanup_remote = await self._backends.call(self._backends.get, CLEANUP_SLOT)
        options = await asyncio.to_thread(self._options)
        providers = (await self._backends.call(self._backends.provider, SPEECH_SLOT),
                     await self._backends.call(self._backends.provider, CLEANUP_SLOT))
        config_key = (speech_remote, cleanup_remote, options, providers)
        if self._current_scribe is None or self._current_scribe[0] != config_key:
            scribe = await asyncio.to_thread(self._make_scribe, speech_remote, cleanup_remote, options, providers)
            self._current_scribe = (config_key, scribe)
        return self._current_scribe[1], speech_remote is not None, "whisper"

    async def builtin(self) -> Scribe:
        """A Scribe with the built-in connector and no saved slots (for downloading the model)."""
        await self.initialize()
        options = await asyncio.to_thread(self._options)
        return await asyncio.to_thread(self._make_scribe, None, None, options)

    async def downloaded(self) -> bool:
        """Whether the built-in Whisper weights are present (report installed files even without the extras)."""
        folder = self._models_dir / "whisper"
        return await asyncio.to_thread(lambda: all((folder / n).is_file() for n in _WHISPER_FILES))
