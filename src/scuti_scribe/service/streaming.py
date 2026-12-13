"""The live PCM transport over WebSocket. The package's LiveSession holds the audio and agrees on the words."""
from __future__ import annotations

import asyncio
import json
import time

from starlette.websockets import WebSocket, WebSocketDisconnect

from scuti_scribe.audio import PCM_BYTES_PER_SECOND
from scuti_scribe.errors import AudioRejected, ScribeError

from .service import ScribeService


async def _cancel(*tasks: asyncio.Task | None) -> None:
    """Stop what is still pending and collect its result so nothing is left unretrieved."""
    pending = [t for t in tasks if t is not None]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def serve_stream(ws: WebSocket, service: ScribeService, settings, voice_gate: bool | None = None) -> None:
    owner = ws.headers.get("x-requester-username", "").strip()
    if not owner:
        await ws.close(code=1008)
        return
    if not service.acquire_live():
        await ws.accept()
        await ws.close(code=1013)
        return
    key = object()
    receiving: asyncio.Task | None = None
    inflight: asyncio.Task | None = None
    try:
        await service.reserve(key, owner, 0)
        await ws.accept()
        session = await service.live(voice_gate, settings.stream_window_s)
        longest = min(150, settings.max_seconds)
        received = last_pass = 0  # bytes; the session trims its buffer, so it cannot be asked
        deadline = time.monotonic() + longest + settings.timeout_s

        def left() -> float:
            return max(0.001, deadline - time.monotonic())

        async def partial() -> None:
            text = await asyncio.wait_for(session.step(), left())
            await ws.send_json({"type": "partial", "text": text})

        # A pass runs beside the receive loop: a slow one must not stop audio being read, or the browser's
        # bounded queue overflows and it drops to periodic updates.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AudioRejected("Dictation time limit reached.")
            receiving = receiving or asyncio.ensure_future(ws.receive())
            done, _ = await asyncio.wait({receiving, *([inflight] if inflight else [])},
                                         timeout=min(settings.stream_idle_s, remaining),
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                raise TimeoutError
            if inflight in done:
                task, inflight = inflight, None
                task.result()  # a failed pass ends the stream now, not at the next frame
            if receiving not in done:
                continue
            message, receiving = receiving.result(), None
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is not None:
                if len(data) > settings.stream_max_frame_bytes:
                    await ws.send_json({"type": "error", "message": "Audio frame is too large."})
                    await ws.close(code=1009)
                    return
                received += len(data)
                if received > min(settings.max_bytes, longest * PCM_BYTES_PER_SECOND):
                    raise AudioRejected("That audio is too long.")
                await service.reserve(key, owner, received)
                session.append(data)
                if inflight is None and received - last_pass >= PCM_BYTES_PER_SECOND:
                    last_pass = received
                    inflight = asyncio.create_task(partial())
            else:
                text = message.get("text", "")
                if len(text) > 256:
                    raise AudioRejected("Invalid stream command.")
                try:
                    command = json.loads(text)
                except ValueError:
                    raise AudioRejected("Invalid stream command.") from None
                if not isinstance(command, dict) or command.get("type") != "stop":
                    raise AudioRejected("Invalid stream command.")
                if inflight is not None:  # let the running pass commit its words before the final one
                    await asyncio.wait_for(inflight, left())
                final = await asyncio.wait_for(session.finish(), left())
                await ws.send_json({"type": "final", "text": final})
                await ws.close()
                return
    except WebSocketDisconnect:
        pass
    except Exception as error:
        await _cancel(receiving, inflight)  # a pass still sending must not race the error message
        # Neither engine exception text nor temporary file paths cross this boundary.
        message = "Dictation timed out." if isinstance(error, TimeoutError) else "Dictation failed. Try again."
        if isinstance(error, ScribeError):
            message = "Audio or quota limit reached. Try a shorter dictation."
        if ws.application_state.name == "CONNECTED":
            await ws.send_json({"type": "error", "message": message})
        await ws.close(code=1008)
    finally:
        await _cancel(receiving, inflight)
        service.unreserve(key)
        service.release_live()
