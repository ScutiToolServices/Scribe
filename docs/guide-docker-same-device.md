# Scribe: Docker on this PC

## Requirements

- Docker with Compose v2.

## Settings

For optional startup overrides, copy `.env.example` to `.env` beside `docker-compose.yml`:

| Variable | Default | Effect |
|---|---|---|
| `SERVICE_PORT` / `SERVICE_BIND` | `29401` / `0.0.0.0` | Published port and the address it listens on. |
| `BUILTIN` | `1` | `0` builds without the built-in model; connect a server instead. |
| `VOICE` | `0` | `1` adds the main-voice gate. |

Everything else is set on the admin page. See [guide-web-ui.md](guide-web-ui.md).

## Start

```bash
docker compose up -d --build
curl http://127.0.0.1:29401/health
```

Complete [admin setup](guide-web-ui.md#admin-setup), then press **Download built-in model**, and make tokens for your callers. Cleanup uses Ollama on this PC
(`http://host.docker.internal:11434`). To use LocalRouter instead, save `http://host.docker.internal:29656` and its
token under **Model connections**.

## Updating

`docker compose up -d --build`. Settings, the downloaded model, connections and uploads live in the data volume.

## Problems

| Symptom | Likely cause |
|---|---|
| Transcribing fails, `ready` is false | The built-in model is not downloaded, or the connected server cannot be reached. |
| The transcript comes back uncleaned | Ollama is not reachable or has no `s1-mini:f16`. |
| 403 on `/api` or `/mcp` | Complete [admin setup](guide-web-ui.md#admin-setup) first. |
| 401 | No token in `X-Internal-Token`, or a wrong or revoked one. |
| Every call answers 403 | First-run setup is not done. Open `/admin/`, enter the setup code from the startup log and choose an admin password. |
