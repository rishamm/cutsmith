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

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
def x264_preset(preview: bool) -> str:
    """Encoder speed. 'faster' keeps exports close to 'medium' quality at about twice the speed."""
    if preview:
        return os.environ.get("CUTSMITH_PREVIEW_PRESET", "veryfast")
    return os.environ.get("CUTSMITH_EXPORT_PRESET", "faster")


ASPECTS = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:5": 4 / 5}


def _subtract(ranges, cuts):
    """Remove the `cuts` intervals from the `ranges` intervals."""
    out = []
    for s, e in ranges:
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
        out.extend(pieces)
    return out


def compute_timeline(plan: EditPlan, src: Path, info: dict, notes: list | None = None) -> list[tuple[float, float]]:
    dur = info["duration"]
    ranges = [(max(0.0, s.start), min(dur, s.end)) for s in plan.keep_segments] or [(0.0, dur)]
    ranges = [(s, e) for s, e in ranges if e - s > 0.05]

    sr = plan.silence_removal
    if sr.enabled and info["has_audio"]:
        sil = detect_silences(src, sr.threshold_db, sr.min_silence_sec)
        cuts = [(s + sr.padding_sec, min(e, dur) - sr.padding_sec) for s, e in sil]
        cuts = [(s, e) for s, e in cuts if e - s > 0.05]
        trimmed = _subtract(ranges, cuts)
        before = sum(e - s for s, e in ranges)
        after = sum(e - s for s, e in trimmed if e - s >= 0.15)
        if after < max(1.0, 0.2 * before):
            # Nearly everything reads as "silence": music, ambience or quiet speech below the
            # threshold. Cutting would leave (almost) nothing, so keep the footage instead.
            if notes is not None:
                notes.append(f"note: pause removal skipped: it would have kept only {after:.1f}s of {before:.1f}s "
                             f"(the audio is quieter than {sr.threshold_db:g} dB almost everywhere, e.g. no speech)")
        else:
            ranges = trimmed
    ranges = [(round(s, 3), round(e, 3)) for s, e in ranges if e - s >= 0.15]

    if plan.max_duration:
        budget = plan.max_duration * plan.speed      # source seconds allowed
        capped = []
        for s, e in ranges:
            if budget <= 0.05:
                break
            take = min(e - s, budget)
            capped.append((s, round(s + take, 3)))
            budget -= take
        ranges = capped
    if not ranges:
        raise ValueError("The plan removes the whole video; nothing to render.")
    return ranges


def source_to_output(t: float, ranges, speed: float) -> float:
    """Map a SOURCE timestamp onto the edited OUTPUT timeline.
    Times inside removed material snap to the start of the next kept range."""
    acc = 0.0
    for s, e in ranges:
        if t < s:
            return acc / speed
        if t <= e:
            return (acc + t - s) / speed
        acc += e - s
    return acc / speed


def color_beats_out(plan: EditPlan, ranges, speed: float, out_dur: float):
    """Color beats as (output_time_ramp_start, ramp_duration, beat), ready to render."""
    beats = sorted(plan.color_script, key=lambda b: b.start)
    out = []
    for i, b in enumerate(beats):
        t = 0.0 if i == 0 else source_to_output(b.start, ranges, speed)
        if i and t >= out_dur - 0.05:
            continue                      # beat lands after the edited video ends
        ramp = 0.0 if i == 0 else min(max(b.transition_sec, 0.0), max(out_dur - t, 0.04))
        start = max(0.0, t - ramp / 2) if i else 0.0     # center the blend on the beat
        if out and start < out[-1][0]:
            start = out[-1][0] + 0.01
        out.append((round(start, 3), round(ramp, 3), b))
    return out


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


