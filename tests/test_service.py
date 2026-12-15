"""The HTTP service on a fake speech model: uploads, cache, options, admin page and slot choice."""

import pytest
from starlette.testclient import TestClient

from scuti_scribe import HttpCleanup, HttpConnector, OllamaCleanup, Scribe, Segment, Transcript, WhisperConnector, wrap_wav
from scuti_scribe.service.app import build_app
from scuti_scribe.service.backend import ScribeSelection
from scuti_scribe.service.config import Settings
from tests.ready import PASSWORD, ready
from scuti_tool_common.admin import Backends

WAV = wrap_wav(b"\x01\x00" * 16000)
USER = {"X-Requester-Username": "ann", "X-Internal-Token": "tok"}
PW = {"X-Admin-Password": PASSWORD}


class Speech:
    def __init__(self):
        self.calls = 0

    async def transcribe(self, pcm, *, language=None):
        self.calls += 1
        words = [Segment(0, 0.5, "hello")]
        return Transcript("hello", words, words, "en", 1.0)

    async def identity(self):
        return "fake"

    async def ready(self):
        return True


class Cleanup:
    async def clean(self, text, options):
        return f"{options.styling}: {text}"

    async def ready(self):
        return True


@pytest.fixture
def speech():
    return Speech()


@pytest.fixture
def client(tmp_path, speech):
    app = build_app(ready(Settings(data_dir=tmp_path)), scribe_factory=lambda: Scribe(speech, cleanup=Cleanup()))
    with TestClient(app) as client:
        yield client


def test_transcribe_answers_once_and_then_from_the_cache(client, speech):
    for _ in range(2):
        reply = client.post("/api/transcribe", content=WAV, headers=USER)
        assert reply.json() == {"text": "hello", "duration_s": 1.0, "model": "whisper"}
    assert speech.calls == 1
    assert client.get("/health").json() == {"ok": True, "ready": True}


def test_cleanup_and_request_options(client):
    reply = client.post("/api/transcribe?cleanup=true&styling=formal", content=WAV, headers=USER)
    assert reply.json()["text"] == "formal: hello" and reply.json()["cleaned"] is True
    post = lambda query: client.post("/api/transcribe?" + query, content=WAV, headers=USER)
    assert post("cleanup=true&styling=loud").status_code == 422
    assert post("model=moonshine").status_code == 422
    assert post("model=whisper").status_code == 200
    assert post("voice_gate=maybe").status_code == 422
    asked = post("voice_gate=true").json()
    assert asked["voice_gate"] is False  # no voice is enrolled


def test_uploads_need_a_user_and_real_audio(client):
    assert client.post("/api/files", content=WAV).status_code == 401
    assert client.post("/api/files", content=b"nope", headers=USER).status_code == 400
    assert client.post("/api/files", content=WAV, headers=USER).json()["duration_s"] == 1.0


def test_partial_transcript(client):
    reply = client.post("/api/transcribe-partial", content=WAV, headers=USER)
    assert reply.json() == {"text": "hello", "duration_s": 1.0, "model": "whisper"}


def test_admin_page_status_and_download(tmp_path, monkeypatch):
    pulled = []

    async def download(self):
        pulled.append(self._models_dir if hasattr(self, "_models_dir") else True)

    monkeypatch.setattr(Scribe, "download", download)
    with TestClient(build_app(ready(Settings(data_dir=tmp_path)))) as client:
        assert client.get("/health").json() == {"ok": True, "ready": False}
        assert client.get("/admin/").status_code == 200
        assert client.get("/admin/icon.png").status_code == 200
        items = {i["label"]: i["value"] for i in client.get("/admin/status", headers=PW).json()["items"]}
        assert items["Speech to text"] == "built-in Whisper" and items["Built-in model"] == "not downloaded"
        assert client.post("/admin/download").status_code == 401
        assert client.post("/admin/download", headers=PW).json()["ok"] is True and pulled
        keys = [s["key"] for s in client.get("/admin/settings", headers=PW).json()["settings"]]
        assert "ollama_url" in keys and "model" not in keys and "engine" not in keys
    


def test_setup_is_needed_before_the_api_opens(tmp_path):
    with TestClient(build_app(Settings(host="0.0.0.0", data_dir=tmp_path))) as client:
        assert client.get("/admin/state").json() == {"needs_setup": True}
        assert client.post("/api/transcribe", content=WAV, headers=USER).status_code == 403


async def test_saved_slots_swap_the_connectors(tmp_path):
    backends = Backends(tmp_path / "backends.json")
    selection = ScribeSelection(Settings(data_dir=tmp_path, ollama_url="http://ollama:1"), backends, None)
    scribe, remote, _ = await selection.current()
    assert isinstance(scribe._connector, WhisperConnector) and not remote
    assert isinstance(scribe._cleanup, OllamaCleanup) and scribe._cleanup._url == "http://ollama:1"
    assert (await selection.current())[0] is scribe  # one Scribe, so one shared inference slot
    backends.set("speech", "http://router:2", "t", "")
    backends.set("cleanup", "http://router:2", "t", "")
    swapped, remote, _ = await selection.current()
    assert isinstance(swapped._connector, HttpConnector) and isinstance(swapped._cleanup, HttpCleanup) and remote


async def test_voice_files_are_read_from_the_data_folder(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr("scuti_scribe.service.backend.VoiceGate", lambda folder, threshold: seen.append(folder))
    await ScribeSelection(Settings(data_dir=tmp_path), Backends(tmp_path / "b.json"), None).current()
    assert seen == [tmp_path]  # VoiceGate adds voice/ itself


def test_live_dictation_sends_partials_and_a_final(client, speech):
    with client.websocket_connect("/api/stream", headers=USER) as ws:
        for _ in range(3):  # more audio each pass, past the point where the agreed word is trimmed
            ws.send_bytes(b"\x01\x00" * 16000)
            assert ws.receive_json()["type"] == "partial"
        ws.send_text('{"type": "stop"}')
        final = ws.receive_json()
    assert final["type"] == "final" and final["text"].startswith("hello") and speech.calls == 4


@pytest.mark.parametrize("send", [
    lambda ws: ws.send_text("nope"),
    lambda ws: ws.send_bytes(b"\x01"),
])
def test_live_dictation_rejects_bad_input_without_details(client, send):
    with client.websocket_connect("/api/stream", headers=USER) as ws:
        send(ws)
        assert ws.receive_json() == {"type": "error", "message": "Audio or quota limit reached. Try a shorter dictation."}


def test_live_dictation_limits_and_releases_its_slot(client):
    for _ in range(3):  # capacity is 2: a leaked slot would close the third with 1013
        with client.websocket_connect("/api/stream", headers=USER) as ws:
            ws.send_bytes(b"\0" * 70000)
            assert ws.receive_json()["message"] == "Audio frame is too large."
