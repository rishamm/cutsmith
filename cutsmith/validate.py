"""Check and repair EditPlans from any planner before spending render time.

Small local models and third-party agents make predictable mistakes: times
past the end of the video, reversed ranges, out-of-range numbers. We fix what
is safely fixable, report each fix as a warning, and reject only what can't be
repaired. Warnings are logged, so they also measure planner quality.
"""
from __future__ import annotations

from .plan import EditPlan, Look

# field -> (min, max)
LOOK_RANGES = {
    "intensity": (0, 1), "exposure": (-2, 2), "contrast": (0.5, 1.6), "saturation": (0, 1.6),
    "temperature": (-1, 1), "tint": (-1, 1), "lift": (-0.2, 0.2), "gamma": (0.6, 1.5),
    "gain": (0.7, 1.3), "fade": (0, 0.3), "vignette": (0, 1), "grain": (0, 1),
}


class PlanRejected(ValueError):
    pass


def _clamp(obj, field: str, lo: float, hi: float, where: str, warns: list):
    val = getattr(obj, field)
    fixed = min(max(val, lo), hi)
    if fixed != val:
        warns.append(f"{where}.{field} {val} -> {fixed}")
        setattr(obj, field, fixed)


def _fix_look(look: Look, where: str, warns: list):
    for field, (lo, hi) in LOOK_RANGES.items():
        _clamp(look, field, lo, hi, where, warns)
    for tone in ("shadows", "highlights"):
        t = getattr(look, tone)
        t.hue %= 360
        _clamp(t, "amount", 0, 1, f"{where}.{tone}", warns)


def validate_plan(plan: EditPlan, analysis: dict) -> tuple[EditPlan, list[str]]:
    plan = plan.model_copy(deep=True)
    warns: list[str] = []
    dur = float(analysis.get("duration") or 0)

    # source segments: inside the video, start < end, minimum length
    segs = []
    for i, s in enumerate(plan.keep_segments):
        start, end = sorted((s.start, s.end))
        if (start, end) != (s.start, s.end):
            warns.append(f"keep_segments[{i}] reversed, swapped")
        if dur:
            if start >= dur:
                warns.append(f"keep_segments[{i}] starts after the video ends ({start}s), dropped")
                continue
            if end > dur:
                warns.append(f"keep_segments[{i}].end {end} -> {dur}")
                end = dur
        start = max(0.0, start)
        if end - start < 0.15:
            warns.append(f"keep_segments[{i}] too short, dropped")
            continue
        s.start, s.end = start, end
        _clamp(s, "speed", 0.2, 5.0, f"keep_segments[{i}]", warns)
        _clamp(s, "transition_sec", 0.1, 2.0, f"keep_segments[{i}]", warns)
        segs.append(s)
    if plan.keep_segments and not segs:
        raise PlanRejected("No usable keep_segments: every segment was outside the video")
    plan.keep_segments = segs

    _clamp(plan, "speed", 0.5, 2.0, "plan", warns)
    _clamp(plan.reframe, "focus_x", 0, 1, "reframe", warns)
    _clamp(plan.reframe, "focus_y", 0, 1, "reframe", warns)
    sr = plan.silence_removal
    _clamp(sr, "min_silence_sec", 0.2, 5, "silence_removal", warns)
    _clamp(sr, "padding_sec", 0, 1, "silence_removal", warns)
    _clamp(sr, "threshold_db", -70, -10, "silence_removal", warns)
    _clamp(plan.audio, "target_lufs", -30, -8, "audio", warns)
    _clamp(plan.transitions, "fade_in", 0, 5, "transitions", warns)
    _clamp(plan.transitions, "fade_out", 0, 5, "transitions", warns)
    if plan.max_duration is not None and plan.max_duration < 1:
        warns.append(f"max_duration {plan.max_duration} too small, removed")
        plan.max_duration = None

    _fix_look(plan.look, "look", warns)

    # color script: sorted, inside the video, first beat at 0
    beats = sorted(plan.color_script, key=lambda b: b.start)
    kept = []
    for i, b in enumerate(beats):
        if dur and b.start >= dur:
            warns.append(f"color_script beat '{b.mood}' after the video ends, dropped")
            continue
        b.start = max(0.0, b.start)
        _clamp(b, "transition_sec", 0, 10, f"color_script[{i}]", warns)
        _fix_look(b.look, f"color_script[{i}].look", warns)
        kept.append(b)
    if kept and kept[0].start > 0:
        warns.append(f"first color beat moved from {kept[0].start}s to 0s")
        kept[0].start = 0.0
    plan.color_script = kept

    # text: non-empty, start < end, readable size
    texts = []
    for i, t in enumerate(plan.text_overlays):
        if not t.text.strip():
            warns.append(f"text_overlays[{i}] empty, dropped")
            continue
        t.start = max(0.0, t.start)
        if t.end <= t.start:
            warns.append(f"text_overlays[{i}] end before start, shown for 3s")
            t.end = t.start + 3
        _clamp(t, "size", 0.02, 0.2, f"text_overlays[{i}]", warns)
        texts.append(t)
    plan.text_overlays = texts

    # captions, logos, effects, music, voice
    cap = plan.captions
    _clamp(cap, "size", 0.025, 0.15, "captions", warns)
    cap.max_words = int(min(max(cap.max_words, 1), 12))
    imgs = []
    for i, im in enumerate(plan.images):
        if not im.file.strip() or "/" in im.file or "\\" in im.file or im.file.startswith("."):
            warns.append(f"images[{i}] has no usable file name, dropped")
            continue
        _clamp(im, "size", 0.03, 1.0, f"images[{i}]", warns)
        _clamp(im, "opacity", 0.0, 1.0, f"images[{i}]", warns)
        im.start = max(0.0, im.start)
        imgs.append(im)
    plan.images = imgs
    _clamp(plan.effects, "zoom", 1.0, 3.0, "effects", warns)
    _clamp(plan.effects, "sharpen", 0.0, 1.0, "effects", warns)
    kfs = sorted(plan.effects.keyframes, key=lambda k: k.time)[:60]
    for i, k in enumerate(kfs):
        k.time = max(0.0, k.time)
        _clamp(k, "zoom", 1.0, 4.0, f"keyframes[{i}]", warns)
        _clamp(k, "x", 0.0, 1.0, f"keyframes[{i}]", warns)
        _clamp(k, "y", 0.0, 1.0, f"keyframes[{i}]", warns)
    plan.effects.keyframes = kfs
    if plan.music.file and ("/" in plan.music.file or "\\" in plan.music.file or plan.music.file.startswith(".")):
        warns.append("music file name not usable, music removed")
        plan.music.file = None
    _clamp(plan.music, "volume", 0.0, 2.0, "music", warns)
    _clamp(plan.music, "fade_out", 0.0, 10.0, "music", warns)
    _clamp(plan.audio, "volume", 0.0, 3.0, "audio", warns)
    return plan, warns
