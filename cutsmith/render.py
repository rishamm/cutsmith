"""Deterministic renderer: EditPlan -> ffmpeg filtergraph -> video file."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .analyze import detect_silences, probe
from .looks import auto_exposure, balance_gains, resolve_look, write_cube
from .plan import EditPlan

def x264_preset(preview: bool) -> str:
    """Encoder speed. 'faster' keeps exports close to 'medium' quality at about twice the speed."""
    if preview:
        return os.environ.get("CUTSMITH_PREVIEW_PRESET", "veryfast")
    return os.environ.get("CUTSMITH_EXPORT_PRESET", "faster")


ASPECTS = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:5": 4 / 5}


def _subtract(ranges, cuts):
    """Remove the `cuts` intervals from the `ranges` intervals. Extra items in a range tuple are kept."""
    out = []
    for s, e, *tag in ranges:
        pieces = [(s, e)]
        for cs, ce in cuts:
            nxt = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    nxt.append((ps, pe))
                    continue
                if cs > ps:
                    nxt.append((ps, cs))
                if ce < pe:
                    nxt.append((ce, pe))
            pieces = nxt
        out.extend((ps, pe, *tag) for ps, pe in pieces)
    return out


XFADE = {"crossfade": "fade", "fade_black": "fadeblack", "fade_white": "fadewhite", "dissolve": "dissolve",
         "wipe_left": "wipeleft", "wipe_right": "wiperight", "slide_left": "slideleft", "slide_right": "slideright",
         "slide_up": "slideup", "zoom_in": "zoomin", "circle": "circleopen", "blur": "hblur", "pixelize": "pixelize"}
RAMP_STEPS = 4          # a ramp is played as this many speed steps (same in the browser preview)


def compute_clips(plan: EditPlan, src: Path, info: dict, notes: list | None = None) -> list[dict]:
    """The kept source ranges, in play order, each with its speed, ramp and incoming transition.
    Pause removal splits a segment into several clips: only the first keeps the transition and the
    ramp-in, only the last the ramp-out, so jump cuts inside a take stay plain cuts."""
    dur = info["duration"]
    segs = plan.keep_segments
    ranges = [(max(0.0, s.start), min(dur, s.end), i) for i, s in enumerate(segs)] or [(0.0, dur, -1)]
    ranges = [r for r in ranges if r[1] - r[0] > 0.05]

    sr = plan.silence_removal
    if sr.enabled and info["has_audio"]:
        sil = detect_silences(src, sr.threshold_db, sr.min_silence_sec)
        cuts = [(s + sr.padding_sec, min(e, dur) - sr.padding_sec) for s, e in sil]
        cuts = [(s, e) for s, e in cuts if e - s > 0.05]
        trimmed = _subtract(ranges, cuts)
        before = sum(r[1] - r[0] for r in ranges)
        after = sum(r[1] - r[0] for r in trimmed if r[1] - r[0] >= 0.15)
        if after < max(1.0, 0.2 * before):
            # Nearly everything reads as "silence": music, ambience or quiet speech below the
            # threshold. Cutting would leave (almost) nothing, so keep the footage instead.
            if notes is not None:
                notes.append(f"note: pause removal skipped: it would have kept only {after:.1f}s of {before:.1f}s "
                             f"(the audio is quieter than {sr.threshold_db:g} dB almost everywhere, e.g. no speech)")
        else:
            ranges = trimmed
    ranges = [(round(s, 3), round(e, 3), i) for s, e, i in ranges if e - s >= 0.15]

    clips = []
    for k, (s, e, i) in enumerate(ranges):
        seg = segs[i] if i >= 0 else None
        first = k == 0 or ranges[k - 1][2] != i
        last = k == len(ranges) - 1 or ranges[k + 1][2] != i
        ramp = seg.ramp if seg else "none"
        ramp = {"both": "both" if first and last else "in" if first else "out" if last else "none",
                "in": "in" if first else "none", "out": "out" if last else "none"}.get(ramp, "none")
        clips.append({"s": s, "e": e, "speed": float(seg.speed) if seg else 1.0, "ramp": ramp,
                      "transition": seg.transition if seg and first and k else "cut",
                      "transition_sec": float(seg.transition_sec) if seg else 0.5})

    if plan.max_duration:
        tl = Timeline(clips, plan.speed)
        capped = []
        for k, c in enumerate(clips):
            room = plan.max_duration - (tl.starts[k] if k else 0.0)
            if room <= 0.05:
                break
            if tl.durs[k] > room:
                c = {**c, "e": round(c["s"] + tl.src_len(k, room), 3)}
            capped.append(c)
        clips = [c for c in capped if c["e"] - c["s"] > 0.05]
    if not clips:
        raise ValueError("The plan removes the whole video; nothing to render.")
    return clips


def compute_timeline(plan: EditPlan, src: Path, info: dict, notes: list | None = None) -> list[tuple[float, float]]:
    return [(c["s"], c["e"]) for c in compute_clips(plan, src, info, notes)]


class Timeline:
    """Where every kept source moment lands in the output: per-clip speed, ramps and overlapping transitions.
    The browser editor uses the same math (app.js), so the live preview matches the render."""

    def __init__(self, clips, speed: float = 1.0):
        self.base = min(max(float(speed), 0.25), 4.0)
        self.clips = [c if isinstance(c, dict) else {"s": c[0], "e": c[1]} for c in clips]
        self.pieces = [self._pieces(c) for c in self.clips]
        self.durs = [sum((e - s) / sp for s, e, sp in p) for p in self.pieces]
        self.ov, self.starts = [], []
        t = 0.0
        for k, c in enumerate(self.clips):
            ov = 0.0
            if k and c.get("transition", "cut") in XFADE:
                ov = min(c.get("transition_sec", 0.5), 0.45 * self.durs[k - 1], 0.45 * self.durs[k])
                ov = round(ov, 3) if ov >= 0.04 else 0.0
            t = t + (self.durs[k - 1] if k else 0.0) - ov
            self.ov.append(ov)
            self.starts.append(t)
        self.total = self.starts[-1] + self.durs[-1] if self.clips else 0.0

    def _pieces(self, c):
        s, e = c["s"], c["e"]
        target = self.base * min(max(c.get("speed", 1.0), 0.2), 5.0)
        ramp = c.get("ramp", "none")
        if ramp == "none" or abs(target - self.base) < 1e-3:
            return [(s, e, target)]
        rl = min(1.0, 0.3 * (e - s)) / RAMP_STEPS     # source seconds per ramp step
        steps = [self.base + (target - self.base) * (j + 1) / (RAMP_STEPS + 1) for j in range(RAMP_STEPS)]
        out, a, b = [], s, e
        head = [(s + j * rl, s + (j + 1) * rl, sp) for j, sp in enumerate(steps)] if ramp in ("in", "both") else []
        tail = [(e - (j + 1) * rl, e - j * rl, sp) for j, sp in enumerate(steps)][::-1] if ramp in ("out", "both") else []
        if head:
            a = head[-1][1]
        if tail:
            b = tail[0][0]
        out = head + ([(a, b, target)] if b - a > 1e-3 else []) + tail
        return [(round(x, 4), round(y, 4), sp) for x, y, sp in out]

    def local(self, k: int, t: float) -> float:
        """Output seconds from the start of clip k to source time t (clamped into the clip)."""
        acc = 0.0
        for s, e, sp in self.pieces[k]:
            if t <= e:
                return acc + max(t - s, 0.0) / sp
            acc += (e - s) / sp
        return acc

    def src_len(self, k: int, out_sec: float) -> float:
        """Source seconds of clip k that play in the first out_sec output seconds."""
        acc = 0.0
        for s, e, sp in self.pieces[k]:
            d = (e - s) / sp
            if out_sec <= acc + d:
                return s + (out_sec - acc) * sp - self.clips[k]["s"]
            acc += d
        return self.clips[k]["e"] - self.clips[k]["s"]

    def out(self, t: float) -> float:
        """Map a SOURCE timestamp onto the OUTPUT timeline. Times inside removed material snap to the start
        of the next kept clip (in source order)."""
        for k, c in enumerate(self.clips):
            if c["s"] <= t <= c["e"]:
                return self.starts[k] + self.local(k, t)
        later = [k for k, c in enumerate(self.clips) if c["s"] > t]
        if later:
            return self.starts[min(later, key=lambda k: self.clips[k]["s"])]
        return self.total


def _timeline(ranges, speed) -> Timeline:
    return ranges if isinstance(ranges, Timeline) else Timeline(ranges, speed)


def source_to_output(t: float, ranges, speed: float = 1.0) -> float:
    """Map a SOURCE timestamp onto the edited OUTPUT timeline (ranges: [(start, end)] or a Timeline)."""
    return _timeline(ranges, speed).out(t)


def color_beats_out(plan: EditPlan, ranges, speed: float, out_dur: float):
    """Color beats as (output_time_ramp_start, ramp_duration, beat), ready to render."""
    tl = _timeline(ranges, speed)
    beats = sorted(plan.color_script, key=lambda b: b.start)
    out = []
    for i, b in enumerate(beats):
        t = 0.0 if i == 0 else tl.out(b.start)
        if i and t >= out_dur - 0.05:
            continue                      # beat lands after the edited video ends
        ramp = 0.0 if i == 0 else min(max(b.transition_sec, 0.0), max(out_dur - t, 0.04))
        start = max(0.0, t - ramp / 2) if i else 0.0     # center the blend on the beat
        if out and start < out[-1][0]:
            start = out[-1][0] + 0.01
        out.append((round(start, 3), round(ramp, 3), b))
    return out


def motion_expr(keyframes, field: str) -> str:
    """ffmpeg expression of t for a keyframed value, eased (smoothstep) between keyframes."""
    ks = sorted(keyframes, key=lambda k: k.time)
    vals = [(k.time, getattr(k, field)) for k in ks]
    expr = f"{vals[-1][1]:.4f}"
    for (t0, v0), (t1, v1) in reversed(list(zip(vals, vals[1:]))):
        if t1 - t0 < 1e-3:
            continue
        u = f"((t-{t0:.3f})/{t1 - t0:.3f})"
        seg = f"({v0:.4f}+({v1 - v0:.4f})*{u}*{u}*(3-2*{u}))"
        expr = f"if(lt(t,{t1:.3f}),{seg},{expr})"
    return f"if(lt(t,{vals[0][0]:.3f}),{vals[0][1]:.4f},{expr})"


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _fit_text(text: str, w: int, h: int, size: float) -> tuple[str, int]:
    """Wrap and size text so it fits 90% of the frame width (bold sans ~0.62em/char)."""
    import textwrap
    want = h * size
    best = (text, 0)
    for lines in (1, 2, 3):
        wrapped = textwrap.wrap(text, width=max(1, -(-len(text) // lines))) or [text]
        longest = max(len(l) for l in wrapped)
        px = min(want, 0.9 * w / (0.62 * longest))
        best = max(best, ("\n".join(wrapped), int(px)), key=lambda b: b[1])
        if px >= want * 0.999:
            break
    return best[0], max(12, best[1])


def _atempo_chain(speed: float) -> list[str]:
    chain, s = [], speed
    while s > 2.0:
        chain.append("atempo=2.0"); s /= 2.0
    while s < 0.5:
        chain.append("atempo=0.5"); s /= 0.5
    if abs(s - 1.0) > 1e-3:
        chain.append(f"atempo={s:.4f}")
    return chain


FONTS = {
    "sans": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
             "C:/Windows/Fonts/arialbd.ttf"],
    "serif": ["/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf", "/Library/Fonts/Georgia Bold.ttf",
              "C:/Windows/Fonts/georgiab.ttf"],
    "mono": ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
             "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf", "/Library/Fonts/Courier New Bold.ttf",
             "C:/Windows/Fonts/courbd.ttf"],
}
FONT_FAMILY = {"sans": "DejaVu Sans", "serif": "DejaVu Serif", "mono": "DejaVu Sans Mono"}
QUALITY_CRF = {"high": 17, "standard": 20, "small": 25}


def font_file(name: str) -> str | None:
    return next((p for p in FONTS.get(name, FONTS["sans"]) if Path(p).exists()), None)


def asset_path(name: str, src: Path) -> Path | None:
    """Uploaded files (music, logos) live in the project's assets folder next to the source video."""
    for cand in (Path(name), src.parent / "assets" / name, src.parent / name):
        if cand.is_file():
            return cand
    return None


