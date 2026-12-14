"""OpenAI speech to text, and OpenAI and Anthropic transcript cleanup."""

import json

import httpx
import pytest

from scuti_scribe import AnthropicCleanup, CleanupOptions, OpenAICleanup, OpenAIConnector
from scuti_scribe.errors import EngineFailed


def client(seen, reply):
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_openai_transcription_asks_for_word_timings_and_reads_them():
    seen = []
    reply = {"text": "hi there", "language": "english", "duration": 1.0,
             "segments": [{"start": 0, "end": 1, "text": "hi there"}],
             "words": [{"start": 0, "end": 0.4, "word": "hi"}, {"start": 0.5, "end": 1, "word": "there"}]}
    connector = OpenAIConnector("whisper-1", "k", client=client(seen, reply))
    transcript = await connector.transcribe(b"\x00\x00" * 1600)
    assert [word.text for word in transcript.words] == ["hi", "there"]
    assert str(seen[0].url) == "https://api.openai.com/v1/audio/transcriptions"
    body = seen[0].content
    assert b"whisper-1" in body and body.count(b"timestamp_granularities[]") == 2


@pytest.mark.parametrize("kind, reply, header", [
    (OpenAICleanup, {"choices": [{"finish_reason": "stop", "message": {"content": " Clean. "}}]}, "authorization"),
    (AnthropicCleanup, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Clean."}]}, "x-api-key"),
])
async def test_cleanup_sends_the_style_and_reads_the_text(kind, reply, header):
    seen = []
    cleaner = kind("m1", "k", client=client(seen, reply))
    assert await cleaner.clean("um clean", CleanupOptions(styling="formal")) == "Clean."
    assert header in seen[0].headers
    assert "formal" in json.dumps(json.loads(seen[0].content))


async def test_a_cut_off_cleanup_is_refused():
    reply = {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "half"}]}
    with pytest.raises(EngineFailed):
        await AnthropicCleanup("m1", "k", client=client([], reply)).clean("text", CleanupOptions())
