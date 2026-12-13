"""Main-voice gate: silence every speech segment that does not sound like the enrolled
voice, before the PCM goes to the speech model. Silenced (not cut) so word timestamps
stay aligned. Needs numpy; the ONNX speaker model is loaded from a local file and is
never downloaded here. A failing filter falls back to the original audio.

numpy (and onnxruntime) are imported lazily so :mod:`scuti_scribe` imports with neither
installed; :class:`VoiceGate` is off when they are missing.
"""

from __future__ import annotations

from pathlib import Path

RATE = 16000
FRAME = RATE // 50          # 20 ms
GAP_FRAMES = 15             # 0.3 s of quiet ends a segment
MAX_SEGMENT_S = 3.0         # longer speech is judged in pieces
MIN_JUDGE_S = 1.0           # shorter pieces are too unreliable to judge


def _np():
    import numpy as np
    return np


class VoiceGate:
    """`pcm -> pcm` gate that silences segments not matching the enrolled voice.

    Reads ``<data_dir>/voice/main.npy`` (the voiceprint) and
    ``<data_dir>/voice/speaker.onnx`` (the speaker embedding model). Nothing is
    downloaded; when the model or voiceprint is missing or the "voice" extra
    (numpy, onnxruntime) is not installed, the gate is off and :meth:`__call__`
    returns audio unchanged. A failing filter falls back to the original audio.
    """

    def __init__(self, data_dir: str | Path, threshold: float = 0.4) -> None:
        self._threshold = threshold
        self._embed = None
        self._voiceprint = None
        self.tag = ""
        try:
            voice_dir = Path(data_dir) / "voice"
            model_path = voice_dir / "speaker.onnx"
            print_path = voice_dir / "main.npy"
            stamp = (model_path.stat().st_mtime_ns, print_path.stat().st_mtime_ns)
            np = _np()
            self._embed = _OnnxEmbedder(model_path)
            self._voiceprint = _load_voiceprint(print_path)
            if self._voiceprint is None:
                self._embed = None
            else:
                self.tag = f"voice{stamp[1]}"
        except Exception:
            self._embed = None
            self._voiceprint = None

    @property
    def active(self) -> bool:
        return self._embed is not None and self._voiceprint is not None

    def __call__(self, pcm: bytes) -> bytes:
        """Gate *pcm*, silencing non-matching voices. On any failure returns *pcm*."""
        if not self.active or len(pcm) < 2:
            return pcm
        try:
            return _gate(pcm, self._voiceprint, self._embed, self._threshold)
        except Exception:
            return pcm


# ------------------------------------------------------------------- internals


def _unit(vector) -> object:
    np = _np()
    return vector / (np.linalg.norm(vector) or 1.0)


def _load_voiceprint(path: Path) -> object | None:
    np = _np()
    try:
        return _unit(np.load(path))
    except (OSError, ValueError):
        return None


def _segments(samples, floor: float) -> list[tuple[int, int]]:
    np = _np()
    frames = len(samples) // FRAME
    loud = np.sqrt((samples[: frames * FRAME].reshape(frames, FRAME) ** 2).mean(axis=1)) > floor
    out, start, quiet = [], None, 0
    for i, is_loud in enumerate(loud):
        if is_loud:
            start, quiet = (i if start is None else start), 0
        elif start is not None:
            quiet += 1
            if quiet >= GAP_FRAMES:
                out.append((start * FRAME, (i - quiet + 1) * FRAME))
                start, quiet = None, 0
    if start is not None:
        out.append((start * FRAME, frames * FRAME))
    step = int(MAX_SEGMENT_S * RATE)
    return [(a, min(a + step, b)) for a, b in out for a in range(a, b, step)]


def _noise_floor(samples, minimum: float = 0.01) -> float:
    np = _np()
    frames = len(samples) // FRAME
    if frames < 1:
        return minimum
    levels = np.sqrt((samples[: frames * FRAME].reshape(frames, FRAME) ** 2).mean(axis=1))
    return max(minimum, 1.5 * float(np.percentile(levels, 10)))


def _drop_ranges(samples, voiceprint, embed, threshold, floor=None) -> list[tuple[int, int]]:
    np = _np()
    drop, kept = [], 0
    for a, b in _segments(samples, _noise_floor(samples) if floor is None else floor):
        if (b - a) < MIN_JUDGE_S * RATE or float(_unit(embed(samples[a:b])) @ voiceprint) >= threshold:
            kept += 1
        else:
            drop.append((a, b))
    return drop if kept else []


def _gate(pcm: bytes, voiceprint, embed, threshold: float = 0.4, floor=None) -> bytes:
    np = _np()
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    drop = _drop_ranges(samples, voiceprint, embed, threshold, floor)
    if not drop:
        return pcm
    out = bytearray(pcm)
    for a, b in drop:
        out[a * 2 : b * 2] = bytes(2 * (b - a))
    return bytes(out)


_BANK = None
_WINDOW = None


def _mel_bank(bins: int = 80, nfft: int = 512, low: float = 20.0) -> object:
    np = _np()
    mel = lambda hz: 1127.0 * np.log1p(hz / 700.0)
    points = np.linspace(mel(low), mel(RATE / 2), bins + 2)
    hz = 700.0 * np.expm1(points / 1127.0)
    edges = hz / (RATE / 2) * (nfft // 2)
    x = np.arange(nfft // 2 + 1)
    bank = np.zeros((bins, nfft // 2 + 1), dtype=np.float32)
    for i in range(bins):
        a, b, c = edges[i], edges[i + 1], edges[i + 2]
        bank[i] = np.maximum(0, np.minimum((x - a) / (b - a), (c - x) / (c - b)))
    return bank


def _fbank(samples: np.ndarray) -> object:
    global _BANK, _WINDOW
    np = _np()
    if _BANK is None:
        _BANK = _mel_bank()
        _WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85
    x = samples * 32768
    count = 1 + (len(x) - 400) // 160
    if count < 1:
        raise ValueError("audio too short")
    frames = np.lib.stride_tricks.sliding_window_view(x, 400)[::160][:count].copy()
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    power = np.abs(np.fft.rfft(frames * _WINDOW, n=512)) ** 2
    return np.log(np.maximum(power @ _BANK.T, np.finfo(np.float32).eps)).astype(np.float32)


class _OnnxEmbedder:
    def __init__(self, model_path: Path) -> None:
        import onnxruntime as ort  # optional extra "voice"

        self._session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name

    def __call__(self, samples) -> object:
        feats = _fbank(samples)
        feats = feats - feats.mean(axis=0)
        return self._session.run(None, {self._input: feats[None]})[0][0]