def captions_out(words: list[dict], ranges, speed: float = 1.0, max_words: int = 5) -> list[dict]:
    """Transcript words (source seconds) -> caption lines on the edited output timeline.
    Words in removed parts are dropped, so captions always match what is heard."""
    from .transcribe import caption_lines
    tl = _timeline(ranges, speed)
    lines = []
    n = len(tl.clips)
    for k, c in enumerate(tl.clips):
        # a clip's captions show until the middle of the transition into the next clip
        lo = tl.starts[k] + tl.ov[k] / 2
        hi = tl.starts[k + 1] + tl.ov[k + 1] / 2 if k + 1 < n else tl.total
        kept = []
        for w in words:
            if not c["s"] <= (w["start"] + w["end"]) / 2 <= c["e"]:
                continue
            a = max(tl.starts[k] + tl.local(k, max(w["start"], c["s"])), lo)
            b = min(tl.starts[k] + tl.local(k, min(w["end"], c["e"])), hi)
            if b - a > 0.03:
                kept.append({"start": round(a, 3), "end": round(b, 3), "text": w["text"]})
        lines += caption_lines(sorted(kept, key=lambda w: w["start"]), max_words)
    return sorted(lines, key=lambda l: l["start"])


def _ass_time(t: float) -> str:
    cs = int(round(max(t, 0) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_color(hex_: str, alpha: int = 0) -> str:
    h = hex_.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def write_ass(path: Path, lines: list[dict], cap, w: int, h: int) -> Path:
    """Captions as an ASS subtitle file (libass draws them: outline/box, wrapping, fast for long videos)."""
    px = max(12, int(h * cap.size))
    align = {"bottom": 2, "lower_third": 2, "center": 5, "top": 8}[cap.position]
    margin_v = {"bottom": int(h * 0.12), "lower_third": int(h * 0.26), "center": 0, "top": int(h * 0.08)}[cap.position]
    border = 3 if cap.box else 1
    outline = max(1, px // 12) if (cap.outline or cap.box) else 0
    back = _ass_color("#000000", 0x60 if cap.box else 0x80)
    style = (f"Style: Cap,{FONT_FAMILY['sans']},{px},{_ass_color(cap.color)},{_ass_color(cap.color)},"
             f"{_ass_color('#000000') if not cap.box else back},{back},-1,0,0,0,100,100,0,0,{border},{outline},"
             f"{0 if cap.box else max(0, px // 20)},{align},{int(w * 0.06)},{int(w * 0.06)},{margin_v},1")
    events = []
    for ln in lines:
        text = ln["text"].upper() if cap.uppercase else ln["text"]
        text = text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")
        events.append(f"Dialogue: 0,{_ass_time(ln['start'])},{_ass_time(ln['end'])},Cap,,0,0,0,,{text}")
    path.write_text("[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
                    f"PlayResX: {w}\nPlayResY: {h}\n\n[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
                    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    f"{style}\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                    "Effect, Text\n" + "\n".join(events) + "\n", encoding="utf-8")
    return path


def _esc(path: Path) -> str:
    """A file path inside a filtergraph option."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


_FEATURES: dict[str, bool] = {}


def _drawtext_centers_lines() -> bool:
    """ffmpeg 6.1+ can centre each line of multi-line text (older versions left-align them)."""
    if "align" not in _FEATURES:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-h", "filter=drawtext"], capture_output=True, text=True)
        _FEATURES["align"] = "text_align" in out.stdout
    return _FEATURES["align"]


def _text_filter(t, i: int, w: int, h: int, workdir: Path) -> str:
    text, px = _fit_text(t.text, w, h, t.size)
    tf = workdir / f"text{i}.txt"
    tf.write_text(text)
    t0, t1, d = t.start, t.end, 0.35
    ramp = f"min(1,max(0,(t-{t0})/{d}))"
    ypos = {"top": "h*0.08", "center": "(h-text_h)/2", "bottom": "h*0.85-text_h", "lower_third": "h*0.72"}[t.position]
    size = str(px)
    if t.animation == "slide_up":
        ypos = f"{ypos}+(1-{ramp})*h*0.06"
    if t.animation == "pop":
        size = f"'{px}*(0.55+0.45*min(1,max(0,(t-{t0})/0.22)))'"
    draw = (f"drawtext=textfile={_esc(tf)}:fontsize={size}:line_spacing={px // 5}:"
            f"fontcolor=0x{t.color.lstrip('#')}:x=(w-text_w)/2:y='{ypos}':enable='between(t,{t0},{t1})'")
    if t.animation in ("fade", "slide_up", "pop"):
        out = f"min(1,max(0,({t1}-t)/{d}))"
        draw += f":alpha='min({ramp},{out})'"
    if (font := font_file(t.font)):
        draw += f":fontfile={_esc(Path(font))}"
    if "\n" in text and _drawtext_centers_lines():
        draw += ":text_align=C"
    if t.box:
        draw += ":box=1:boxcolor=black@0.45:boxborderw=18"
    if t.outline:
        draw += f":borderw={max(2, px // 14)}:bordercolor=black@0.85"
    return draw


def output_size(plan: EditPlan, w: int, h: int, preview: bool, export: dict | None) -> tuple[int, int]:
    """Frame size after reframing and the preview/export resolution cap."""
    if plan.reframe.aspect in ASPECTS:
        target = ASPECTS[plan.reframe.aspect]
        if plan.reframe.mode == "crop":
            w, h = (h * target, h) if w / h > target else (w, w / target)
        else:                                   # whole frame on a background: keep the long side
            long = max(w, h)
            w, h = (long, long / target) if target >= 1 else (long * target, long)
    cap = 540 if preview else (export or {}).get("height")
    if cap and min(w, h) > cap:
        k = cap / min(w, h)
        w, h = w * k, h * k
    return _even(w), _even(h)


def _cut_graph(tl: Timeline, has_voice: bool, fps: float) -> list[str]:
    """Trim every clip (in pieces when it has a speed ramp), apply clip speeds, and join the clips:
    plain cuts with concat, transitions with xfade/acrossfade. Outputs [vc] and, with sound, [ac]."""
    f = []
    runs, cur = [], []                      # runs of clips joined by plain cuts
    for k in range(len(tl.clips)):
        if k and tl.ov[k] > 0:
            runs.append(cur)
            cur = []
        cur.append(k)
    runs.append(cur)
    n_out = 0
    labels = []                             # (video, audio, duration) per run
    for r, run in enumerate(runs):
        parts = []
        for k in run:
            for j, (s, e, sp) in enumerate(tl.pieces[k]):
                tag = f"{k}_{j}"
                vs = "" if abs(sp - 1) < 1e-3 else f"/{sp:.5f}"
                f.append(f"[0:v]trim=start={s}:end={e},setpts=(PTS-STARTPTS){vs}[v{tag}]")
                if has_voice:
                    a = ",".join([f"atrim=start={s}:end={e}", "asetpts=PTS-STARTPTS", *_atempo_chain(sp),
                                  "aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo"])
                    f.append(f"[0:a]{a}[a{tag}]")
                parts.append(tag)
        n = len(parts)
        ins = "".join(f"[v{t}]" + (f"[a{t}]" if has_voice else "") for t in parts)
        f.append(f"{ins}concat=n={n}:v=1:a={1 if has_voice else 0}[rv{r}]" + (f"[ra{r}]" if has_voice else ""))
        if len(runs) > 1:                   # xfade needs a constant frame rate and matching time bases
            f.append(f"[rv{r}]settb=AVTB,fps={fps:.4f}[rf{r}]")
            labels.append((f"rf{r}", f"ra{r}", sum(tl.durs[k] for k in run) - sum(tl.ov[k] for k in run[1:])))
        else:
            labels.append((f"rv{r}", f"ra{r}", 0.0))
    if len(runs) == 1:
        f.append("[rv0]null[vc]")
        if has_voice:
            f.append("[ra0]anull[ac]")
        return f
    v, a, acc = labels[0][0], labels[0][1], labels[0][2]
    for r in range(1, len(runs)):
        k = runs[r][0]
        ov, kind = tl.ov[k], XFADE[tl.clips[k]["transition"]]
        nv, na, d = labels[r]
        last = r == len(runs) - 1
        f.append(f"[{v}][{nv}]xfade=transition={kind}:duration={ov:.3f}:offset={acc - ov:.3f}"
                 + ("[vc]" if last else f"[x{r}]"))
        if has_voice:
            f.append(f"[{a}][{na}]acrossfade=d={ov:.3f}:c1=tri:c2=tri" + ("[ac]" if last else f"[y{r}]"))
        v, a, acc = f"x{r}", f"y{r}", acc + d - ov
    return f


def build_command(plan: EditPlan, src: Path, out: Path, workdir: Path, analysis: dict | None = None,
                  preview: bool = False, preset: str | None = None,
                  export: dict | None = None) -> tuple[list[str], dict]:
    """export: optional {"height": 1080, "fps": 30, "quality": "high|standard|small", "format": "mp4|webm|gif"}"""
    info = probe(src)
    notes: list[str] = []
    export = dict(export or {})
    fmt = export.get("format", "mp4")
    if fmt == "gif":                          # GIFs are for short loops: small frames keep them fast and light
        export["height"] = min(export.get("height") or 480, 480)
    clips = compute_clips(plan, src, info, notes)
    ranges = [(c["s"], c["e"]) for c in clips]
    tl = Timeline(clips, plan.speed)
    has_voice = info["has_audio"] and not plan.audio.mute and fmt != "gif"
    speed = tl.base
    out_dur = round(tl.total, 3)
    fx, rf = plan.effects, plan.reframe

    inputs = ["-i", str(src)]
    music = asset_path(plan.music.file, src) if plan.music.file else None
    if plan.music.file and not music:
        notes.append(f"note: music file '{plan.music.file}' not found; rendered without music")
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
    images = []                               # (overlay, ffmpeg input index)
    for im in plan.images:
        path = asset_path(im.file, src)
        if not path:
            notes.append(f"note: image '{im.file}' not found; skipped")
            continue
        inputs += ["-loop", "1", "-i", str(path)]
        images.append((im, 1 + (1 if music else 0) + len(images)))
    with_audio = (has_voice or bool(music)) and fmt != "gif"

    f = _cut_graph(tl, has_voice, info.get("fps") or 30)

    # ---- picture: speed, stabilize, zoom, flip, reframe, size, sharpen
    sw, sh = info["width"], info["height"]
    w, h = output_size(plan, sw, sh, preview, export)
    v = []
    if fx.stabilize:
        v.append("deshake")
    if fx.flip:
        v.append("hflip")
    zoom = min(max(fx.zoom, 1.0), 3.0)
    fxp, fyp = min(max(rf.focus_x, 0), 1), min(max(rf.focus_y, 0), 1)
    if rf.aspect in ASPECTS and rf.mode == "crop":
        target = ASPECTS[rf.aspect]
        cw, ch = (sh * target, sh) if sw / sh > target else (sw, sw / target)
        cw, ch = _even(cw / zoom), _even(ch / zoom)
        v.append(f"crop={cw}:{ch}:{int((sw - cw) * fxp)}:{int((sh - ch) * fyp)}")
        v.append(f"scale={w}:{h}:flags=lanczos")
        f.append("[vc]" + ",".join(v) + "[vr]")
    else:
        if zoom > 1.001:
            cw, ch = _even(sw / zoom), _even(sh / zoom)
            v.append(f"crop={cw}:{ch}:{int((sw - cw) * fxp)}:{int((sh - ch) * fyp)}")
        if rf.aspect in ASPECTS:                 # whole frame on a blurred or black background
            fit = f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1"
            if rf.mode == "black":
                f.append("[vc]" + ",".join(v + [fit, f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"]) + "[vr]")
            else:
                bw, bh = _even(w / 4), _even(h / 4)
                r = max(1, min(12, min(bw, bh) // 4 - 1))   # boxblur limit: half the chroma plane
                f.append("[vc]" + ",".join(v + ["split=2"]) + "[bgs][fgs]")
                f.append(f"[bgs]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
                         f"boxblur={r}:3,scale={w}:{h},setsar=1[bg]")
                f.append(f"[fgs]{fit}[fg]")
                f.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[vr]")
        else:
            f.append("[vc]" + ",".join(v + [f"scale={w}:{h}:flags=lanczos"]) + "[vr]")
    pre = []
    if fx.sharpen > 0:
        pre.append(f"unsharp=5:5:{min(fx.sharpen, 1) * 1.6:.2f}")
    if export.get("fps"):
        pre.append(f"fps={int(export['fps'])}")

    stats = (analysis or {}).get("color", {})

    def prepare(raw):
        lk = resolve_look(raw)
        gains = balance_gains(stats) if lk.auto_balance and stats else (1.0, 1.0, 1.0)
        if lk.auto_balance and stats:
            lk = lk.model_copy(update={"exposure": lk.exposure + auto_exposure(stats)})
        return lk, gains

    look, gains = prepare(plan.look)
    beats = color_beats_out(plan, tl, speed, out_dur)
    if len(beats) == 1:                      # a single beat just replaces the main grade
        beat_look = beats[0][2].look.model_copy(update={"vignette": 0.0, "grain": 0.0})
        cube = write_cube(workdir / "grade.cube", *prepare(beat_look))
    else:
        cube = write_cube(workdir / "grade.cube", look, gains)

    texture = []                             # filters applied right after grading
    if look.vignette > 0:
        texture.append(f"vignette=angle={min(look.vignette, 1) * math.pi / 3:.4f}")
    if look.grain > 0:
        texture.append(f"noise=alls={int(min(look.grain, 1) * 22)}:allf=t")

    # ---- grade -> [vg]
    if len(beats) < 2:
        f.append("[vr]" + ",".join(pre + [f"lut3d=file={_esc(cube)}:interp=tetrahedral"] + texture) + "[vg]")
    else:
        # Color script: grade N copies with N LUTs, then crossfade between them over time.
        n_b = len(beats)
        f.append("[vr]" + ",".join(pre + ["format=gbrp", f"split={n_b}"]) + "".join(f"[g{i}]" for i in range(n_b)))
        for i, (_, _, beat) in enumerate(beats):
            beat_look = beat.look.model_copy(update={"vignette": 0.0, "grain": 0.0})
            bcube = write_cube(workdir / f"beat{i}.cube", *prepare(beat_look))
            f.append(f"[g{i}]lut3d=file={_esc(bcube)}:interp=tetrahedral,format=gbrp[l{i}]")
        prev = "l0"
        for i in range(1, n_b):
            t0, dur = beats[i][0], max(beats[i][1], 0.04)
            weight = f"clip((T-{t0:.3f})/{dur:.3f},0,1)"
            f.append(f"[{prev}][l{i}]blend=all_expr='A*(1-{weight})+B*{weight}'[m{i}]")
            prev = f"m{i}"
        f.append(f"[{prev}]" + ",".join(texture + ["format=yuv420p"]) + "[vg]")

    # ---- camera moves (keyframed zoom/pan on the finished frame, under logos and text)
    cur = "vg"
    if fx.keyframes:
        z, kx, ky = (motion_expr(fx.keyframes, k) for k in ("zoom", "x", "y"))
        f.append(f"[vg]scale=w='trunc(iw*max({z},1)/2)*2':h='trunc(ih*max({z},1)/2)*2':eval=frame:flags=bicubic,"
                 f"crop={w}:{h}:'(iw-{w})*clip({kx},0,1)':'(ih-{h})*clip({ky},0,1)',setsar=1[vk]")
        cur = "vk"

    # ---- logos / stickers
    for k, (im, idx) in enumerate(images):
        iw = _even(max(8, w * min(max(im.size, 0.02), 1.0)))
        m = int(min(w, h) * 0.04)
        x, y = {"top_left": (f"{m}", f"{m}"), "top_right": (f"W-w-{m}", f"{m}"),
                "bottom_left": (f"{m}", f"H-h-{m}"), "bottom_right": (f"W-w-{m}", f"H-h-{m}"),
                "center": ("(W-w)/2", "(H-h)/2")}[im.position]
        end = im.end if im.end is not None else out_dur + 1
        f.append(f"[{idx}:v]scale={iw}:-2,format=rgba,colorchannelmixer=aa={min(max(im.opacity, 0), 1):.2f}[img{k}]")
        f.append(f"[{cur}][img{k}]overlay={x}:{y}:shortest=1:enable='between(t,{im.start},{end})'[ov{k}]")
        cur = f"ov{k}"

    # ---- text, captions, fades
    post = [_text_filter(t, i, w, h, workdir) for i, t in enumerate(plan.text_overlays)]
    words = ((analysis or {}).get("transcript") or {}).get("words") or []
    if plan.captions.enabled:
        if not words:
            notes.append("note: no transcript yet, so no captions (use Generate captions)")
        else:
            lines = captions_out(words, tl, max_words=plan.captions.max_words)
            ass = write_ass(workdir / "captions.ass", lines, plan.captions, w, h)
            fdir = Path(font_file("sans") or "/usr/share/fonts").parent
            post.append(f"subtitles=filename={_esc(ass)}:fontsdir={_esc(fdir)}")
    tr = plan.transitions
    if tr.fade_in > 0:
        post.append(f"fade=t=in:st=0:d={tr.fade_in}")
    if tr.fade_out > 0:
        post.append(f"fade=t=out:st={max(0, out_dur - tr.fade_out):.3f}:d={tr.fade_out}")
    post.append("format=yuv420p")
    if fmt == "gif":
        gw = min(w, 480)
        post = post[:-1] + [f"fps={min(int(export.get('fps') or 12), 15)}", f"scale={_even(gw)}:-2:flags=lanczos",
                            "split=2[gp1][gp2];[gp1]palettegen=stats_mode=diff[pal];[gp2][pal]paletteuse=dither=bayer:bayer_scale=4"]
    f.append(f"[{cur}]" + ",".join(post) + "[vout]")

    # ---- sound: voice cleanup, music, ducking
    if with_audio:
        voice = None
        if has_voice:
            a = []
            if abs(plan.audio.volume - 1) > 1e-3:
                a.append(f"volume={min(max(plan.audio.volume, 0), 3):.2f}")
            if plan.audio.denoise:
                a.append("afftdn=nf=-25:tn=1")
            if plan.audio.enhance_voice:
                a += ["highpass=f=80", "equalizer=f=250:t=q:w=1:g=-2", "equalizer=f=3500:t=q:w=1.2:g=3",
                      "acompressor=threshold=0.08:ratio=3:attack=8:release=180:makeup=1.6"]
            if plan.audio.normalize:
                a.append(f"loudnorm=I={plan.audio.target_lufs}:TP=-1.5:LRA=11")
            if tr.fade_in > 0:
                a.append(f"afade=t=in:st=0:d={tr.fade_in}")
            if tr.fade_out > 0:
                a.append(f"afade=t=out:st={max(0, out_dur - tr.fade_out):.3f}:d={tr.fade_out}")
            a.append("aresample=48000")
            f.append("[ac]" + ",".join(a) + "[voice]")
            voice = "voice"
        if music:
            mu = plan.music
            m = [f"atrim=0:{out_dur:.3f}", "asetpts=PTS-STARTPTS", f"volume={min(max(mu.volume, 0), 2):.2f}",
                 "aresample=48000", "aformat=channel_layouts=stereo"]
            if tr.fade_in > 0:
                m.append(f"afade=t=in:st=0:d={tr.fade_in}")
            if mu.fade_out > 0:
                m.append(f"afade=t=out:st={max(0, out_dur - mu.fade_out):.3f}:d={mu.fade_out}")
            f.append("[1:a]" + ",".join(m) + "[mus]")
            if voice and mu.duck:
                f.append("[voice]asplit=2[vmix][vkey]")
                f.append("[mus][vkey]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=400[duck]")
                f.append("[vmix][duck]amix=inputs=2:duration=first:normalize=0[aout]")
            elif voice:
                f.append("[voice][mus]amix=inputs=2:duration=first:normalize=0[aout]")
            else:
                f.append(f"[mus]apad,atrim=0:{out_dur:.3f}[aout]")
        else:
            f[-1] = f[-1].replace("[voice]", "[aout]")

    graph = workdir / "graph.txt"
    graph.write_text(";\n".join(f))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
           "-filter_complex_script", str(graph), "-map", "[vout]"]
    crf = QUALITY_CRF.get(export.get("quality", ""), 23 if preview else 19)
    if fmt == "gif":
        cmd += ["-loop", "0", str(out)]
    elif fmt == "webm":
        if with_audio:
            cmd += ["-map", "[aout]", "-c:a", "libopus", "-b:a", "128k"]
        cmd += ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(crf + 12), "-deadline", "realtime",
                "-cpu-used", "8", "-row-mt", "1", "-t", f"{out_dur:.3f}", str(out)]
    else:
        if with_audio:
            cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
        cmd += ["-c:v", "libx264", "-preset", preset or x264_preset(preview), "-crf", str(crf),
                "-t", f"{out_dur:.3f}", "-movflags", "+faststart", str(out)]
    summary = {"segments": len(ranges), "source_kept_sec": round(sum(e - s for s, e in ranges), 2),
               "output_sec": round(out_dur, 2), "size": f"{w}x{h}", "lut": str(cube)}
    if beats:
        summary["color_script"] = [f"{t:.1f}s {b.mood}" for t, _, b in beats]
    if notes:
        summary["notes"] = notes
    # machine-readable timeline for editors (not printed by the CLI)
    summary["timeline"] = {"ranges": [[s, e] for s, e in ranges], "speed": speed,
                           "clips": [{k: c[k] for k in ("speed", "ramp", "transition", "transition_sec")} for c in clips],
                           "beats": [[t, ramp, b.mood, b.look.base_look] for t, ramp, b in beats]}
    return cmd, summary


class RenderStopped(Exception):
    """The render was stopped on request (should_stop returned True)."""


def _run_ffmpeg(cmd: list[str], should_stop=None) -> tuple[int, str]:
    if should_stop is None:
        res = subprocess.run(cmd, capture_output=True, text=True)
        return res.returncode, res.stderr
    with tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err, text=True)
        while True:
            try:
                code = proc.wait(timeout=0.3)
                break
            except subprocess.TimeoutExpired:
                if should_stop():
                    proc.kill()
                    proc.wait()
                    raise RenderStopped()
        err.seek(0)
        return code, err.read()


def render(plan: EditPlan, src: Path, out: Path, analysis: dict | None = None, preview=False,
           keep_lut: Path | None = None, preset: str | None = None, should_stop=None,
           export: dict | None = None) -> dict:
    """should_stop: optional callable polled during the render; returning True kills ffmpeg.
    export: resolution/fps/quality/format options for the final file (see build_command)."""
    with tempfile.TemporaryDirectory(prefix="cutsmith-") as tmp:
        cmd, summary = build_command(plan, src, out, Path(tmp), analysis, preview, preset, export)
        code, stderr = _run_ffmpeg(cmd, should_stop)
        if code != 0:
            raise RuntimeError(f"ffmpeg failed:\n{stderr[-2000:]}")
        if keep_lut:
            shutil.copy(summary["lut"], keep_lut)
            summary["lut"] = str(keep_lut)
        else:
            summary.pop("lut")
    return summary
