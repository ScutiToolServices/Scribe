# Scribe: without Docker, on Windows

One process on `127.0.0.1:29401`.

## Requirements

- uv (`winget install astral-sh.uv`) and ffmpeg.

## Start

`.env` is optional. Double-click `run.bat` and choose **Run**, then open `http://127.0.0.1:29401/admin/` and enter the
setup code from the console. By hand:

```bash
uv sync --extra builtin --extra service
uv run python -m scuti_scribe.service --dotenv
```

`--dotenv` loads `.env` from the folder you start in; a real environment variable wins.

## Check

Complete [admin setup](guide-web-ui.md#admin-setup), then press **Download built-in model**, then:

```bash
curl http://127.0.0.1:29401/health
```

`ready` turns `true` once the model is there.

## Stop

Ctrl+C. Do not run this and the Docker stack together: both use port 29401.
