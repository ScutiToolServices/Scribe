"""Connectors: the built-in Whisper model, a LocalRouter-style HTTP transcription service, and OpenAI."""

from __future__ import annotations

import asyncio
import importlib.metadata
import time
from dataclasses import replace
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx

from .audio import PCM_BYTES_PER_SECOND, wrap_wav
from .errors import EngineFailed
from .models import Segment, Transcript

_MODELS_TTL_S = 30.0
_WHISPER_BUILD = "int8"
_WHISPER_ENGLISH_ONLY = True
_WHISPER_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")


class SpeechConnector(Protocol):
    """A source of transcripts from PCM audio."""

    async def transcribe(self, pcm: bytes, *, language: str | None = None) -> Transcript:
        """Turn *pcm* (16 kHz mono s16le) into a :class:`Transcript` with word timings."""
        ...

    async def identity(self) -> str | None:
        """A stable name of the connector and model; None when it cannot be told."""
        ...

    async def ready(self) -> bool:
        """Whether the connector can transcribe right now. Never raises."""
        ...


async def download(folder: str | Path) -> Path:
    """Pull the built-in Whisper weights into *folder* (off the event loop)."""
    try:
        import scuti_stt_whisper
    except ImportError as error:
        raise EngineFailed("Install scuti-scribe[builtin] to use the built-in model.") from error
    try:
        return await scuti_stt_whisper.download(folder)
    except Exception as error:
        raise EngineFailed("The built-in model could not be downloaded. Try again.") from error


class WhisperConnector:
    """The built-in Whisper model: weights in *folder*, loaded once on first use.

    It never downloads by itself; call :func:`download` first when the weights are
    missing. A failed load may be retried on the next use. Safe under concurrency.
    """

    def __init__(self, folder: str | Path) -> None:
        self._folder = Path(folder)
        self._lock = asyncio.Lock()
        self._model: object | None = None

    async def _load(self):
        if self._model is not None:
            return self._model
        async with self._lock:
            if self._model is not None:
                return self._model
            try:
                import scuti_stt_whisper
            except ImportError as error:
                raise EngineFailed(
                    "Install scuti-scribe[builtin] to use the built-in model."
                ) from error
            if not self._downloaded():
                raise EngineFailed(
                    "The built-in model weights are missing. Download the model first."
                )
            try:
                self._model = await scuti_stt_whisper.Whisper.load(
                    self._folder, build=_WHISPER_BUILD, english_only=_WHISPER_ENGLISH_ONLY
                )
            except Exception as error:
                # Keep the failure unremembered so the next use retries the load.
                raise EngineFailed("The built-in model could not be loaded. Try again.") from error
            return self._model

    async def transcribe(self, pcm: bytes, *, language: str | None = None) -> Transcript:
        model = await self._load()
        wav = wrap_wav(pcm)
        try:
            transcript = await model.transcribe(wav, language=language, word_timestamps=True)
        except Exception as error:
            raise EngineFailed("The built-in model could not transcribe that audio.") from error
        segments = [Segment(s.start, s.end, s.text) for s in transcript.segments]
        words = [
            Segment(w.start, w.end, w.word)
            for segment in transcript.segments
            for w in (segment.words or [])
        ]
        return Transcript(
            transcript.text, segments, words, transcript.language, transcript.duration, ""
        )

    async def identity(self) -> str | None:
        version = None
        for dist in ("scuti-stt-whisper", "scuti_stt_whisper"):
            try:
                version = await asyncio.to_thread(importlib.metadata.version, dist)
                if version:
                    break
            except Exception:
                continue
        if version:
            return f"whisper:{version}:{_WHISPER_BUILD}"
        return "whisper"

    async def ready(self) -> bool:
        try:
            import scuti_stt_whisper  # noqa: F401
        except ImportError:
            return False
        return self._downloaded()

    def _downloaded(self) -> bool:
        return all((self._folder / name).is_file() for name in _WHISPER_FILES)

    async def download(self) -> None:
        """Pull the weights this connector reads from; safe while the model is loaded."""
        await download(self._folder)


