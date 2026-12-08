# Cutsmith (prototype)

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/rishamm/cutsmith)

Prompt-driven video editing: describe the edit, get a cut, reframed, color-graded video.
It edits existing footage only (no generation). The R&D report is in [`docs/RESEARCH.md`](docs/RESEARCH.md).

```
brief + footage ──▶ analyze ──▶ planner (Claude or offline rules) ──▶ EditPlan JSON ──▶ ffmpeg render
                    silences      "senior editor & colorist"           (diffable,        + .cube LUT
                    scenes                                              reusable)
                    exposure/cast
                    loudness
```

## Setup
Requires Python 3.10+ and ffmpeg.

```bash
pip install -r requirements.txt
```

To use the Claude planner, authenticate. Without credentials it falls back to the offline keyword planner.

```bash
ant auth login   # or set ANTHROPIC_API_KEY
```

## Web app
```bash
python -m cutsmith.web
```
Then open http://localhost:8000. It's laid out like a standard video editor: tools on the left, the preview in
the middle, a multi-track timeline at the bottom (video with thumbnails, text, color, audio waveform) and
**Export** at the top right.

- **Instant edits**: simple requests ("make the text red", "vertical", "black and white", "2x speed", "mute",
  `title "Day 1" at the end`) are applied to the timeline at once, with no AI call and no render
  (`cutsmith/quick.py`). Anything it doesn't fully understand goes to the AI planner.
- **AI edit**: describe the edit and pick a planner; each result becomes a version. "Change the current version"
  has the planner revise it instead of starting over.
- **By hand**: split (`S`), delete (`Del`), trim clip edges, add and drag text (`T`), pick looks and grade sliders,
  crop to 9:16 / 1:1 / 4:5, change speed, fades, mute, loudness and pause removal. Changes play back instantly
  (live WebGL grade with the same LUT math as the render, and the cuts are skipped during playback); undo and redo
  with `Ctrl+Z` / `Ctrl+Shift+Z`. **Render changes** saves them as a new version.
