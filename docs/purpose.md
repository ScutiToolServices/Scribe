# Purpose

**Kind:** audio → text

**Tags:** `cpu`, `mcp`, `http`, `websocket`, `streaming`, `ffmpeg`

| | |
|---|---|
| Input | An audio file (at most 25 MB and 150 s), or a stream of 16 kHz mono 16-bit PCM for live dictation. |
| Output | A transcript, optionally cleaned. The service deletes uploads and cached transcripts after 24 hours. |
| Needs | ffmpeg, and the built-in Whisper model once downloaded (or LocalRouter or a compatible server). Cleanup also needs Ollama with S1-mini, or a server. |
| Runs on | CPU. |

**Use for:** transcribing attached audio and live dictation, from your own code or an Ember or Citadel agent.
**Not for:** languages other than English with the built-in model, speaker labels.
