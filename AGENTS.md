# Scribe

Speech to text: the package `scuti_scribe` and the service `scuti_scribe.service` (HTTP, WebSocket and MCP, port 29401,
registered in Citadel's Armory as the `scribe` extension).

## Agent instructions
This file is the one instruction file for every coding agent; `CLAUDE.md` only imports it (`@AGENTS.md`). Edit this file, never `CLAUDE.md`.

## Commands (from this folder, managed by uv)
- Install: `uv sync --extra builtin --extra service` (on this machine set `UV_CACHE_DIR=D:/.uv-cache`)
- Test: `uv run --extra builtin --extra service pytest -q`
- Run: `run.bat run`, or `uv run python -m scuti_scribe.service --dotenv`

## Rules
- Follow the workspace skill `tool-service-build`: two build outputs, one built-in model per job, swappable connectors.
- Speech logic lives in the package (`src/scuti_scribe/`). The service adds only HTTP, MCP, WebSocket, settings and storage. The package never imports the service.
- Admin page, tokens, live settings and saved connections come from `scuti_tool_common` (pinned commit in `pyproject.toml`). Never copy its files here; change them there and move the pin.
- Model libraries, numpy and onnxruntime are optional extras: import them only inside functions.
- Nothing downloads during a request. Weights go to `<state folder>/models/whisper` through the admin button.
- Slots `speech` and `cleanup`: nothing saved means built-in (Whisper; S1-mini on Ollama); a saved address means the HTTP connector, or the connector of its API (speech: OpenAI; cleanup: OpenAI, Anthropic).
- One `Scribe` per connector configuration, so its inference slot is shared by files, previews and dictation.
- Live dictation never commits the newest word of a pass (it may be half spoken). A slow pass must not stop audio being read.
- Error messages hold no paths, addresses, tokens or exception text. Never read or print `.env`.
- Blocking IO runs through `asyncio.to_thread`; ffmpeg is an asyncio subprocess, bounded and killable.
- The admin password is set on first run with a setup code from the log (`admin.db`, hashed). `/api` and `/mcp` answer 403 before that, then need a caller token. `run.bat` resets a lost password.
- `SERVICE_INTERNAL_TOKEN_FILE` (optional) names a file shared with Citadel. The token in it is accepted like a caller token, never before setup.
- Behaviour changes update `README.md`, `deployment.md`, `docs/`, `.env.example`, this file and `CHANGELOG.md` together.
- Commit with `214214011+scutiii2@users.noreply.github.com`. Publish with `python tools/publish_live.py` only when asked.
