# Purpose

**Kind:** audio → text

**Tags:** `cpu`, `mcp`, `http`, `websocket`, `streaming`, `ffmpeg`

| | |
|---|---|
| Input | An uploaded audio file (mp3, wav, m4a, ogg, flac or webm; at most 25 MB and 150 s) through `POST /api/files`, or a stream of 16 kHz mono signed 16-bit PCM over the `WS /api/stream` dictation socket. |
| Output | A transcript: `tool_scribe_transcribe` returns text, used model and optional timestamps; `POST /api/transcribe` returns `{text, duration_s, model}`; the socket sends `partial` and `final` text. Uploads and transcripts are deleted after 24 hours. |
| Needs | A connection to `STT_Whisper_Model` or `STT_Moonshine_Model`. Scribe tries connected models in priority order; with none connected, transcription fails. |
| Runs on | CPU. Holds no model; ffmpeg decodes uploads to PCM. |

**Use for:** transcribing attached audio and live dictation in Ember or Citadel.
**Not for:** cleaning up the transcript (see `STC_S1Mini_Model`), languages other than English with the default model, speaker labels.
