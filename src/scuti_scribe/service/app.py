"""The Scribe server: one MCP tool, an audio upload route, a live-dictation WebSocket and a health check."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.websockets import WebSocket
from starlette.routing import WebSocketRoute

from scuti_tool_common.admin import Backends, Slot, Usage, register, mount_admin
from scuti_tool_common.identity import owner_from_context
from scuti_tool_common.middleware import TokenMiddleware
from scuti_tool_common.runtime import Config
from scuti_tool_common.tokens import TokenStore

from scuti_scribe import CleanupOptions, Scribe
from scuti_scribe.errors import AudioRejected, EngineFailed, ScribeError

from .backend import SPEECH_SLOT, CLEANUP_SLOT, SPEECH_APIS, CLEANUP_APIS, probe_cleanup, probe_speech, ScribeSelection
from .config import Settings
from .contract import SegmentOut, TranscribeResult
from .errors import FileNotFound, IdentityRequired, QuotaExceeded
from .options import live as live_settings, make_config
from .service import ScribeService
from .store import AudioStore
from .streaming import serve_stream

ICONS_DIR = Path(__file__).parent / "icons"   # this service's own icon overrides

INSTRUCTIONS = (
    "Speech to text (English). The user attaches an audio file in chat; the question then contains a line "
    "'[Audio file_id: ...]'. Call tool_scribe_transcribe with that file_id to get the transcript."
)

CONNECT = {
    "host": "scribe",
    "port": 29401,
    "paths": [
        {"label": "MCP, for Armory", "method": "POST", "path": "/mcp"},
        {"label": "Upload audio", "method": "POST", "path": "/api/files"},
        {"label": "Transcribe", "method": "POST", "path": "/api/transcribe"},
        {"label": "Partial transcript", "method": "POST", "path": "/api/transcribe-partial"},
        {"label": "Live dictation", "method": "WS", "path": "/api/stream"},
        {"label": "Health, no token", "method": "GET", "path": "/health"},
    ],
}

PLAYGROUND = {"operations": [{
    "label": "Transcribe", "route": "/api/transcribe", "method": "POST", "encoding": "raw", "response": "json",
    "fields": [
        {"key": "X-Requester-Username", "label": "Requester username", "type": "text", "location": "header",
         "required": True, "default": "playground"},
        {"key": "file", "label": "Audio file", "type": "file", "required": True, "accept": "audio/*"},
    ],
}]}


def flag(value: str | None):
    """?voice_gate=: True/False for true/false (also 1/0, on/off), None when absent, "bad" for anything else."""
    if value is None or value == "":
        return None
    return {"true": True, "1": True, "on": True, "false": False, "0": False, "off": False}.get(value.lower(), "bad")


def build_app(
    settings: Settings,
    scribe_factory: Callable[[], Scribe] | None = None,
    config: Config | None = None,
) -> Starlette:
    """Build the service. A zero-argument factory can supply a Scribe for this app instance."""
    if settings.exposed_without_auth:
        raise ValueError("Scribe refuses to start: an exposed bind requires SERVICE_ADMIN_PASSWORD.")
    if not settings.admin_password.strip():
        config = None
    elif config is None:
        config = make_config(settings)
    base, settings = settings, live_settings(settings, config)
    backends = Backends(base.state_dir / "backends.json")
    tokens = TokenStore(base.state_dir / "tokens.json", "scribe_")
    usage = Usage()
    selection = ScribeSelection(settings, backends, scribe_factory)
    store = AudioStore(base.audio_dir, lambda: settings.ttl_seconds, lambda: settings.quota_bytes)
    service = ScribeService(settings, selection, store)
    mcp = FastMCP(name="scribe", instructions=INSTRUCTIONS, host=settings.host, port=settings.port)

    @mcp.tool(
        meta={"keywords": ["transcribe", "speech to text", "stt", "audio", "dictation"],
              "display_label": "Transcribing audio"},
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def tool_scribe_transcribe(
        file_id: Annotated[str, Field(description="The file_id from the '[Audio file_id: ...]' line of the user's attachment.")],
        timestamps: Annotated[bool, Field(description="Also return per-segment start and end times.")] = False,
        cleanup: Annotated[bool, Field(description="Clean the text: drop filler words, fix punctuation and casing. Needs a cleanup service; timestamps stay as transcribed.")] = False,
        styling: Annotated[Literal["casual", "semi-casual", "semi-formal", "formal"],
                           Field(description="Tone of the cleaned text.")] = "semi-formal",
        structure: Annotated[Literal["prose", "lists"],
                             Field(description="Cleaned text as prose or as lists.")] = "prose",
        context: Annotated[Literal["general", "email"],
                           Field(description="Where the text goes: 'email' for an email, else 'general'.")] = "general",
        voice_gate: Annotated[bool | None,
                              Field(description="Keep only the main (enrolled) voice: true silences other voices, false leaves the audio as it is, omitted follows the service setting. Needs a voice set up on the service; without it the result says it was skipped.")] = None,
        model: Annotated[str | None,
                         Field(description='Speech model: "whisper" or omit; anything else is rejected.')] = None,
        ctx: Context = None,
    ) -> TranscribeResult:
        """Transcribe an attached English audio file to text. The file belongs to the asking user and expires
        after 24 hours. Returns the transcript, the duration and a summary."""
        model = model or None
        if model not in (None, "whisper"):
            raise ToolError("model must be whisper.")
        try:
            owner = owner_from_context(ctx)
            cleanup_options = None
            if cleanup:
                cleanup_options = CleanupOptions(styling=styling, structure=structure, context=context)
            async with usage.track(owner, "transcribe"):
                return await service.transcribe(
                    owner, file_id, timestamps, cleanup_options, voice_gate, model
                )
        except ScribeError as error:
            raise ToolError(str(error)) from error

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        try:
            async with asyncio.timeout(4.5):
                scribe, _, _ = await selection.current()
                ready = bool(await scribe.ready())
        except (EngineFailed, OSError, TimeoutError):
            ready = False
        return JSONResponse({"ok": True, "ready": ready})

    @mcp.custom_route("/api/files", methods=["POST"])
    @mcp.custom_route("/api/transcribe", methods=["POST"])
    async def upload(request: Request) -> Response:
        owner = request.headers.get("x-requester-username", "").strip()
        if not owner:
            return JSONResponse({"error": "identity_required"}, status_code=401)
        data = await request.body()
        if len(data) > settings.max_bytes:
            return JSONResponse({"error": "too_large"}, status_code=413)
        filename = request.headers.get("x-filename", "audio").replace("\\", "/").rsplit("/", 1)[-1][:255] or "audio"
        query = request.query_params
        model = query.get("model") or None
        if request.url.path == "/api/transcribe" and model not in (None, "whisper"):
            return JSONResponse({"error": "bad_model", "message": "model must be whisper."}, status_code=422)
        cleanup_options = None
        if query.get("cleanup") == "true":
            try:
                cleanup_options = CleanupOptions(
                    styling=query.get("styling", "semi-formal"),
                    structure=query.get("structure", "prose"),
                    context=query.get("context", "general"),
                )
            except ValueError:
                return JSONResponse({"error": "bad_cleanup", "message": "Unknown styling, structure or context."}, status_code=422)
        voice_gate = flag(query.get("voice_gate"))
        if voice_gate == "bad":
            return JSONResponse({"error": "bad_voice_gate", "message": "voice_gate must be true or false."}, status_code=422)
        try:
            stored, expires_at = await service.upload(owner, filename, data)
            if request.url.path == "/api/transcribe":
                async with usage.track(owner, "transcribe"):
                    result = await service.transcribe(owner, stored.file_id, False, cleanup_options, voice_gate, model)
                body = {"text": result.text, "duration_s": result.duration_s, "model": result.model}
                if cleanup_options:
                    body["cleaned"] = result.cleaned
                if voice_gate is not None:
                    body["voice_gate"] = result.voice_gate
                return JSONResponse(body)
        except QuotaExceeded as error:
            return JSONResponse({"error": error.code, "message": str(error)}, status_code=413)
        except AudioRejected as error:
            return JSONResponse({"error": error.code, "message": str(error)}, status_code=400)
        except EngineFailed as error:
            return JSONResponse({"error": error.code, "message": str(error)}, status_code=503)
        except IdentityRequired:
            return JSONResponse({"error": "identity_required"}, status_code=401)
        return JSONResponse({
            "file_id": stored.file_id, "duration_s": round(stored.duration_s, 1),
            "size_bytes": stored.size_bytes, "expires_at": expires_at,
        })

    @mcp.custom_route("/api/transcribe-partial", methods=["POST"])
    async def partial(request: Request) -> Response:
        owner = request.headers.get("x-requester-username", "").strip()
        if not owner:
            return JSONResponse({"error": "identity_required"}, status_code=401)
        model = request.query_params.get("model") or None
        if model not in (None, "whisper"):
            return JSONResponse({"error": "bad_model", "message": "model must be whisper."}, status_code=422)
        if not service.acquire_partial():
            return JSONResponse({"error": "stream_capacity", "message": "Dictation is busy. Try again."}, status_code=503)
        try:
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > settings.max_bytes:
                    return JSONResponse({"error": "too_large"}, status_code=413)
            voice_gate = flag(request.query_params.get("voice_gate"))
            if voice_gate == "bad":
                return JSONResponse({"error": "bad_voice_gate", "message": "voice_gate must be true or false."}, status_code=422)
            async with usage.track(owner, "partial"):
                text, duration, used = await service.partial(owner, bytes(data), voice_gate, model)
            return JSONResponse({"text": text, "duration_s": duration, "model": used})
        except QuotaExceeded:
            return JSONResponse({"error": "quota_exceeded", "message": "Your audio storage is full."}, status_code=413)
        except AudioRejected:
            return JSONResponse({"error": "audio_rejected", "message": "That audio cannot be transcribed."}, status_code=400)
        except EngineFailed as error:
            return JSONResponse({"error": error.code, "message": str(error)}, status_code=503)
        except Exception:
            return JSONResponse({"error": "engine_failed", "message": "Transcription failed. Try again."}, status_code=503)
        finally:
            service.release_partial()

    async def stream(websocket: WebSocket) -> None:
        owner = websocket.headers.get("x-requester-username", "").strip()
        model = websocket.query_params.get("model") or None
        if model not in (None, "whisper"):
            await websocket.close(code=1008, reason="bad_model")
            return
        gate = flag(websocket.query_params.get("voice_gate"))
        gate = None if gate == "bad" else gate
        if not owner:
            await serve_stream(websocket, service, settings, gate)
            return
        async with usage.track(owner, "dictation"):
            await serve_stream(websocket, service, settings, gate)

    async def status() -> list[dict[str, str]]:
        speech = await backends.call(backends.get, SPEECH_SLOT)
        cleanup = await backends.call(backends.get, CLEANUP_SLOT)
        return [
            {"label": "Speech to text", "value": "connected server" if speech else "built-in Whisper"},
            {"label": "Built-in model", "value": "downloaded" if await selection.downloaded() else "not downloaded"},
            {"label": "Transcript cleanup", "value": "connected server" if cleanup else "Ollama"},
        ]

    async def download_builtin() -> None:
        scribe = await selection.builtin()
        await scribe.download()

    if config is not None:
        register(
            mcp,
            connect=CONNECT,
            service="Scribe",
            admin_password=base.admin_password,
            usage=usage,
            backends=backends,
            tokens=tokens,
            status=status,
            playground=PLAYGROUND,
            slots=[
                Slot(SPEECH_SLOT, "Speech to text",
                     "Empty runs the built-in Whisper model. Or a LocalRouter (or compatible) or OpenAI "
                     "(a model with word timings, such as whisper-1).",
                     probe_speech, "http://127.0.0.1:29656", apis=SPEECH_APIS),
                Slot(CLEANUP_SLOT, "Transcript cleanup",
                     "Empty cleans with S1-mini on Ollama (see the Ollama address setting). Or a LocalRouter, OpenAI or Anthropic.",
                     probe_cleanup, "http://127.0.0.1:29656", apis=CLEANUP_APIS),
            ],
            download=download_builtin,
            config=config,
        )

    app = mcp.streamable_http_app()
    session_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Starlette):
        await selection.initialize()
        await asyncio.to_thread(store.sweep)
        async with session_lifespan(application) as state:
            yield state

    app.router.lifespan_context = lifespan
    if config is not None:
        mount_admin(app, override_dir=ICONS_DIR)
    app.router.routes.append(WebSocketRoute("/api/stream", stream))
    app.add_middleware(TokenMiddleware, tokens=tokens if base.admin_password.strip() else None)
    return app