def build_command(plan: EditPlan, src: Path, out: Path, workdir: Path, analysis: dict | None = None,
                  preview: bool = False, preset: str | None = None) -> tuple[list[str], dict]:
    info = probe(src)
    notes: list[str] = []
    ranges = compute_timeline(plan, src, info, notes)
    has_audio = info["has_audio"] and not plan.audio.mute
    speed = min(max(plan.speed, 0.25), 4.0)
    out_dur = sum(e - s for s, e in ranges) / speed

    f = []
    for i, (s, e) in enumerate(ranges):
        f.append(f"[0:v]trim=start={s}:end={e},setpts=PTS-STARTPTS[v{i}]")
        if has_audio:
            f.append(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{i}]")
    n = len(ranges)
    ins = "".join(f"[v{i}]" + (f"[a{i}]" if has_audio else "") for i in range(n))
    f.append(f"{ins}concat=n={n}:v=1:a={1 if has_audio else 0}[vc]" + ("[ac]" if has_audio else ""))

    # ---- video chain
    v = []
    if abs(speed - 1) > 1e-3:
        v.append(f"setpts=PTS/{speed}")
    w, h = info["width"], info["height"]
    if plan.reframe.aspect in ASPECTS:
        target = ASPECTS[plan.reframe.aspect]
        if w / h > target:
            cw, ch = _even(h * target), _even(h)
        else:
            cw, ch = _even(w), _even(w / target)
        x = int((w - cw) * min(max(plan.reframe.focus_x, 0), 1))
        y = int((h - ch) * min(max(plan.reframe.focus_y, 0), 1))
        v.append(f"crop={cw}:{ch}:{x}:{y}")
        w, h = cw, ch
    if preview and h > 540:
        w, h = _even(w * 540 / h), 540
    v.append(f"scale={_even(w)}:{_even(h)}:flags=lanczos")

    stats = (analysis or {}).get("color", {})

    def prepare(raw):
        lk = resolve_look(raw)
        gains = balance_gains(stats) if lk.auto_balance and stats else (1.0, 1.0, 1.0)
        if lk.auto_balance and stats:
            lk = lk.model_copy(update={"exposure": lk.exposure + auto_exposure(stats)})
        return lk, gains

    look, gains = prepare(plan.look)
    beats = color_beats_out(plan, ranges, speed, out_dur)
    if len(beats) == 1:                      # a single beat just replaces the main grade
        beat_look = beats[0][2].look.model_copy(update={"vignette": 0.0, "grain": 0.0})
        cube = write_cube(workdir / "grade.cube", *prepare(beat_look))
    else:
        cube = write_cube(workdir / "grade.cube", look, gains)

    post = []                                # filters applied after grading
    if look.vignette > 0:
        post.append(f"vignette=angle={min(look.vignette, 1) * math.pi / 3:.4f}")
    if look.grain > 0:
        post.append(f"noise=alls={int(min(look.grain, 1) * 22)}:allf=t")

    font = next((p for p in FONT_CANDIDATES if Path(p).exists()), None)
    for i, t in enumerate(plan.text_overlays):
        text, px = _fit_text(t.text, _even(w), _even(h), t.size)
        tf = workdir / f"text{i}.txt"
        tf.write_text(text)
        ypos = {"top": "h*0.08", "center": "(h-text_h)/2", "bottom": "h*0.85-text_h",
                "lower_third": "h*0.72"}[t.position]
        draw = (f"drawtext=textfile={tf}:fontsize={px}:line_spacing={px // 5}:fontcolor=0x{t.color.lstrip('#')}:"
                f"x=(w-text_w)/2:y={ypos}:enable='between(t,{t.start},{t.end})'")
        if font:
            draw += f":fontfile={font}"
        if t.box:
            draw += ":box=1:boxcolor=black@0.45:boxborderw=18"
        post.append(draw)

    tr = plan.transitions
    if tr.fade_in > 0:
        post.append(f"fade=t=in:st=0:d={tr.fade_in}")
    if tr.fade_out > 0:
        post.append(f"fade=t=out:st={max(0, out_dur - tr.fade_out):.3f}:d={tr.fade_out}")
    post.append("format=yuv420p")

    if len(beats) < 2:
        f.append("[vc]" + ",".join(v + [f"lut3d=file={cube}:interp=tetrahedral"] + post) + "[vout]")
    else:
        # Color script: grade N copies with N LUTs, then crossfade between them over time.
        n_b = len(beats)
        f.append("[vc]" + ",".join(v + ["format=gbrp", f"split={n_b}"]) + "".join(f"[g{i}]" for i in range(n_b)))
        for i, (_, _, beat) in enumerate(beats):
            beat_look = beat.look.model_copy(update={"vignette": 0.0, "grain": 0.0})
            bcube = write_cube(workdir / f"beat{i}.cube", *prepare(beat_look))
            f.append(f"[g{i}]lut3d=file={bcube}:interp=tetrahedral,format=gbrp[l{i}]")
        prev = "l0"
        for i in range(1, n_b):
            t0, dur = beats[i][0], max(beats[i][1], 0.04)
            weight = f"clip((T-{t0:.3f})/{dur:.3f},0,1)"
            f.append(f"[{prev}][l{i}]blend=all_expr='A*(1-{weight})+B*{weight}'[m{i}]")
            prev = f"m{i}"
        f.append(f"[{prev}]" + ",".join(post) + "[vout]")

    # ---- audio chain
    if has_audio:
        a = _atempo_chain(speed)
        if plan.audio.normalize:
            a.append(f"loudnorm=I={plan.audio.target_lufs}:TP=-1.5:LRA=11")
        if tr.fade_in > 0:
            a.append(f"afade=t=in:st=0:d={tr.fade_in}")
        if tr.fade_out > 0:
            a.append(f"afade=t=out:st={max(0, out_dur - tr.fade_out):.3f}:d={tr.fade_out}")
        a.append("aresample=48000")
        f.append("[ac]" + ",".join(a) + "[aout]")

    graph = workdir / "graph.txt"
    graph.write_text(";\n".join(f))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
           "-filter_complex_script", str(graph), "-map", "[vout]"]
    if has_audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-preset", preset or x264_preset(preview),
            "-crf", "23" if preview else "19", "-movflags", "+faststart", str(out)]
    summary = {"segments": len(ranges), "source_kept_sec": round(sum(e - s for s, e in ranges), 2),
               "output_sec": round(out_dur, 2), "size": f"{_even(w)}x{_even(h)}", "lut": str(cube)}
    if beats:
        summary["color_script"] = [f"{t:.1f}s {b.mood}" for t, _, b in beats]
    if notes:
        summary["notes"] = notes
    # machine-readable timeline for editors (not printed by the CLI)
    summary["timeline"] = {"ranges": [[s, e] for s, e in ranges], "speed": speed,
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
           keep_lut: Path | None = None, preset: str | None = None, should_stop=None) -> dict:
    """should_stop: optional callable polled during the render; returning True kills ffmpeg."""
    with tempfile.TemporaryDirectory(prefix="cutsmith-") as tmp:
        cmd, summary = build_command(plan, src, out, Path(tmp), analysis, preview, preset)
        code, stderr = _run_ffmpeg(cmd, should_stop)
        if code != 0:
            raise RuntimeError(f"ffmpeg failed:\n{stderr[-2000:]}")
        if keep_lut:
            shutil.copy(summary["lut"], keep_lut)
            summary["lut"] = str(keep_lut)
        else:
            summary.pop("lut")
    return summary
