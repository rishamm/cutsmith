"""Turn a plain-language brief + footage analysis into EditPlans.

Built-in planners (more, and your own, in plugins.py):
  * ClaudePlanner: the creative editor/colorist (needs Anthropic credentials).
  * RulePlanner:   offline keyword planner, used as a fallback and for tests.
"""
from __future__ import annotations

import json
import re

from .looks import BASE_LOOKS
from .plan import ColorBeat, EditPlan, Look, PlanSet, Reframe, Segment, SilenceRemoval, TextOverlay, Transitions, Audio

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """You are the senior editor and colorist inside an AI video editing app.
You receive a brief from the user plus a technical analysis of their footage, and you return
edit plans that a deterministic renderer executes. You never generate new footage; you cut,
reframe, retime, grade, title and mix what exists.

How to work:
- Serve the brief first. When it is vague ("make it pop", "make it cinematic"), make
  confident, tasteful creative decisions and say why in `rationale`.
- Be a real colorist, not a filter picker: start from a base_look if one fits, then shape it
  with exposure, contrast, temperature, split toning, fade, vignette and grain. Invent a new
  look from the parameters when no base fits. Keep skin tones believable unless asked otherwise.
- Use the analysis. If the footage is dark, raise exposure; if it has a cast, keep
  auto_balance on; if it is already saturated, go easy on saturation.
- For talking-head or podcast footage, tighten pauses with silence_removal.
- For social platforms (TikTok, Reels, Shorts) use 9:16, keep it under 60s unless told
  otherwise, open strong, and normalize audio to -14 LUFS.
- keep_segments are in SOURCE seconds and must lie within the duration. text_overlays are in
  OUTPUT seconds. Leave keep_segments empty to keep everything.
- Color script: when the video tells a story (a problem then a solution, a before/after,
  a journey, a mood change) or the user asks for one, set `color_script` so the grade follows
  the emotional arc, the way feature films do: e.g. cool and desaturated for the struggle,
  neutral at the turning point, warm and golden for the payoff. Place beats at real moments
  (scene cuts, topic changes) in SOURCE seconds, first beat at 0, usually 2-4 beats. Name each
  beat's `mood`. Keep transitions gentle (1-3 s) so the shift feels felt, not seen.
- When asked for several versions, make them genuinely different creative directions.
- Saved presets the user can refer to by name are listed in the brief; reproduce their
  values faithfully when asked to use one.
- Pro tools:
  * captions.enabled turns on subtitles from the transcript (they follow your cuts). Use them for
    talking videos made for social media (muted autoplay). Style: outline for clean looks, box for busy
    backgrounds, uppercase + 2-4 max_words for punchy TikTok style.
  * When a transcript is given, use it: cut to the best lines, drop rambling and retakes, put titles
    on key moments.
  * music: only use a file listed in `uploaded_files` (audio). Keep duck on under speech; volume 0.15-0.3
    with speech, 0.6-1 without.
  * images: logos/stickers, only files listed in `uploaded_files` (images). A logo usually goes in a
    corner at size 0.12-0.2.
  * reframe.mode "blur" shows the whole frame on a blurred background (good for wide shots going vertical);
    "crop" fills the frame.
  * effects: zoom 1.1-1.3 for a tighter shot, stabilize for shaky handheld footage, sharpen 0.2-0.4 for soft footage.
  * audio.denoise for hiss or room noise; audio.enhance_voice for talking footage.
  * text: font sans/serif/mono, outline instead of box for a modern look, animation fade/pop/slide_up.
- Timeline tools:
  * `clips` (when present) lists the videos joined in this project, in source seconds. keep_segments
    may reorder them or reuse parts in any order.
  * Each keep_segment can set speed (0.5 slow motion, 2 fast), ramp ("in"/"out"/"both" eases between
    normal speed and that speed: use for slow-motion hits on action), and transition INTO it from the
    previous segment ("crossfade", "fade_black", "slide_left", "zoom_in", "wipe_left", ...; "cut" = none)
    with transition_sec 0.3-1. Prefer cuts for talking; transitions between scenes, places or days.
  * effects.keyframes animate a zoom/pan of the finished frame: e.g. a slow push-in
    [{time:0, zoom:1}, {time:<end>, zoom:1.2}] or a punch-in on a key moment. Times are OUTPUT seconds.
"""


def _compact(analysis: dict) -> dict:
    """The analysis for a prompt: the transcript as short timed lines instead of thousands of words."""
    out = {k: v for k, v in analysis.items() if k != "transcript"}
    words = (analysis.get("transcript") or {}).get("words") or []
    if words:
        from .transcribe import caption_lines
        out["transcript"] = [f"[{l['start']:.1f}-{l['end']:.1f}] {l['text']}" for l in caption_lines(words, 14, 1.2)]
    return out


