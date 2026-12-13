"""Enroll the main voice: python tools/enroll_voice.py clean_speech.wav  (10-30 s of one person talking, no one else).

Needs `uv sync --extra voice` and the speaker model at <data folder>/voice/speaker.onnx. Writes voice/main.npy.
Then turn on "Keep only the main voice" on the admin page (or SERVICE_VOICE_GATE=1)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from scuti_scribe.audio import PCM_BYTES_PER_SECOND, decode  # noqa: E402
from scuti_scribe.service.config import load_settings  # noqa: E402
from scuti_scribe.voicegate import _OnnxEmbedder, _np, _unit  # noqa: E402


async def main(audio: Path) -> None:
    settings = load_settings()
    model = settings.voice_dir / "speaker.onnx"
    if not model.is_file():
        sys.exit(f"Put the WeSpeaker-style ONNX speaker model at {model} first.")
    pcm = await decode(audio, settings.ffmpeg, max_seconds=60)
    if len(pcm) < 5 * PCM_BYTES_PER_SECOND:
        sys.exit("Need at least 5 seconds of speech; 10-30 s is better.")
    np = _np()
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    voiceprint = await asyncio.to_thread(lambda: _unit(_OnnxEmbedder(model)(samples)))
    settings.voice_dir.mkdir(parents=True, exist_ok=True)
    np.save(settings.voice_dir / "main.npy", voiceprint)
    print(f"Saved {settings.voice_dir / 'main.npy'} from {len(pcm) / PCM_BYTES_PER_SECOND:.0f} s of audio.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    asyncio.run(main(Path(sys.argv[1])))
