# Scribe

Speech to text (English), built two ways from one repository:

| Output | Import | What it is |
|---|---|---|
| Package | `scuti_scribe` | File transcription, live dictation, cleanup, the main-voice gate and connectors |
| Service | `scuti_scribe.service` | HTTP, WebSocket and MCP on port 29401, admin page, tokens, stored uploads, Docker |

The built-in models are [Whisper base.en](https://github.com/ScutiModelLibraries/scuti_stt_whisper) on the CPU and, only
when a transcript is to be cleaned, S1-mini through Ollama. Either can be swapped for LocalRouter or a compatible server, or OpenAI; cleanup can
also use Anthropic. OpenAI speech to text needs a model that returns word timings (`whisper-1`).

Python 3.12 or newer, and `ffmpeg`.

## Package

```bash
uv add "scuti-scribe[builtin] @ git+https://github.com/ScutiToolServices/Scribe.git"
```

```python
import asyncio

from scuti_scribe import Scribe


async def main() -> None:
    scribe = Scribe(models_dir="models")
    await scribe.download()  # once; transcribing never downloads by itself
    result = await scribe.transcribe("meeting.mp3")
    text, note = await scribe.clean(result.text)  # raw text plus a note when cleanup is not available
    print(text, note)


asyncio.run(main())
```

Live dictation takes 16 kHz mono 16-bit PCM:

```python
session = scribe.live()
session.append(pcm)          # as audio arrives
print(await session.step())  # the text so far
print(await session.finish())
```

Other models come in through connectors:

```python
from scuti_scribe import HttpCleanup, HttpConnector, Scribe

scribe = Scribe(HttpConnector("http://127.0.0.1:29656", token="..."),
                cleanup=HttpCleanup("http://127.0.0.1:29656", token="..."))
```

Errors are `AudioRejected` and `EngineFailed`, both subclasses of `ScribeError`. Cleanup needs `s1-mini:f16` already
imported into Ollama; it is never pulled.

## Run the service

1. Nothing to configure: `.env` is optional and holds no password.
2. `run.bat run` (or `uv sync --extra builtin --extra service`, then `uv run python -m scuti_scribe.service --dotenv`).
3. Open `http://127.0.0.1:29401/admin/`, enter the setup code from the startup log, choose an admin password, press **Download built-in model**, and make a token under **Access tokens**.

## Admin page

Sign in at `http://127.0.0.1:29401/admin/` with the password you chose at first run. It downloads the built-in model, makes access tokens, saves model connections, edits settings, shows usage and sends test requests. See the [web UI guide](docs/guide-web-ui.md) for each card and [admin setup](docs/guide-web-ui.md#admin-setup) for `reset-password`.

### Tools and routes

| Call | Purpose |
|---|---|
| `tool_scribe_transcribe` | Transcribe an uploaded file by `file_id`; optional timestamps, cleanup and main-voice gate. |
| `POST /api/files` | Upload audio, get a `file_id`. |
| `POST /api/transcribe` | Upload and transcribe: `{text, duration_s, model}`. `?cleanup=true&styling=&structure=&context=`, `?voice_gate=`. |
| `POST /api/transcribe-partial` | Transcribe a snapshot without keeping it. |
| `WS /api/stream` | Live dictation: PCM in, `{type: partial or final, text}` out; send `{"type": "stop"}` to finish. |
| `GET /health` | No token. `ready` is false until the model is downloaded or a server is reachable. |

`/mcp` and `/api/*` need a token in `X-Internal-Token`; HTTP and WebSocket routes also need `X-Requester-Username`.

A program that shares a volume with the container can use one shared token instead: set `SERVICE_INTERNAL_TOKEN_FILE` to a path. The service writes a random token there on first start and accepts it in `X-Internal-Token` after admin setup, with no rate limit. It is not listed on the admin page. Citadel uses this.

### Settings

| Variable | Default | Purpose |
|---|---|---|
| `SERVICE_HOST` / `SERVICE_PORT` | `127.0.0.1` / `29401` | Listen address. |
| `SERVICE_DATA_DIR` | `.data` in the working folder | Settings, tokens, weights, uploads and voice files. |
| `SERVICE_OLLAMA_URL` | empty (`http://127.0.0.1:11434`) | Ollama used for cleanup. |
| `SERVICE_MAX_SECONDS` / `SERVICE_TIMEOUT_S` | `150` / `110` | Longest audio; transcription time limit. |
| `SERVICE_MAX_BYTES` | 25 MB | Largest upload. |
| `SERVICE_TTL_HOURS` / `SERVICE_QUOTA_MB` | `24` / `200` | How long uploads are kept; storage per user. |
| `SERVICE_CONCURRENCY` / `SERVICE_STREAM_CAPACITY` | `1` / `2` | Transcriptions at once; dictation streams. |
| `SERVICE_STREAM_WINDOW_S` / `SERVICE_STREAM_IDLE_S` | `30` / `15` | Dictation audio window; idle timeout. |
| `SERVICE_VOICE_GATE` / `SERVICE_VOICE_GATE_THRESHOLD` | off / `0.4` | Keep only the enrolled voice. |
| `SERVICE_FFMPEG` | `ffmpeg` | ffmpeg program. |

All but the first three can also be changed on the admin page.

### Main-voice gate

Install the `voice` extra (Docker: `VOICE=1`), put a speaker model at `<data>/voice/speaker.onnx` (you supply it; it is
never downloaded), then enrol a voice with `python tools/enroll_voice.py recording.wav`. A request can pass
`voice_gate` to turn it on or off.

## Upgrading from 1.x

- Moonshine and the speech-engine priority list are gone. `model=moonshine` is refused.
- Saved `whisper`, `moonshine` and `s1mini` connections are ignored. With nothing saved, Scribe runs its own model
  once you download it.
- Start with `python -m scuti_scribe.service` instead of `python -m src.run`. The default data folder is `.data` in the
  folder you start in.

## Tests

```bash
uv run --extra builtin --extra service pytest -q
```

## Documentation

- [Purpose](docs/purpose.md)
- [Deployment](deployment.md)
- [Changelog](CHANGELOG.md)
- [Docker on this PC](docs/guide-docker-same-device.md)
- [Docker on another machine](docs/guide-docker-deployment-device.md)
- [Run without Docker](docs/guide-no-docker-same-device.md)
- [Web UI](docs/guide-web-ui.md)
