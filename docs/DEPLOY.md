# Deploying Cutsmith

## Architecture

```
            browser
               │ HTTPS
          ┌────▼────┐
          │  caddy  │  automatic certificates (optional: --profile https)
          └────┬────┘
          ┌────▼────┐   queue jobs    ┌────────┐   take jobs   ┌──────────┐
          │   web   │ ───────────────▶│ redis  │◀──────────────│ worker×N │  ffmpeg, AI planning
          │ FastAPI │ ◀─ job status ──│        │── status ────▶│          │
          └────┬────┘                 └────────┘               └────┬─────┘
               │                shared volume /data                  │
               └──────────── uploads, versions, settings ───────────┘
                                                                     │ HTTP (optional)
                                                          ┌──────────▼─────────┐
                                                          │ ollama (GPU box)   │
                                                          └────────────────────┘
```

- **web** answers the page and the API, and only queues work, so it stays responsive while videos render.
- **worker** runs analysis, planning and renders. Add more to render more videos at once.
- **redis** holds the queue and job status (survives web restarts).
- Without `REDIS_URL`, the web process runs jobs itself in threads: simplest, for one small server.

Speed work in this version (60 s 1080p clip, 4 CPU cores):

| Step | Before | Now |
|---|---|---|
| Analysis + timeline thumbnails | 13.6 s + thumbnails | 4.4 s |
| Preview + live edit view | 33.2 s | 20.3 s |
| Full-quality export | 54.2 s | 32.1 s |

Analysis decodes the video once for scenes and thumbnails, the sound once for pauses, loudness and the
waveform, and keyframes only for color, all at the same time. The preview and the live-view proxy render
together, and exports use the x264 `faster` preset (set `CUTSMITH_EXPORT_PRESET=medium` for slightly
smaller files).

## 1. A VPS (recommended)

Any Ubuntu server with Docker. 4 CPU cores / 8 GB RAM handles one render at a time comfortably.

```bash
git clone https://github.com/rishamm/cutsmith.git && cd cutsmith
```
```bash
cp .env.example .env && nano .env
```
Set at least `CUTSMITH_PASSWORD`. Then:
```bash
docker compose up -d --build
```
Open `http://SERVER_IP:8000`, sign in with any username and your password, then click the gear icon
(top right) and add your Gemini key.

### HTTPS with your domain
Point the domain's DNS A record at the server, set `DOMAIN=edit.example.com` in `.env`, set
`WEB_PORT=127.0.0.1:8000` so the app is only reachable through Caddy, then:
```bash
docker compose --profile https up -d
```

### More renders at once
About one worker per 4 cores:
```bash
docker compose up -d --scale worker=3
```
Workers on other machines work too: run the same image with `python -m cutsmith.worker`, the same
`REDIS_URL`, and the `/data` volume shared (for example over NFS).

## 2. Ollama as a separate service

Yes: Ollama runs as its own service and Cutsmith talks to it over HTTP.

- **Same server** (needs RAM; a GPU makes it practical):
  ```bash
  docker compose --profile ollama up -d
  ```
  ```bash
  docker compose exec ollama ollama pull qwen3:4b
  ```
  Then set the Ollama server in Settings to `http://ollama:11434`.
- **A separate GPU machine** (best): install Ollama there, start it with `OLLAMA_HOST=0.0.0.0 ollama serve`,
  pull a model, and put `http://GPU_MACHINE_IP:11434` in Settings. Ollama has no login, so allow port
  11434 only from your Cutsmith server (firewall or a private network such as Tailscale).

Small CPU-only servers will be slow or run out of memory with local models; use Gemini there.

## 3. Single-container hosts (Render, Railway, Fly.io)

Deploy the `Dockerfile` with a persistent disk mounted at `/data` and `CUTSMITH_PASSWORD` set.
Jobs run inside the web process. To split web and workers there, add a managed Redis, set
`REDIS_URL` on both services, and start the worker service with `python -m cutsmith.worker`
(the disk must be shared between them, which some hosts don't allow; a VPS is simpler).

## Settings and keys

- Keys can come from `.env` or from the Settings window. Values saved in Settings win; removing one
  falls back to `.env`.
- Saved keys live in `/data/settings.json` (readable by the app user only) and are never sent back to
  the browser in full.
- On a public address the Settings window refuses changes until `CUTSMITH_PASSWORD` is set.

## Environment variables

| Variable | Default | What |
|---|---|---|
| `CUTSMITH_PASSWORD` | none | Password for the whole app (required when public) |
| `REDIS_URL` | none | Turns on the queue and separate workers |
| `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` | none | AI keys (or add them in Settings) |
| `CUTSMITH_PLANNER` | auto | Default planner |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `WEB_CONCURRENCY` | 1 (2 in compose) | Web processes (only with Redis) |
| `CUTSMITH_WORKERS` | 2 | Job threads when running without Redis |
| `CUTSMITH_EXPORT_PRESET` / `CUTSMITH_PREVIEW_PRESET` | `faster` / `veryfast` | Encoder speed |
| `CUTSMITH_MAX_UPLOAD_MB` | 8192 | Upload size limit |

## Backups
Back up the `data` volume (projects and settings):
```bash
docker run --rm -v cutsmith_data:/data -v "$PWD":/backup alpine tar czf /backup/cutsmith-data.tgz -C /data .
```
