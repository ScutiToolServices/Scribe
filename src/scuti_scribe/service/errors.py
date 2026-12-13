"""Service-specific failures. `AudioRejected` and `EngineFailed` come from `scuti_scribe`."""

from __future__ import annotations

from scuti_scribe.errors import ScribeError


class FileNotFound(ScribeError):
    code = "file_not_found"


class IdentityRequired(ScribeError):
    code = "identity_required"


class QuotaExceeded(ScribeError):
    code = "quota_exceeded"
