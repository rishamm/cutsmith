"""Footage analysis: what the planner needs to know before deciding edits."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import numpy as np


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def probe(path: Path) -> dict:
    out = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    data = json.loads(out.stdout)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    if v is None:
        raise SystemExit(f"{path} has no video stream")
    num, den = (v.get("avg_frame_rate") or "30/1").split("/")
    return {
        "duration": float(data["format"].get("duration", v.get("duration", 0))),
        "width": int(v["width"]), "height": int(v["height"]),
        "fps": round(float(num) / float(den or 1), 3),
        "has_audio": a is not None,
    }


SILENCE_RE = (re.compile(r"silence_start: (-?[\d.]+)"), re.compile(r"silence_end: ([\d.]+)"))


def _silences(stderr: str) -> list[tuple[float, float]]:
    starts = [float(x) for x in SILENCE_RE[0].findall(stderr)]
    ends = [float(x) for x in SILENCE_RE[1].findall(stderr)]
    if len(ends) < len(starts):          # silence runs to the end of the file
        ends.append(float("inf"))
    return [(max(0.0, s), e) for s, e in zip(starts, ends)]


_SILENCE_CACHE: dict[tuple, list] = {}


def _silence_key(path: Path, threshold_db, min_len) -> tuple:
    st = Path(path).stat()
    return (str(Path(path).resolve()), st.st_mtime_ns, st.st_size, float(threshold_db), float(min_len))


def detect_silences(path: Path, threshold_db=-35.0, min_len=0.6) -> list[tuple[float, float]]:
    """Pauses in the audio. Cached per file and settings, so re-renders don't re-scan the sound."""
    key = _silence_key(path, threshold_db, min_len)
    if key in _SILENCE_CACHE:
        return list(_SILENCE_CACHE[key])
    # -vn: audio only. Without it ffmpeg also decodes every video frame for nothing.
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-vn", "-i", str(path), "-af",
                f"silencedetect=noise={threshold_db}dB:d={min_len}", "-f", "null", "-"])
    _SILENCE_CACHE[key] = _silences(out.stderr)
    return list(_SILENCE_CACHE[key])


def _scene_filter(threshold: float) -> str:
    # Scene scores on a small copy: same cuts, a fraction of the work.
    return f"scale=320:-2,select='gt(scene,{threshold})',showinfo"


def detect_scenes(path: Path, threshold=0.3) -> list[float]:
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vf", _scene_filter(threshold),
                "-an", "-f", "null", "-"])
    return [round(float(t), 2) for t in re.findall(r"pts_time:([\d.]+)", out.stderr)]


def color_stats(path: Path, samples=12, info: dict | None = None) -> dict:
    """Average RGB and luma over the video's keyframes (only keyframes are decoded, so it's fast)."""
    info = info or probe(path)
    out = subprocess.run(["ffmpeg", "-v", "error", "-skip_frame", "nokey", "-i", str(path), "-vf", "scale=64:36",
                          "-fps_mode", "passthrough", "-frames:v", "240", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True)
    px = np.frombuffer(out.stdout, dtype=np.uint8)
    if px.size < 64 * 36 * 3 * 3:          # few keyframes (short clip): sample evenly instead
        fps = max(samples / max(info["duration"], 0.1), 0.05)
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={fps:.4f},scale=64:36",
                              "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        px = np.frombuffer(out.stdout, dtype=np.uint8)
    px = px.reshape(-1, 3) / 255.0
    if px.size == 0:
        return {}
    r, g, b = px.mean(axis=0)
    luma = float((px @ np.array([0.2126, 0.7152, 0.0722])).mean())
    sat = float((px.max(axis=1) - px.min(axis=1)).mean())
    return {"r": round(float(r), 4), "g": round(float(g), 4), "b": round(float(b), 4),
            "luma": round(luma, 4), "saturation": round(sat, 4)}


def loudness(path: Path) -> float | None:
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-vn", "-i", str(path), "-af", "ebur128=framelog=quiet",
                "-f", "null", "-"])
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", out.stderr)
    return float(m[-1]) if m else None


def strip_size(info: dict) -> tuple[int, int, int]:
    """Timeline filmstrip: (frames, thumb width, thumb height)."""
    frames = int(min(120, max(8, info["duration"])))      # about one thumbnail per second, capped
    th = 72
    tw = max(16, int(round(th * info["width"] / info["height"] / 2)) * 2)
    return frames, tw, th


def _video_pass(path: Path, info: dict, threshold: float, strips_dir: Path | None) -> list[float]:
    """One decode of the picture: scene cuts, plus the timeline filmstrip if asked."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path)]
    if strips_dir:
        frames, tw, th = strip_size(info)
        rate = frames / max(info["duration"], 0.1)
        cmd += ["-filter_complex", f"[0:v]split=2[a][b];[a]{_scene_filter(threshold)}[s];"
                                   f"[b]fps={rate:.6f},scale={tw}:{th},tile={frames}x1[f]",
                "-map", "[s]", "-an", "-f", "null", "-",
                "-map", "[f]", "-frames:v", "1", "-q:v", "5", "-y", str(strips_dir / "filmstrip.jpg")]
    else:
        cmd += ["-vf", _scene_filter(threshold), "-an", "-f", "null", "-"]
    out = _run(cmd)
    return [round(float(t), 2) for t in re.findall(r"pts_time:([\d.]+)", out.stderr)]


def _audio_pass(path: Path, strips_dir: Path | None, threshold_db=-35.0, min_len=0.6):
    """One decode of the sound: pauses, loudness, plus the waveform image if asked."""
    chain = f"silencedetect=noise={threshold_db}dB:d={min_len},ebur128=framelog=quiet"
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-vn", "-i", str(path)]
    if strips_dir:
        cmd += ["-filter_complex", f"[0:a]asplit=2[a][b];[a]{chain}[m];"
                                   "[b]aformat=channel_layouts=mono,showwavespic=s=4000x96:colors=#5b7fb5[w]",
                "-map", "[m]", "-f", "null", "-",
                "-map", "[w]", "-frames:v", "1", "-y", str(strips_dir / "waveform.png")]
    else:
        cmd += ["-af", chain, "-f", "null", "-"]
    out = _run(cmd)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", out.stderr)
    sil = _silences(out.stderr)
    _SILENCE_CACHE[_silence_key(path, threshold_db, min_len)] = sil
    return sil, (float(m[-1]) if m else None)


def analyze(path: Path, strips_dir: Path | None = None) -> dict:
    """Probe, then run the picture, sound and color passes at the same time.
    With strips_dir, the timeline filmstrip and waveform are made in the same passes."""
    from concurrent.futures import ThreadPoolExecutor
    info = probe(path)
    with ThreadPoolExecutor(max_workers=3) as pool:
        scenes = pool.submit(_video_pass, path, info, 0.3, strips_dir)
        color = pool.submit(color_stats, path, 12, info)
        sound = pool.submit(_audio_pass, path, strips_dir) if info["has_audio"] else None
        report = {"file": path.name, **info, "scenes": scenes.result(), "color": color.result()}
        if sound:
            sil, lufs = sound.result()
            report["silences"] = [(round(s, 2), round(min(e, info["duration"]), 2)) for s, e in sil]
            report["silence_total_sec"] = round(sum(min(e, info["duration"]) - s for s, e in sil), 2)
            report["loudness_lufs"] = lufs
    if strips_dir:
        frames, tw, th = strip_size(info)
        report["strips"] = {"frames": frames, "w": tw, "h": th, "filmstrip": (strips_dir / "filmstrip.jpg").exists(),
                            "waveform": (strips_dir / "waveform.png").exists()}
    return report
