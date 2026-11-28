# Scribe: Docker on this PC

Run Scribe in Docker Desktop on the machine you work on, so Armory and ember_api on it can reach it.

## Requirements

- Docker with Compose v2.
- A running STT_Whisper_Model or STT_Moonshine_Model service and a token for Scribe made on its `/admin/` page.
- The external `citadel_core` network, so Armory and ember_api can reach Scribe.

## Settings

In `.env` next to `docker-compose.yml` (copy `.env.example`):

| Variable | Default | Effect |
|---|---|---|
| `SERVICE_HOST` / `SERVICE_PORT` | `127.0.0.1` / `29401` | Listen address (Compose sets the host itself). |
| `SERVICE_BIND` | see `.env.example` | Docker only: the address the published port listens on. |
| `SERVICE_ADMIN_PASSWORD` | empty | Unlocks `/admin/`, where you make the callers' tokens, and turns token checks on for `/mcp` and `/api/*`. Required when `SERVICE_HOST` is not loopback. Empty = no page and no checks (loopback only). |

Everything else (limits, data folder, model connection) is set on the admin page. See `docs/guide-web-ui.md`.

## Start

```bash
docker compose up -d --build
curl http://127.0.0.1:29401/health
```

Then open `/admin/`, save at least one speech model connection under **Model services**, and press **Test connection**. Configure priority as described in the web UI guide.

## Updating

`docker compose up -d --build`. Settings, saved connections and stored data live in the data volume and survive it.

## Problems

| Symptom | Likely cause |
|---|---|
| Calls fail with "not connected" | No model service connection is saved on the admin page yet. |
| 401 | The caller sends no token in `X-Internal-Token`, or a wrong or revoked one. Make one on `/admin/`. |
| The service refuses to start | `SERVICE_HOST` is not loopback and `SERVICE_ADMIN_PASSWORD` is empty. |