class HttpConnector:
    """An OpenAI-compatible transcription service at *url* (a LocalRouter or the like)."""

    def __init__(
        self,
        url: str,
        token: str = "",
        *,
        timeout_s: float = 110,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._token = token
        self._timeout_s = timeout_s
        self._client = client
        self._model: str | None = None
        self._model_at = 0.0

    def _headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout_s, follow_redirects=False)

    async def model(self) -> str:
        """The id of the router's "transcription" slot, kept for 30 s."""
        if self._model is not None and time.monotonic() - self._model_at < _MODELS_TTL_S:
            return self._model
        own = self._client is None
        http = self._client if self._client is not None else self._new_client()
        try:
            try:
                reply = await http.get(
                    f"{self._url}/v1/models", headers=self._headers(), follow_redirects=False
                )
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise EngineFailed("The transcription service could not be reached.") from error
            if not 200 <= reply.status_code < 300:
                raise EngineFailed("The transcription service could not be reached.")
            try:
                data = reply.json()["data"]
            except (ValueError, KeyError, TypeError) as error:
                raise EngineFailed("The transcription model could not be read.") from error
            if not isinstance(data, list):
                raise EngineFailed("The transcription model could not be read.")
            model: str | None = None
            for entry in data:
                if isinstance(entry, dict) and entry.get("slot") == "transcription":
                    candidate = entry.get("id")
                    model = candidate if isinstance(candidate, str) and candidate else None
                    break
            if model is None:
                raise EngineFailed("The transcription model could not be read.")
            self._model = model
            self._model_at = time.monotonic()
            return model
        finally:
            if own:
                await http.aclose()

    def _fields(self) -> dict:
        return {"response_format": "verbose_json"}

    def _parse(self, body: dict) -> Transcript:
        return _parse_reply(body)

    async def transcribe(self, pcm: bytes, *, language: str | None = None) -> Transcript:
        wav = wrap_wav(pcm)
        fields = self._fields()
        if language:
            fields["language"] = language
        own = self._client is None
        http = self._client if self._client is not None else self._new_client()
        try:
            try:
                reply = await http.post(
                    f"{self._url}/v1/audio/transcriptions",
                    data=fields,
                    files={"file": ("audio.wav", wav, "audio/wav")},
                    headers=self._headers(),
                    follow_redirects=False,
                )
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise EngineFailed("The transcription service could not be reached.") from error
            if not 200 <= reply.status_code < 300:
                raise EngineFailed("The transcription service could not transcribe that audio.")
            try:
                body = reply.json()
            except (ValueError, UnicodeError) as error:
                raise EngineFailed("The transcription service sent an unreadable reply.") from error
            if not isinstance(body, dict):
                raise EngineFailed("The transcription service sent an unreadable reply.")
            try:
                return self._parse(body)
            except (ValueError, TypeError) as error:
                raise EngineFailed("The transcription service sent an unreadable reply.") from error
        finally:
            if own:
                await http.aclose()

    async def identity(self) -> str | None:
        try:
            model = await self.model()
        except EngineFailed:
            return None
        return f"http:{self._url}:{model}"

    async def ready(self) -> bool:
        try:
            await self.model()
            return True
        except EngineFailed:
            return False


class OpenAIConnector(HttpConnector):
    """Transcription by OpenAI. *model* must return word timings (``whisper-1`` does): live dictation needs them."""

    def __init__(
        self,
        model: str,
        token: str,
        url: str = "",
        *,
        timeout_s: float = 110,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(url or "https://api.openai.com", token, timeout_s=timeout_s, client=client)
        self._name = model

    async def model(self) -> str:
        """The configured model, checked with OpenAI at most every 30 s."""
        if self._model is not None and time.monotonic() - self._model_at < _MODELS_TTL_S:
            return self._model
        own = self._client is None
        http = self._client if self._client is not None else self._new_client()
        try:
            try:
                reply = await http.get(
                    f"{self._url}/v1/models/{quote(self._name, safe='')}",
                    headers=self._headers(), follow_redirects=False,
                )
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise EngineFailed("The transcription service could not be reached.") from error
            if not 200 <= reply.status_code < 300:
                raise EngineFailed("The transcription model could not be read.")
        finally:
            if own:
                await http.aclose()
        self._model, self._model_at = self._name, time.monotonic()
        return self._name

    async def identity(self) -> str | None:
        return f"http:{self._url}:{self._name}"

    def _fields(self) -> dict:
        return {"model": self._name, "response_format": "verbose_json",
                "timestamp_granularities[]": ["word", "segment"]}

    def _parse(self, body: dict) -> Transcript:
        """OpenAI lists the words beside the segments rather than inside them."""
        transcript = _parse_reply(body)
        words = [_timed(word, "word") for word in body.get("words") or []]
        return replace(transcript, words=words)


def _parse_reply(body: dict) -> Transcript:
    """A verbose_json reply as a Transcript; ValueError or TypeError when its shape is wrong."""
    text, language = body.get("text"), body.get("language")
    if not isinstance(text, str) or not isinstance(language, str):
        raise ValueError("text and language must be strings")
    segments: list[Segment] = []
    words: list[Segment] = []
    for segment in body.get("segments") or []:
        segments.append(_timed(segment, "text"))
        words.extend(_timed(word, "word") for word in segment.get("words") or [])
    return Transcript(text, segments, words, language, float(body.get("duration") or 0.0), "")


def _timed(item: object, key: str) -> Segment:
    if not isinstance(item, dict):
        raise TypeError("timed entries must be objects")
    return Segment(float(item.get("start") or 0), float(item.get("end") or 0), str(item.get(key, "")))
