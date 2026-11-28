from dataclasses import replace
import asyncio
import time

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.app import build_app
from src.config import engine_order
from src.engine import RoutedEngine, Transcript
from src.errors import EngineFailed
from src.service import ScribeService
from src.store import AudioStore
from tests.conftest import FakeEngine, audio
from tests.seed import seed_token


def router(settings, connected=None):
    slots = connected if connected is not None else {"whisper": ("whisper", ""), "moonshine": ("moonshine", "")}
    return RoutedEngine(FakeEngine(), lambda: settings.model, lambda: slots.get("whisper"),
                        timeout_s=lambda: settings.timeout_s, slots=slots.get, order=lambda: engine_order(settings))


def test_priority_parser(settings):
    assert engine_order(replace(settings, engine=" Moonshine,unknown,moonshine ")) == ("moonshine", "whisper")
    assert engine_order(replace(settings, engine="whisper")) == ("whisper", "moonshine")


async def test_fallback_missing_failure_cooldown_and_requested(settings, monkeypatch):
    calls = []
    failing = {"whisper"}
    async def remote(url, token, pcm, timeout):
        calls.append(url)
        if url in failing:
            raise EngineFailed("private URL and token")
        return Transcript(url, [], "en")
    monkeypatch.setattr("src.engine.remote_transcribe", remote)
    slots = {"moonshine": ("moonshine", "")}
    engine = router(settings, slots)
    assert (await engine.transcribe(b"x")).model == "moonshine"
    slots["whisper"] = ("whisper", "")
    calls.clear()
    assert (await engine.transcribe(b"x")).model == "moonshine"
    assert calls == ["whisper", "moonshine"]
    calls.clear()
    assert (await engine.transcribe(b"x")).model == "moonshine"
    assert calls == ["moonshine"]
    with pytest.raises(EngineFailed, match="whisper"):
        await engine.transcribe(b"x", model="whisper")
    assert calls[-1] == "whisper"
    failing.add("moonshine")
    engine._cooldown["moonshine"] = time.monotonic() + 30
    calls.clear()
    with pytest.raises(EngineFailed, match="Transcription failed") as error:
        await engine.transcribe(b"x")
    assert calls == ["whisper", "moonshine"]
    assert "private" not in str(error.value)
    slots.pop("whisper")
    with pytest.raises(EngineFailed, match="whisper"):
        await engine.transcribe(b"x", model="whisper")


async def test_hanging_first_model_times_out_and_falls_back(settings, monkeypatch):
    calls = []
    wait_for = asyncio.wait_for

    async def remote(url, token, pcm, timeout):
        calls.append((url, timeout))
        if url == "whisper":
            await asyncio.Event().wait()
        return Transcript(url, [], "en")

    async def fast_wait(awaitable, timeout):
        return await wait_for(awaitable, min(timeout, 0.01))

    monkeypatch.setattr("src.engine.remote_transcribe", remote)
    monkeypatch.setattr("src.engine.asyncio.wait_for", fast_wait)
    engine = router(replace(settings, timeout_s=60))
    result = await engine.transcribe(b"x" * 32000)
    assert result.model == "moonshine"
    assert calls[0] == ("whisper", 21)
    assert calls[1][0] == "moonshine" and calls[1][1] > 21
    assert engine._cooldown["whisper"] > time.monotonic()


async def test_cached_first_candidate_skips_decode_and_slot(settings, monkeypatch):
    settings = replace(settings, concurrency=1)
    async def remote(url, token, pcm, timeout):
        return Transcript(url, [], "en")

    monkeypatch.setattr("src.engine.remote_transcribe", remote)
    engine = router(settings)
    service = ScribeService(engine, AudioStore(settings.audio_dir, settings.ttl_seconds, settings.quota_bytes), settings)
    stored, _ = await service.upload("ann", "a.wav", audio())
    assert not (await service.transcribe("ann", stored.file_id, False)).cached

    async def unexpected_decode(path):
        pytest.fail("cache hit decoded audio")

    monkeypatch.setattr(engine, "decode", unexpected_decode)
    async with service._slots:
        result = await asyncio.wait_for(service.transcribe("ann", stored.file_id, False), 0.5)
    assert result.cached and result.model == "whisper"


async def test_cache_does_not_hide_recovered_priority(settings, monkeypatch):
    calls = []
    fail = {"whisper"}
    async def remote(url, token, pcm, timeout):
        calls.append(url)
        if url in fail:
            raise EngineFailed("down")
        return Transcript(url, [], "en")
    monkeypatch.setattr("src.engine.remote_transcribe", remote)
    engine = router(settings)
    service = ScribeService(engine, AudioStore(settings.audio_dir, settings.ttl_seconds, settings.quota_bytes), settings)
    stored, _ = await service.upload("ann", "a.wav", audio())
    first = await service.transcribe("ann", stored.file_id, False)
    assert first.model == "moonshine" and not first.cached
    assert (await service.transcribe("ann", stored.file_id, False)).cached
    fail.clear()
    engine._cooldown["whisper"] = 0
    result = await service.transcribe("ann", stored.file_id, False)
    assert result.model == "whisper" and not result.cached
    assert (await service.transcribe("ann", stored.file_id, False, model="moonshine")).cached
    assert calls == ["whisper", "moonshine", "whisper"]


def test_http_bad_model_and_health(settings):
    settings = seed_token(replace(settings, admin_password="pw"), "secret")
    client = TestClient(build_app(settings, FakeEngine()))
    headers = {"X-Requester-Username": "ann", "X-Internal-Token": "secret"}
    assert not client.get("/health").json()["ready"]
    client.put("/admin/backends/moonshine", headers={"X-Admin-Password": "pw"}, json={"url": "http://moonshine:29301", "token": ""})
    assert client.get("/health").json()["ready"]
    for route in ("/api/transcribe", "/api/transcribe-partial"):
        response = client.post(route + "?model=bad", headers=headers, content=audio())
        assert response.status_code == 422 and response.json()["error"] == "bad_model"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/stream?model=bad", headers=headers):
            pass


def test_stream_pins_first_successful_model(settings, monkeypatch):
    calls = []
    async def remote(url, token, pcm, timeout):
        calls.append(url)
        if url == "whisper" or calls.count("moonshine") > 1:
            raise EngineFailed("secret")
        return Transcript("first", [], "en")
    monkeypatch.setattr("src.engine.remote_transcribe", remote)
    client = TestClient(build_app(settings, router(settings)))
    with client.websocket_connect("/api/stream", headers={"X-Requester-Username": "ann"}) as ws:
        ws.send_bytes(audio())
        assert ws.receive_json()["type"] == "partial"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "error"
    assert calls == ["whisper", "moonshine", "moonshine"]