def _brief(prompt: str, analysis: dict, variants: int, presets: dict) -> str:
    parts = [f"BRIEF:\n{prompt}",
             f"FOOTAGE ANALYSIS (JSON):\n{json.dumps(_compact(analysis), indent=1)}",
             f"Built-in base looks: {', '.join(BASE_LOOKS)}"]
    if presets:
        parts.append("USER PRESETS (JSON):\n" + json.dumps(presets, indent=1))
    parts.append(f"Return exactly {variants} plan(s).")
    return "\n\n".join(parts)


# $ per million tokens (input, output) for cost tracking; check current pricing before relying on it.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


class ClaudePlanner:
    def __init__(self, model: str = MODEL, effort: str = "high"):
        import anthropic
        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.last_usage: dict = {}

    def plan(self, prompt: str, analysis: dict, variants: int = 1, presets: dict | None = None) -> list[EditPlan]:
        response = self.client.beta.messages.parse(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            # On a policy decline, the API re-runs the request on a fallback model.
            **({} if "haiku" in self.model else
               {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}),
            output_format=PlanSet,
            messages=[{"role": "user", "content": _brief(prompt, analysis, variants, presets or {})}],
        )
        u = response.usage
        price_in, price_out = PRICES.get(self.model, (0.0, 0.0))
        self.last_usage = {"model": response.model, "input_tokens": u.input_tokens,
                           "output_tokens": u.output_tokens,
                           "cost_usd": round((u.input_tokens * price_in + u.output_tokens * price_out) / 1e6, 5)}
        if response.stop_reason == "refusal":
            raise RuntimeError("The model declined this request")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Plan was cut off (max_tokens)")
        return response.parsed_output.plans


# ---------------------------------------------------------------- offline planner

LOOK_KEYWORDS = [
    (r"teal|orange and teal|blockbuster|hollywood", "teal_orange"),
    (r"noir|black and white|b&w|monochrome|grayscale", "noir"),
    (r"vintage|retro|old film|70s|80s|nostalg", "vintage_fade"),
    (r"warm|cozy|film look|kodak", "warm_film"),
    (r"cool|cold|blue|sci-?fi|tech", "cool_cinematic"),
    (r"bleach|gritty|\bwar\b|desaturat", "bleach_bypass"),
    (r"moody|dark|thriller|horror|matrix", "moody_green"),
    (r"pastel|soft|dreamy|wedding|airy", "pastel_dream"),
    (r"vibrant|pop|colorful|punchy|bright", "vibrant_pop"),
    (r"golden|sunset|summer", "golden_hour"),
    (r"cinematic|movie|filmic", "teal_orange"),
    (r"natural|clean|true to life|correct", "natural"),
]