- **Pro tools**:
  - **Captions**: auto-transcribed (Gemini key, or local `faster-whisper` if installed). Click a line to fix
    a word. Pick position, size, color, words per line, box and UPPERCASE. Captions follow every cut and
    speed change.
  - **Music**: upload a track; it loops under the video and ducks automatically when someone speaks.
  - **Voice cleanup**: volume, noise removal and voice enhance.
  - **Logo / image overlays**: corner, size and opacity.
  - **Text**: sans, serif or mono, any color, outline, and fade / pop / slide-up animations.
  - **Framing**: crop, blurred background or black bars for 9:16 / 1:1 / 4:5.
  - **Effects**: zoom, mirror, sharpen and stabilize.
  - **Export**: MP4, WebM or GIF at full, 4K, 1080p, 720p or 480p, 24–60 fps, with high, standard or small quality.
  - All of it is also available by prompt ("add captions", "blur the background", "remove background
    noise"), mostly as instant edits.
- **Timeline tools**:
  - **Multiple clips**: add more videos in Media → Add clips. They join the end of the timeline; videos
    with a different shape are letterboxed. Reorder, duplicate, split and trim clips freely.
  - **Transitions** between clips: crossfade, fade through black or white, dissolve, wipe, slide, zoom,
    circle, blur and pixelate (click the dot between two clips, or ask "crossfade between clips").
  - **Clip speed and speed ramps**: give any clip its own speed (0.2–5×) and ease into or out of it for
    slow-motion hits.
  - **Camera keyframes**: animated zoom and pan (Ken Burns, punch-ins) in Format → Camera motion, or ask
    "slow zoom in".
  - The live preview uses the same timing as the render, so cuts, speeds and transitions line up.
- **Stop** cancels a running AI plan or render at any time.
- **Settings** (gear icon): add a Gemini or Claude key, point to an Ollama server, pick the default planner.
  Keys stay on the server and are shown masked. Missing keys, rate limits and planner errors show an alert
  with a link to Settings.
- **Rendered** view plays the final preview; **Export** renders full quality and offers the video, the `.cube` LUT
  and the plan. 👍/👎 and your manual changes feed the training-data logs.

Uploads are sent in 8 MB pieces with automatic retries, so large files work through Codespaces and other
proxies with request-size limits (the default cap is 8 GB; change it with `CUTSMITH_MAX_UPLOAD_MB`).
Projects are stored in `~/.cutsmith/projects/` (change it with `CUTSMITH_HOME`). The server listens on
localhost only by default; it has no login yet, so don't expose it to the internet as is.

## Run it online

### GitHub Codespaces (easiest: private, in your browser)
1. Click **Open in GitHub Codespaces** above, or on GitHub: **Code → Codespaces → Create codespace on main**.
2. Wait about 2 minutes while ffmpeg and the Python packages install.
3. The web app starts automatically and opens in a new tab. If it doesn't, open the **Ports** tab and click port 8000.

If the codespace opens without the app (for example after a network timeout during setup), run `bash .devcontainer/setup.sh` in the terminal, then `python -m cutsmith.web`. If GitHub says it made a *recovery container*, use **Codespaces: Rebuild Container** from the command palette.

The forwarded link is private to your GitHub account unless you change the port's visibility. Stop the codespace
when you're done, because idle codespaces still use your free hours.

### Production: web + workers + Redis (docker compose)
```bash
cp .env.example .env
```
```bash
docker compose up -d --build
```
The web app only queues jobs; workers render them (scale with `--scale worker=3`). Add `--profile https` for
automatic HTTPS on your domain and `--profile ollama` for a local Ollama. Full guide: [`docs/DEPLOY.md`](docs/DEPLOY.md).

### Docker, single container
```bash
docker build -t cutsmith .
```
```bash
docker run -p 8000:8000 -e CUTSMITH_PASSWORD=choose-a-strong-one -v cutsmith-data:/data cutsmith
```
Then open http://localhost:8000; any username works with the password. Projects, presets and logs are kept in the
`cutsmith-data` volume. To use Claude, add `-e ANTHROPIC_API_KEY=...`. Hosts such as Render, Railway, Fly.io or a VPS
can run this image; they set `PORT` automatically.

**Before putting it on the internet:** always set `CUTSMITH_PASSWORD` and serve it over HTTPS (most hosts do this
for you). The password is a stopgap for testing: real user accounts and usage limits are still to do.
`/healthz` stays open for the host's health checks.

## Use (command line)

```bash
python -m cutsmith edit input.mp4 "Turn this into a TikTok, cut the pauses, moody look with grain, title 'Day 1', fade in and out" -o out.mp4
```

```bash
python -m cutsmith edit input.mp4 "make it cinematic" -o cine.mp4 --variants 3
```

```bash
python -m cutsmith preset save "My Brand Look" out.plan.json
```

```bash
python -m cutsmith edit other.mp4 "use my brand look preset" -o other_out.mp4
```

```bash
python -m cutsmith lut out.plan.json my_look.cube
```

Each edit writes `out.mp4`, `out.plan.json` (edit it and re-render with `python -m cutsmith render input.mp4 out.plan.json -o v2.mp4`) and `out.cube` (the grade, usable in Premiere, Resolve, Final Cut or OBS).

### Color script (story-driven grading)
The grade can change along the story, the way films do: cold for the struggle, warm for the payoff.
Ask for it in the brief ("tell it as a story", "go from cold to warm", "from sad to hopeful to joyful"),
or Claude adds one when the footage tells a story. Each beat is its own LUT, and the renderer crossfades
between them, centred on the beat (times are mapped through any cuts and speed changes).

```bash
python -m cutsmith edit input.mp4 "Tell it as a story: go from cold to warm, tighten the pauses" -o story.mp4
```

Flags: `--offline` forces the rule planner; `--preview` renders a fast 540p version.

## Bring your own model or agent
Any planner can write the edit plan; Cutsmith analyzes, validates and renders. Pick one with
`--planner` or `CUTSMITH_PLANNER` (`python -m cutsmith planners` lists them):

| Spec | What | Cost |
|---|---|---|
| `auto` (default) | Claude if signed in, else Gemini if `GEMINI_API_KEY` is set, else rules | — |
| `rules` | Built-in keyword planner | Free |
| `claude[:MODEL]` | Claude API, e.g. `claude:claude-sonnet-5-5` | Paid per token |
| `gemini[:MODEL]` | Google Gemini with a free [Google AI Studio](https://aistudio.google.com) key in `GEMINI_API_KEY`; picks the newest Flash model | Free tier (rate-limited) |
| `ollama:MODEL[@HOST]` | Local open model via [Ollama](https://ollama.com), schema-constrained | Free (your hardware) |
| `file.py:Class` / `module:Class` | Your own Python planner (`examples/my_planner.py`) | Yours |
| `cmd:COMMAND` | Any language: JSON in on stdin, plans out on stdout (`examples/agent.js`) | Yours |
| `http(s)://URL` | A hosted agent; JSON POST (`examples/http_planner_server.py`); Bearer token from `CUTSMITH_PLANNER_TOKEN` | Yours |
| `route:SIMPLE\|CREATIVE` | Cheap planner for simple briefs, strong one for creative briefs, e.g. `route:ollama:qwen3:14b\|claude` | Mixed |

`python -m cutsmith schema` prints the protocol and `python -m cutsmith schema plan` prints the plan JSON schema for your agent.
Every plan passes through a checker (`cutsmith/validate.py`) that repairs common mistakes (times past the end,
reversed ranges, out-of-range values) and reports each fix.

```bash
python -m cutsmith edit input.mp4 "warm, vertical" --planner ollama:qwen3:14b
```

## Data flywheel
Each edit is logged locally to `~/.cutsmith/logs/` (prompt, footage analysis, planner, plans, checker fixes,
timings, tokens and cost). Turn off with `CUTSMITH_NO_LOG=1`. Rate edits, then export training data:

```bash
python -m cutsmith feedback accept
```

```bash
python -m cutsmith feedback edited --plan my_fixed.plan.json
```

```bash
python -m cutsmith dataset -o train.jsonl
```

Each example pairs brief + footage with the plan the user kept, plus which fields they changed;
rejected plans become negative examples for ranking or preference training.

## Evals
`evals/cases.json` holds 30 briefs across 4 footage profiles, with checks on the resulting plan
(6 are everyday phrasings with no obvious keywords). Score and compare planners before changing models or prompts:

```bash
python -m cutsmith eval --planner rules --planner claude:claude-sonnet-5-5 --save results.json
```

Current baseline: `rules` passes 73% of cases and 0% of the everyday-phrasing cases. Add real user briefs to
the set as they come in; that's what makes the numbers trustworthy.

## What's in it
| File | Purpose |
|---|---|
| `cutsmith/plan.py` | The EditPlan schema, the contract between AI and renderer |
| `cutsmith/analyze.py` | ffprobe metadata, silence and scene detection, color stats, loudness |
| `cutsmith/planner.py` | Claude planner (structured outputs, adaptive thinking, server-side refusal fallback) and offline rule planner |
| `cutsmith/looks.py` | Parametric color engine: 12 base looks, invented looks, auto white balance and exposure, `.cube` writer |
| `cutsmith/render.py` | EditPlan → ffmpeg filtergraph (trim/concat, speed, crop, LUT, vignette, grain, titles, fades, loudnorm) |
| `cutsmith/plugins.py` | Planner plugins: Ollama, command, HTTP, Python class, router |
| `cutsmith/validate.py` | Plan checker and repairer |
| `cutsmith/datalog.py` | Edit/feedback logging and dataset export |
| `cutsmith/evals.py`, `evals/cases.json` | Eval harness and cases |
| `examples/` | Planner examples in Python, JavaScript and as a web service |
| `cutsmith/cli.py` | CLI and preset store (`~/.cutsmith/presets`, override with `CUTSMITH_HOME`) |
| `cutsmith/web/` | Web app: FastAPI backend (`app.py`), job queue (`jobs.py`: threads, or Redis + workers) and a no-build HTML/JS frontend with the live WebGL grade (`static/`) |
| `cutsmith/worker.py` | Render worker for the Redis queue (`python -m cutsmith.worker`) |
| `cutsmith/settings.py` | Keys and planner settings saved from the web app |
| `docker-compose.yml`, `deploy/`, `docs/DEPLOY.md` | Production stack and hosting guide |
| `tests/` | Unit tests (`python -m pytest tests`) |

## Known limits (next steps in the report)
The web app has no user accounts yet (one shared password). Color script blending is CPU-heavy (about 2× real time at 720p); production should blend on the GPU. No transcript yet, so no filler-word cuts or captions; Whisper is next. Reframing uses a fixed focus point rather than face tracking. SDR Rec.709 footage only (no log/HDR handling). The Claude and Ollama planners have not been run against the real services here (no API key, no Ollama); Ollama was tested against a stand-in server. The eval set is small and written by the developer; grow it with real user briefs.
