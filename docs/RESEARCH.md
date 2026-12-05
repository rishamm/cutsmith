# AI Video Editing SaaS: R&D Report

*Working name: **Cutsmith**. Prepared December 2026.*

**Product vision:** one editor where you describe the edit in plain language ("make a moody 45-second Reel from this, cut the dead air, use my brand look") and get a finished, color-graded video. It edits existing footage only (no generative video for now) and has reusable presets and professional color grading.

---

## 1. Summary

1. **The market is real and crowded at the edges, but open in the middle.** Prompt-driven editing is the hot category of 2026 (a16z: "it's time for agentic video editing"; Descript's Underlord, OpusClip's AI Producer, YC W26 startups such as Cardboard). But the incumbents each own *one* slice: transcript editing (Descript), long-to-short clipping (OpusClip), cheap social editing (CapCut), generative editing (Runway). **AI color grading lives in separate pro plugins** (Colourlab.ai, Imagen Video) bolted onto Premiere and Resolve. No one combines prompt editing with a real colorist and portable presets.
2. **The wedge:** prompt editing + *pro-grade, portable color and presets*. Every grade the AI makes is a real 3D LUT (`.cube`) that also works in Premiere, Resolve, Final Cut and OBS. Users keep their look even if they leave. That builds trust, and it is a reason for pros to adopt it.
3. **Do not train a model first.** The "creative model" should start as a frontier LLM (Claude) acting as editor and colorist over a structured **Edit Plan**, with strong analysis tools underneath. Your moat is data: which plans users accept, tweak or undo. Use it later to fine-tune small specialist models (look prediction, highlight picking).
4. **The prototype in this repo already works end to end:** prompt → footage analysis → plan → render, including silence cutting, reframing, 12 grades plus invented looks, titles, fades, loudness normalization, presets and LUT export.
5. **All-in-one is the vision, not the MVP.** Launch with one sharp job: social-ready edits from talking-head and creator footage, with brand looks. Expand from there.

---

## 2. Market & competitors

### Landscape (late 2026)

| Player | Core job | Prompt editing | Color grading | Presets / brand | Price signal |
|---|---|---|---|---|---|
| **Descript** (Underlord) | Edit by transcript; podcasts, talking heads | Strong: multi-step edits from one instruction | Basic | Templates | Free tier; ~$16/mo annual |
| **OpusClip** (AI Producer) | Long → short clips, virality score | Chat editing; runs in ChatGPT/Claude via MCP | Minimal | Brand templates | ~$15–29/mo Pro (sources vary) |
| **CapCut** | Cheap social editing | Weaker agentic editing | Filters | Templates | Very generous free tier |
| **Runway** | Generative editing (add, remove, restyle) | Text-prompt edits | Generative | n/a | Credit-based |
| **Captions / Mirage** | Talking-head creators | Expanding into agentic editing ($75M raise) | Basic | Yes | Subscription |
| **Colourlab.ai** | AI grading plugin (Premiere/Resolve) | No | **Strong**: 119 profiles, trains on your past grades | Custom profiles | Pro pricing |
| **Imagen Video** | AI grading for wedding/event editors | No | **Strong**: adaptive, works with your .cube | Learns your style | Pro pricing |
| **Fylm.ai / AI LUT generators** | Browser grading, LUT from reference image | No | Reference → LUT | LUT export | Freemium |

