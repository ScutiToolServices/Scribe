# Scribe: without Docker, on Windows

Run Scribe directly with Python: one process, no load balancer, listening on `127.0.0.1:29401`.

## Requirements

- Windows with uv (`winget install astral-sh.uv`) and ffmpeg.
- A running STT_Whisper_Model or STT_Moonshine_Model service and a token for Scribe made on its `/admin/` page.

## Start

`run.bat` loads `.env` in this folder (copy `.env.example`) through `--dotenv` and prints the names it loaded, never the values; a real environment variable wins over it. A plain `uv run python -m src.run` does not read `.env`. The variables are listed under Settings in [guide-docker-same-device.md](guide-docker-same-device.md#settings); the ones that name Docker or Compose do not apply here.

Double-click `run.bat`, or run it in a terminal from `Scribe\`. Choose **1 Run the service** in the menu, or run `run.bat run` to skip the menu. It runs `uv sync` to create or update `.venv`, then starts `python -m src.run`.

```bash
uv sync
uv run python -m src.run
```

## Check

```bash
curl http://127.0.0.1:29401/health
```

Then open `/admin/`, save at least one speech model connection under **Model services**, and press **Test connection**. Configure priority as described in the web UI guide.

## Stop

Ctrl+C in the terminal. Do not run this and the Docker stack together: both use port 29401.

## Tests

```bash
uv run pytest -q
```

The dependency-free admin browser check needs Node.js 22 or newer and an installed Chromium browser. Set `CHROMIUM_PATH` to its executable if it is not found in the Playwright cache. Run from this service's folder:

```bash
node tests/admin_shell_browser.cjs
```

It uses synthetic HTTP fixtures; a running service or model is not required.
