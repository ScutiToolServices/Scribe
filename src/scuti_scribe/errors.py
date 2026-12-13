"""Stable, coded failures. Messages are safe to show a user: no paths, no secrets."""


class ScribeError(Exception):
    code = "scribe_error"


class AudioRejected(ScribeError):
    code = "audio_rejected"


class EngineFailed(ScribeError):
    code = "engine_failed"
