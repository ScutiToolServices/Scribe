"""The scuti_scribe package: decoding, connectors, cleanup, live dictation. No model weights needed."""

import asyncio
import json
import struct
import sys
import types

import httpx
import pytest

from scuti_scribe import (AudioRejected, CleanupOptions, EngineFailed, HttpCleanup, HttpConnector, OllamaCleanup,
                          Scribe, Segment, Transcript, WhisperConnector, decode, wrap_wav)

SECOND = b"\0\0" * 16000


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class Speech:
    def __init__(self, *results):
        self.results, self.sizes, self.running, self.peak = list(results), [], 0, 0

    async def transcribe(self, pcm, *, language=None):
        self.sizes.append(len(pcm))
        self.running += 1
        self.peak = max(self.peak, self.running)
        await asyncio.sleep(0.01)
        self.running -= 1
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]

    async def identity(self):
        return "fake"

    async def ready(self):
        return True


def heard(*words):
    timed = [Segment(i * 0.25, (i + 1) * 0.25, w) for i, w in enumerate(words)]
    return Transcript(" ".join(words), timed, timed, "en", len(words) * 0.25)


def test_wav_header_is_correct():
    wav = wrap_wav(SECOND)
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", wav[:44])
    assert fields == (b"RIFF", 36 + len(SECOND), b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", len(SECOND))


async def test_decode_reads_bytes_and_paths_and_bounds_length(tmp_path):
    wav = wrap_wav(SECOND)
    assert len(await decode(wav)) == len(SECOND)
    (tmp_path / "a.wav").write_bytes(wav)
    assert len(await decode(tmp_path / "a.wav")) == len(SECOND)
    with pytest.raises(AudioRejected):
        await decode(b"not audio")
    with pytest.raises(AudioRejected):
        await decode(wrap_wav(SECOND * 3), max_seconds=1)
    with pytest.raises(EngineFailed):
        await decode(wav, ffmpeg="no-such-program")


async def test_http_connector_sends_the_contract_and_reads_words():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "whisper-x", "slot": "transcription"}]})
        return httpx.Response(200, json={"text": "hi", "language": "en", "duration": 1.0, "segments": [
            {"start": 0, "end": 1, "text": "hi", "words": [{"start": 0, "end": 1, "word": "hi"}]}]})

    connector = HttpConnector("http://router/", "tok", client=client(handler))
    result = await connector.transcribe(SECOND, language="en")
    assert result.words == [Segment(0, 1, "hi")] and result.duration_s == 1.0
    assert seen[0].url.path == "/v1/audio/transcriptions" and seen[0].headers["authorization"] == "Bearer tok"
    assert b"verbose_json" in seen[0].content and b"RIFF" in seen[0].content
    assert await connector.identity() == "http:http://router:whisper-x" and await connector.ready()


@pytest.mark.parametrize("reply", [
    httpx.Response(500, text="boom at http://secret"),
    httpx.Response(302, headers={"location": "http://elsewhere"}),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"text": 1, "language": "en"}),
    httpx.Response(200, json={"text": "a", "language": "en", "segments": 5}),
    httpx.Response(200, json={"text": "a", "language": "en", "segments": [{"start": "x", "text": "a"}]}),
    httpx.Response(200, json={"text": "a", "language": "en", "duration": "long"}),
])
async def test_http_connector_turns_bad_replies_into_one_safe_error(reply):
    connector = HttpConnector("http://router", "tok", client=client(lambda request: reply))
    with pytest.raises(EngineFailed) as caught:
        await connector.transcribe(SECOND)
    assert "secret" not in str(caught.value) and "router" not in str(caught.value)


async def test_http_connector_with_a_bad_address_is_not_ready():
    connector = HttpConnector("http://[", "tok")
    assert await connector.ready() is False and await connector.identity() is None


async def test_whisper_connector_needs_every_weight_file(tmp_path):
    (tmp_path / "model.bin").write_bytes(b"x")
    connector = WhisperConnector(tmp_path)
    assert await connector.ready() is False
    with pytest.raises(EngineFailed, match="Download|Install"):
        await connector.transcribe(SECOND)


