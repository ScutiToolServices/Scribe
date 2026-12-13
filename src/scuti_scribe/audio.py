"""Audio decoding: any file ffmpeg reads to 16 kHz mono s16le PCM, bounded and killable."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from .errors import AudioRejected, EngineFailed

PCM_BYTES_PER_SECOND = 16000 * 2  # 16 kHz, mono, 16-bit


def wrap_wav(pcm: bytes) -> bytes:
    """Wrap 16 kHz mono s16le PCM bytes as a WAV file (size placeholder left unset)."""
    size = len(pcm) + 36
    header = bytearray(WAV_HEADER)
    header[4:8] = size.to_bytes(4, "little")
    header[40:44] = len(pcm).to_bytes(4, "little")
    return bytes(header) + pcm


WAV_HEADER = b"RIFF----WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data----"


def _spool(data: bytes) -> Path:
    """Write *data* to a temporary file and return its path."""
    with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as handle:
        handle.write(data)
    return Path(handle.name)


async def decode(
    source: str | Path | bytes,
    ffmpeg: str = "ffmpeg",
    *,
    max_seconds: float = 150,
    timeout_s: float = 110,
) -> bytes:
    """Decode *source* (a path or raw audio bytes) to 16 kHz mono s16le PCM.

    Limits output to ``max_seconds`` plus one second so oversize input is rejected
    rather than silently truncated. Kills and reaps ffmpeg on cancellation or
    timeout. Raw bytes are written to a temporary file because ffmpeg needs a
    seekable input for some containers.
    """
    if isinstance(source, (str, Path)):
        path = Path(source)
        temp: Path | None = None
    else:
        path = temp = await asyncio.to_thread(_spool, source)

    limit = min(150.0, max_seconds)
    try:
        try:
            process = await asyncio.create_subprocess_exec(
                ffmpeg, "-v", "error", "-nostdin", "-i", str(path),
                "-t", f"{limit + 1:g}",
                "-f", "s16le", "-ar", "16000", "-ac", "1", "pipe:1",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as error:
            raise EngineFailed("Audio decoding is unavailable.") from error
        output = asyncio.create_task(process.communicate())
        try:
            pcm, _ = await asyncio.wait_for(asyncio.shield(output), timeout_s)
        except (TimeoutError, asyncio.CancelledError) as error:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await output  # drain pipes and reap
            if isinstance(error, asyncio.CancelledError):
                raise
            raise EngineFailed("Audio decoding took too long. Try a shorter file.") from error
        if process.returncode != 0 or not pcm:
            raise AudioRejected("That file is not audio Scribe can read.")
        if len(pcm) > limit * PCM_BYTES_PER_SECOND:
            raise AudioRejected("That audio is too long.")
        return pcm
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