class RulePlanner:
    """Deterministic keyword planner. Good enough for presets and demos;
    the Claude planner is what makes the product creative."""

    supports_current = True   # can revise a given plan instead of starting over

    def plan(self, prompt: str, analysis: dict, variants: int = 1, presets: dict | None = None,
             current: EditPlan | None = None) -> list[EditPlan]:
        p = prompt.lower()
        dur = analysis.get("duration", 0)
        if current is not None:   # revision: keep everything, change only what the brief mentions
            plan = current.model_copy(deep=True)
            plan.rationale = f"Revised from the previous version: {prompt.strip()[:120]}"
        else:
            plan = EditPlan(title="Rule-based edit", rationale="Keyword interpretation of the brief (offline mode).")

        for name, preset in (presets or {}).items():
            if name.lower() in p:
                plan = EditPlan.model_validate({**plan.model_dump(), **preset,
                                                "title": f"Preset: {name}", "rationale": plan.rationale})

        social = re.search(r"tiktok|reels?\b|shorts|vertical|9:16|(?:ig|instagram|insta) stor(?:y|ies)", p)
        if social:
            plan.reframe = Reframe(aspect="9:16")
            plan.audio = Audio(normalize=True, target_lufs=-14)
            plan.max_duration = 60.0
        elif re.search(r"square|1:1", p):
            plan.reframe = Reframe(aspect="1:1")
        elif re.search(r"4:5|instagram feed|portrait", p):
            plan.reframe = Reframe(aspect="4:5")

        if re.search(r"silence|pause|dead air|tighten|jump ?cut|filler|ums?\b", p):
            plan.silence_removal = SilenceRemoval(enabled=True)

        m = re.search(r"(\d+(?:\.\d+)?)\s*x\b|speed (?:up|it up)|faster|slow(?:er| ?mo)", p)
        if m:
            if m.group(1):
                plan.speed = max(0.5, min(2.0, float(m.group(1))))
            else:
                plan.speed = 0.5 if "slow" in m.group(0) else 1.25

        m = re.search(r"(?:first|keep|under|max(?:imum)?|only)\s+(\d+)\s*(?:s|sec|seconds)\b", p)
        if m:
            plan.max_duration = float(m.group(1))
        m = re.search(r"from\s+(\d+(?:\.\d+)?)\s*(?:s|sec)?\s+to\s+(\d+(?:\.\d+)?)", p)
        if m:
            plan.keep_segments = [Segment(start=float(m.group(1)), end=min(float(m.group(2)), dur or 1e9))]

        look = plan.look.model_copy(deep=True)
        for pattern, name in LOOK_KEYWORDS:
            if re.search(pattern, p):
                look.base_look = name
                break
        if re.search(r"subtle|light touch|gentle", p):
            look.intensity = 0.5
        if re.search(r"grain", p):
            look.grain = max(look.grain, 0.35)
        if re.search(r"vignette", p):
            look.vignette = max(look.vignette, 0.4)
        plan.look = look

        script = _rule_color_script(p, analysis)
        if script:
            plan.color_script = script

        # 'title "Day 1"', 'add a title at the start "WINTER"', 'caption: "..."'
        m = re.search(r"\b(?:title|text|caption|headline|heading)s?\b[^\"“”\n]{0,40}?[\"“]([^\"“”]+)[\"”]", prompt, re.I) \
            or re.search(r"\b(?:title|text|caption|headline)\s*[:=]?\s*'([^']+)'", prompt, re.I)
        if m:
            text = m.group(1).strip()
            at_end = re.search(r"\b(?:at|in) the end\b|\bending\b|\boutro\b", p)
            out_dur = (dur or 4) / plan.speed
            start = max(0.0, out_dur - 3.5) if at_end else 0.3
            title = TextOverlay(text=text, start=round(start, 2), end=round(min(start + 3.2, out_dur), 2),
                                position="center", size=0.08)
            plan.text_overlays = [t for t in plan.text_overlays if t.text != text] + [title]

        if "fade" in p:
            plan.transitions = Transitions(fade_in=0.5, fade_out=0.8)
        if re.search(r"normali[sz]e|loud|podcast|audio", p):
            plan.audio.normalize = True
            if "podcast" in p:
                plan.audio.target_lufs = -16

        plans = [plan]
        # simple variants: same edit, alternative looks
        alts = [n for n in ("teal_orange", "warm_film", "cool_cinematic", "vintage_fade", "noir") if n != look.base_look]
        for i in range(1, variants):
            v = plan.model_copy(deep=True)
            v.look.base_look = alts[(i - 1) % len(alts)]
            v.title = f"Variant {i + 1}: {v.look.base_look}"
            plans.append(v)
        return plans


MOODS = [  # word in the brief -> grade
    (r"cold|cool|blue|struggle|problem|sad|lonely|tense|tension", "cool_cinematic"),
    (r"dark|moody|fear|night|danger", "moody_green"),
    (r"gritty|harsh|\bwar\b|desaturat", "bleach_bypass"),
    (r"black and white|b&w|noir|memory|flashback", "noir"),
    (r"nostalg|vintage|past|retro", "vintage_fade"),
    (r"neutral|natural|calm|normal", "natural"),
    (r"dreamy|soft|hope|hopeful", "pastel_dream"),
    (r"warm|golden|happy|joy|success|win|resolution|sunset", "golden_hour"),
    (r"vibrant|energ|excit|bright|pop|celebrat", "vibrant_pop"),
]


def _mood_look(word: str) -> str | None:
    for pattern, look in MOODS:
        if re.search(pattern, word):
            return look
    return None


def _beat_times(n: int, analysis: dict) -> list[float]:
    """Spread n beats over the video, snapping to scene cuts when close."""
    dur = analysis.get("duration", 0) or 1
    scenes = analysis.get("scenes", [])
    times = [0.0]
    for i in range(1, n):
        t = dur * i / n
        near = [s for s in scenes if abs(s - t) < dur / (2 * n)]
        times.append(min(near, key=lambda s: abs(s - t)) if near else round(t, 2))
    return times


def _rule_color_script(p: str, analysis: dict) -> list:
    # "from cold to warm", "from sad to hopeful to joyful"
    m = re.search(r"from ([a-z &]+?)(?: to ([a-z &]+?))+(?:[,.;]|$| and )", p)
    chain = []
    if m:
        chain = [w.strip() for w in re.split(r"\bto\b", p[m.start() + 5:m.end()].rstrip(",.; and"))]
        chain = [w for w in chain if _mood_look(w)]
    if len(chain) < 2:
        if not re.search(r"color script|colour script|story|arc|journey|transformation|before and after", p):
            return []
        chain = ["tension", "turning point", "resolution"]        # classic three-act arc
    looks = [_mood_look(w) or "natural" for w in chain]
    if chain == ["tension", "turning point", "resolution"]:
        looks = ["cool_cinematic", "natural", "golden_hour"]
    times = _beat_times(len(chain), analysis)
    return [ColorBeat(start=t, mood=w, look=Look(base_look=lk), transition_sec=2.0)
            for t, w, lk in zip(times, chain, looks)]