def fake_libraries(monkeypatch, generate):
    calls = []

    class Ollama:
        def __init__(self, url):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def generate(self, model, prompt, **kwargs):
            calls.append((model, prompt, kwargs))
            return generate()

    monkeypatch.setitem(sys.modules, "scuti_ollama", types.SimpleNamespace(Ollama=Ollama))
    monkeypatch.setitem(sys.modules, "scuti_stc_s1mini",
                        types.SimpleNamespace(OPTIONS={"temperature": 0}, build_prompt=lambda text, **kw: "<" + text))
    return calls


async def test_ollama_cleanup_sends_the_model_options_and_strips(monkeypatch):
    calls = fake_libraries(monkeypatch, lambda: "  Clean.\n")
    assert await OllamaCleanup().clean("raw", CleanupOptions()) == "Clean."
    assert calls[0] == ("s1-mini:f16", "<raw", {"raw": True, "options": {"temperature": 0}})


async def test_ollama_cleanup_failure_hides_details(monkeypatch):
    def fail():
        raise RuntimeError("Ollama failed: http://secret")

    fake_libraries(monkeypatch, fail)
    with pytest.raises(EngineFailed) as caught:
        await OllamaCleanup().clean("raw", CleanupOptions())
    assert "secret" not in str(caught.value)


async def test_clean_never_raises():
    def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(500)

    scribe = Scribe(Speech(heard("a")), cleanup=HttpCleanup("http://router", client=client(handler)))
    text, note = await scribe.clean("raw words")
    assert text == "raw words" and "raw transcript" in note
    with pytest.raises(ValueError):
        CleanupOptions(styling="loud")


async def test_http_cleanup_posts_the_route_and_returns_content():
    def handler(request):
        assert request.url.path == "/v1/text/cleanup"
        assert json.loads(request.content) == {"text": "um hi", "styling": "semi-formal", "structure": "prose", "context": "general"}
        return httpx.Response(200, json={"content": "Hi."})

    assert await HttpCleanup("http://router", client=client(handler)).clean("um hi", CleanupOptions()) == "Hi."


async def test_live_commits_agreed_words_and_trims_the_audio():
    speech = Speech(heard("one", "two"), heard("one", "two", "three"), heard("three", "four"))
    session = Scribe(speech).live()
    session.append(SECOND)
    assert await session.step() == "one two"
    assert await session.step() == "one two three"
    assert session.seconds == pytest.approx(0.5)  # "one two" committed: 0.5 s trimmed
    assert await session.finish() == "one two three four"
    with pytest.raises(AudioRejected):
        session.append(SECOND)


async def test_live_bounds_and_empty_audio():
    speech = Speech(heard("a"))
    session = Scribe(speech, max_seconds=3).live(window_seconds=2)
    assert await session.step() == "" and await session.finish() == "" and speech.sizes == []
    session = Scribe(speech, max_seconds=3).live(window_seconds=2)
    with pytest.raises(AudioRejected):
        session.append(b"\0")
    session.append(SECOND * 2)
    with pytest.raises(AudioRejected, match="stabilize"):
        session.append(SECOND)


async def test_dictation_and_files_share_the_model_slot():
    speech = Speech(heard("a"))
    scribe = Scribe(speech, max_concurrent=1)
    session = scribe.live()
    session.append(SECOND)
    await asyncio.gather(session.step(), scribe.transcribe_pcm(SECOND), scribe.transcribe_pcm(SECOND))
    assert speech.peak == 1


async def test_live_sessions_are_distinct():
    scribe = Scribe(Speech(heard("a")))
    assert len({scribe.live(), scribe.live()}) == 2


async def test_live_never_commits_the_newest_word():
    session = Scribe(Speech(heard("up"), heard("up"), heard("up", "date"), heard("up", "date"))).live()
    session.append(SECOND)
    for _ in range(2):
        await session.step()
    assert session.seconds == 1.0  # a lone word may still be half spoken
    for _ in range(2):
        await session.step()
    assert session.seconds == 0.75  # "up" settles once a word follows it; "date" stays