**Funding signals for agentic editing:** Clueso $10M Series A (Oct 2026, business video), Moments Lab $24M (agentic rough cuts for media companies), MITO AI $4.5M pre-seed (Lightspeed, Jan 2026), Ponder AI $2.5M pre-seed (agentic assistant for filmmakers' NLEs), Capsule $12M (2025, brand video). Investors are actively funding this thesis, which also means competition will move fast.

### Gaps you can own

1. **Color is an afterthought** in every prompt editor. Pros grade in Resolve because creator tools ship "filters". A prompt editor that grades like a colorist (and explains its choices) is differentiated.
2. **Lock-in anxiety.** Creators don't want their brand look trapped in one SaaS. Exporting real LUTs and NLE timelines (FCPXML/EDL) is a trust feature competitors don't push.
3. **Presets as a product.** "Save this as my look" plus a shareable and sellable preset marketplace (colorists and creators sell looks and edit styles). This is a growth loop.
4. **Creative variants.** "Give me 3 directions" with genuinely different cuts and grades, not one answer. Most tools return one result.

### Who to sell to first (customer is undecided, so here is a recommendation)

| Segment | Pain | Willingness to pay | Fit for MVP |
|---|---|---|---|
| Creators / solo (YouTube, podcasts, coaches) | Editing time, consistent look | $15–30/mo, high churn | **Good**: self-serve, fast feedback |
| SMB marketers & social managers | Volume of on-brand clips, no editor on staff | $50–150/mo/seat | **Best paying beachhead** |
| Small agencies & freelance editors | Speed on rough cuts and grades, client revisions | $50–200/mo + usage | Strong later (needs NLE export) |
| Enterprise / media | Archive search, compliance, scale | Large contracts | Not first: long sales cycle |

**Recommendation:** launch for **creators and small marketing teams** making talking-head and social video. Price at **Free (watermark, 720p) → Creator ~$24/mo → Team ~$79/seat/mo**, plus usage-based render minutes above plan limits. Add agencies once NLE export ships.

---

## 3. Technical architecture

### Core idea: the Edit Plan

The AI never touches pixels directly. It writes an **Edit Plan**, a typed JSON document (see `cutsmith/plan.py`) covering segments to keep, silence removal, speed, reframe, a parametric color look, text, transitions and audio. A deterministic renderer executes it.

Why this matters:
- **Reproducible and undoable**: every chat turn is a plan diff, so undo is free and history is auditable.
- **Cheap previews**: render the same plan at 540p for preview and 4K for export.
- **Validatable**: plans are checked for timestamps out of range, impossible values and so on before any compute is spent.
- **Portable**: plans convert to FCPXML/EDL plus `.cube` for Premiere and Resolve.
- **Learnable**: (brief, footage features, plan, user's final plan) pairs are exactly the training data for future custom models.

### System diagram

```
 Browser (Next.js)                      Backend
 ┌───────────────────────┐   presigned  ┌──────────────┐
 │ Upload (multipart)    │────────────▶│ S3 / R2      │◀───────────────┐
 │ Chat + timeline view  │   REST/WS    ├──────────────┤                │
 │ WebGL LUT preview     │◀──────────▶│ API (FastAPI) │──▶ Job queue ─┤
 │  (same .cube as server)│             └──────────────┘   (Redis/SQS)  │
 └───────────────────────┘                                              │
          ┌──────────────────────────── Workers ────────────────────────┤
          │ 1. Ingest: proxy 540p, thumbnails, waveform    (CPU ffmpeg)  │
          │ 2. Understand → "media index":                 (GPU)         │
          │    transcript + word timings, speakers, filler words,        │
          │    shots/scenes, faces & subject tracks, color stats,        │
          │    loudness, keyframe descriptions (vision LLM)              │
          │ 3. Plan: Claude reads brief + media index + presets          │
          │    → EditPlan(s) → validator                                 │
          │ 4. Render: plan → ffmpeg graph (CPU; GPU NVENC at scale)     │
          │ 5. Critique (optional): vision LLM reviews preview frames,   │
          │    revises plan once                                         │
          └──────────────────────────────────────────────────────────────┘
```

### Model & tool choices (build vs. buy)

| Capability | MVP choice | Later / at scale |
|---|---|---|
| Planner / "creative brain" | Claude via API with structured outputs (`claude-opus-5-5`, adaptive thinking) | Same, plus fine-tuned small models for high-volume sub-tasks |
| Transcription + word timestamps | faster-whisper / WhisperX self-hosted, or a speech-to-text API | Self-hosted on GPU for cost |
| Filler-word and retake detection | Transcript + LLM pass | Same |
| Shot / scene detection | ffmpeg scene score (in prototype); PySceneDetect | TransNetV2 |
| Smart reframe (9:16) | Face detection + smoothing (MediaPipe / YOLO) | Saliency + active-speaker detection |
| Color analysis | Frame stats, gray-world balance (in prototype) | Log-footage detection, camera input transforms, skin-tone protection via segmentation |
| Look from reference image | Color transfer in Lab space → fit look params | Learned image→look-params model trained on your preset library |
| Rendering | ffmpeg (CPU, libx264) | GPU workers (NVENC), chunked parallel render |
| Browser preview | Proxy video + WebGL shader applying the same 3D LUT | WebCodecs frame-accurate timeline |

### How to make the model "so creative"

Creativity comes from the system around the model, not from training a giant model:
1. **A rich, expressive parameter space.** The look is parametric (exposure, contrast, white balance, lift/gamma/gain, split toning, fade, vignette, grain), so the LLM can *invent* looks rather than pick from a list. The prototype already does this.
2. **Grounding in the footage.** The planner sees analysis (exposure, color cast, saturation, pauses, scenes) and later the transcript and keyframe descriptions. It reasons about *this* video.
3. **Variants by default.** Ask for 2–3 distinct directions, then let the user pick or blend.
4. **Self-critique loop.** Render a 540p preview, show Claude 4–6 frames, let it revise once ("skin looks too green, pulling tint back").
5. **Taste data flywheel.** Log accepted, edited and reverted plans. That becomes your proprietary taste dataset for ranking variants and fine-tuning.
6. **Curated preset library.** Hire 2–3 colorists to build 50 signature looks. That gives quality and a marketing story.

### Unit economics (rough estimates; validate in a spike)

| Cost per edit (5-min source → 60-s output) | Estimate |
|---|---|
| Planner call (≈6–10K input + 2–4K output tokens at $4 / $20 per M) | ~$0.05–0.12 |
| Transcription (self-hosted GPU) | <$0.01 |
| Proxy + analysis compute | ~$0.01 |
| Render 1080p, CPU spot instance | ~$0.01–0.03 |
| Storage + egress (CDN) | ~$0.01–0.02 |
| **Total** | **~$0.10–0.20 per edit**, so a $24/mo plan stays profitable at ~50 edits/month with prompt caching on the system prompt |

Main cost risks: users who re-prompt dozens of times (cap free tier and use preview renders), 4K exports (charge as usage), and long sources (summarize transcripts and process in chunks).

---

## 4. MVP plan & roadmap

### Phase 0: Prototype (done, this repo)
Prompt → analysis → plan → render CLI: silence cutting, reframe, 12 base looks plus invented looks, LUT export, titles, fades, loudness normalization, presets, multi-variant output. Claude planner with an offline rule-based fallback. 10 unit tests.

**Added since:** color script (story-driven grade changes over time); model-agnostic planner plugins (Claude, Ollama, your own Python/any-language/HTTP agents, routing); plan checker; edit and feedback logging with training-data export; a 30-case eval harness.

### Phase 1: Private beta MVP (weeks 1–6)
- Web app: upload, chat box, preview player, version list (each version = a plan)
- Transcript (word timings), **filler-word and retake removal**, burned-in **animated captions** (the #1 social feature)
- Face-tracked 9:16 reframing
- 12 looks + "save as preset" + `.cube` download
- Stripe billing, watermark on the free tier
- **Goal:** 50 beta users; measure time to first export (<5 min) and plan acceptance rate

### Phase 2: Public launch (weeks 7–12)
- Real-time WebGL grading preview with sliders that edit the plan (AI + manual in one place)
- "Match this look" from a reference image or frame
- Self-critique loop; "Give me 3 directions"
- Brand kit: fonts, colors, logo, intro/outro, default look
- Music bed from the user's own library with auto-ducking under speech
- Export: MP4 + `.cube` + FCPXML/EDL to continue in Premiere or Resolve

### Phase 3: Expand to all-in-one (months 4–9)
- Multi-clip projects: rough cut from many clips ("make a 2-min recap from these 30 files")
- Long → short clip finder with highlight scoring
- Preset marketplace (creators and colorists sell looks and edit styles)
- Team workspaces, review links and comments, API and MCP server so other agents can call Cutsmith
- Optional: generative features (B-roll fill, object removal) if users ask for them

### Team for MVP
2 full-stack engineers, 1 ML/media engineer (ffmpeg, GPU, CV), 1 designer (part-time), and a contract colorist for the preset library.

### Key risks & mitigations

| Risk | Mitigation |
|---|---|
| LLM picks wrong timestamps | Plans reference transcript word or segment IDs, not raw seconds; validator clamps and rejects bad plans |
| Grades look "AI-ish" or bad on skin | Skin-tone protection, intensity slider, colorist-built base looks, self-critique pass |
| Log / HDR footage looks wrong | Detect log profiles; apply camera input transforms before the look |
| Incumbents copy features (CapCut, Descript) | Own color and presets, portability and pro export; build the taste-data moat early |
| Render cost and latency | Preview at 540p, chunked parallel renders, spot instances, usage pricing for 4K |
| Music copyright | User-supplied or licensed library only |

---

## 5. Sources
- [OpusClip: 9 Best AI Video Editing Agents (2026)](https://www.opus.pro/blog/best-ai-video-editing-agents) (vendor-written ranking)
- [Buffer: The 11 Best AI Video Editors in 2026](https://buffer.com/library/ai-video-tools/)
- [Async: Best AI video editors in 2026](https://async.com/blog/best-ai-video-editor)
- [a16z: It's time for agentic video editing](https://a16z.com/its-time-for-agentic-video-editing/)
- [SiliconANGLE: Clueso raises $10M](https://siliconangle.com/2026/10/13/business-video-automation-startup-clueso-raises-10m-to-kill-off-manual-production-processes/)
- [Business Wire: MITO AI raises $4.5M pre-seed](https://businesswire.com/news/home/20260129635715/en/MITO-AI-Raises-%244.5M-Preseed-Led-by-Lightspeed-to-Empower-Creatives-with-Collaborative-AI-Video-Tools)
- [The SaaS News: Ponder AI raises $2.5M](https://www.thesaasnews.com/news/ponder-ai-raises-2-5m-pre-seed/)
- [YC: Cardboard](https://www.ycombinator.com/companies/cardboard)
- [TechCrunch: Capsule raises $12M](https://techcrunch.com/2025/04/16/capsule-captures-12m-to-build-the-next-version-of-its-ai-video-editor-for-brands)
- [Benzinga: Moments Lab raises $24M](https://www.benzinga.com/news/topics/25/06/45953276/moments-lab-secures-24m-to-transform-hollywood-video-production-with-agentic-ai-for-amazon-ads-hearst-and-warner-bros-discovery)
- [No Film School: Imagen Video leaves beta](https://nofilmschool.com/imagen-video-release)
- [DIY Photography: Imagen Video at NAB 2026](https://www.diyphotography.net/imagen-video-announcement-nab-2026/)
- [Pixflow: AI color grading tools](https://pixflow.net/blog/ai-color-grading-tools/)
- [Digital Camera World: fylm.ai](https://www.digitalcameraworld.com/news/filmai-is-an-all-new-online-color-grading-tool-for-both-video-and-stills-photographers)
- [Product Hunt: AI LUT Generator](https://www.producthunt.com/products/ai-lut-generator/launches)

*Funding amounts and prices come from press releases and roundups. Verify them before using in a pitch deck. Unit-economics figures are estimates to validate in a cost spike.*
