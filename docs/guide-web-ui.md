# Scribe: the admin web UI

Open `http://127.0.0.1:29401/admin/`. On first run, enter the setup code from the startup log and choose an admin password; afterwards sign in with it to manage status, model backends and settings. Public request authentication remains separate from that admin password.

## Navigation

Use the tabs below the service name to open each admin page. The URL hash links directly to a tab, and browser Back and Forward work between tabs. Use the theme control at the bottom of the page to choose **System**, **Light** or **Dark**.

| Page | What it does |
|---|---|
| Overview (`#overview`) | Live service readiness, request counts by requester since restart, service details and caller tokens |
| Playground (`#playground`) | Real public API requests with a caller token and requester username |
| Access tokens (`#tokens`) | Create and revoke caller tokens |
| Model connections (`#backends`) | Test and save model slots and named connections |
| Runtime & settings (`#settings`) | Edit saved options and reset them to their environment defaults |
| Usage (`#usage`) | Calls, errors and average time per requester since this process started |
| Connections (`#connect`) | Caller addresses, routes and Copy buttons |

## Model connections

Two slots. **Speech to text**: nothing saved runs the built-in Whisper model. **Transcript cleanup**: nothing saved
cleans with S1-mini on the Ollama in the settings. To use another model, choose a saved connection or **Another
address**, choose the API (OpenAI and Anthropic need a model name and may leave the address blank), enter the address and token, then **Test connection** and **Save**.
Changes apply to the next call. Credentials are stored in the state folder and never returned.

**Download built-in model** (under service details) fetches the Whisper weights once; no request downloads them.

## Runtime & settings and Usage

Saved settings override environment defaults. **Reset** removes an option's saved value. Options marked restart apply after the service restarts; the other options apply live. Usage is kept in memory and resets when the process restarts.

## Access tokens

**Access tokens** makes one token per caller (Armory, another service). Enter a name, optionally a calls-per-minute limit and an expiry in days, and press **Create token**. The token is shown once: copy it into the caller's configuration (for Armory, the extension's `X-Internal-Token` header). **Revoke** cuts a caller off at once. Tokens are stored as hashes in `tokens.json` beside `settings.json`. The admin page uses the admin password, not a caller token.

## Connections

**Connections** lists the addresses other services can use: the address you opened the page with, the same PC (`127.0.0.1`), and a Docker container calling this PC (`host.docker.internal`), then every endpoint with its method and a **Copy** button. Calls need a token from **Access tokens** in `X-Internal-Token`; HTTP routes also need `X-Requester-Username`.

## Try it: send a real request

1. Sign in to `/admin/` and open **Playground**.
2. The token field is already filled with a temporary caller token made for this admin session, and the requester username has a default. To test another caller, replace the token with one made on **Access tokens**. Never use the admin password or a model-connection token.
3. Choose an operation, complete its labeled fields and send it. Requests go to this service's public route, with the same token scope, rate/admission limits and cache as a separate client.
4. Read the HTTP status, elapsed time and response. NDJSON/SSE text appears while it arrives; JSON is formatted. HTTP errors, including 401, 422, 429 and 503, keep their response body visible. Use **Cancel** to abort an active request.
5. Copy the curl equivalent to repeat the request elsewhere. The token is always a placeholder; fill it locally. For an upload, provide the indicated input file. Multi-step operations show their follow-up request too.

The public token is held only in memory. The playground does not persist it in browser storage, put it in a URL, log it or include it in curl. Sign out or reset the panel to clear it. The existing admin sign-in is separate. A playground run consumes normal service quotas and can generate retained files where the public API normally does so; cancelling the browser fetch does not promise to undo work already accepted by a backend.

The browser caps uploads at **10 MiB**, displayed text at **256 KiB**, and binary audio/image responses at **32 MiB**. Server limits still apply and may be lower. Media uses bounded Blob URLs, revoked when replaced or cleared. Text is rendered as text, never executed as HTML. Audio players become available after the bounded audio download finishes. No new environment setting is needed.

### This service's request

Enter the requester username and upload encoded audio. The panel posts its bytes to `POST /api/transcribe` with `X-Requester-Username` and `X-Filename`, then displays the JSON transcript. Scribe applies its ffmpeg decoding, duration/byte caps, per-user quota, cached transcription and retention behavior. This upload playground does not start a live dictation WebSocket.

The public token is sent only in `X-Internal-Token`. The requester username is sent in `X-Requester-Username` and determines ownership and quota. Admin requests continue to use `X-Admin-Password`. The shared tool page learns its service-specific playground descriptor from authenticated admin status metadata. The page files ship inside `scuti_tool_common`.
