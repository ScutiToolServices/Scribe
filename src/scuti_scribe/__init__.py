"""scuti_scribe: speech to text as a library and, in another task, the service on top of it."""

from .audio import decode, wrap_wav
from .cleanup import AnthropicCleanup, CleanupOptions, CleanupConnector, HttpCleanup, OllamaCleanup, OpenAICleanup
from .connectors import SpeechConnector, WhisperConnector, HttpConnector, OpenAIConnector, download
from .core import Scribe
from .errors import ScribeError, AudioRejected, EngineFailed
from .live import LiveSession
from .models import Segment, Transcript
from .voicegate import VoiceGate

__all__ = [
    "Scribe",
    "SpeechConnector",
    "WhisperConnector",
    "HttpConnector",
    "CleanupConnector",
    "OllamaCleanup",
    "HttpCleanup", "OpenAICleanup", "AnthropicCleanup", "OpenAIConnector",
    "CleanupOptions",
    "Segment",
    "Transcript",
    "LiveSession",
    "VoiceGate",
    "decode",
    "download",
    "ScribeError",
    "AudioRejected",
    "EngineFailed",
]
