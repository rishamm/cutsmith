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


def detect_silences(path: Path, threshold_db=-35.0, min_len=0.6) -> list[tuple[float, float]]:
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                f"silencedetect=noise={threshold_db}dB:d={min_len}", "-f", "null", "-"])
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", out.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", out.stderr)]
    if len(ends) < len(starts):          # silence runs to the end of the file
        ends.append(float("inf"))
    return [(max(0.0, s), e) for s, e in zip(starts, ends)]


def detect_scenes(path: Path, threshold=0.3) -> list[float]:
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vf",
                f"select='gt(scene,{threshold})',showinfo", "-an", "-f", "null", "-"])
    return [round(float(t), 2) for t in re.findall(r"pts_time:([\d.]+)", out.stderr)]


def color_stats(path: Path, samples=12) -> dict:
    """Average RGB and luma over sampled frames (downscaled for speed)."""
    info = probe(path)
    fps = max(samples / max(info["duration"], 0.1), 0.05)
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                          f"fps={fps:.4f},scale=64:36", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True)
    px = np.frombuffer(out.stdout, dtype=np.uint8).reshape(-1, 3) / 255.0
    if px.size == 0:
        return {}
    r, g, b = px.mean(axis=0)
    luma = float((px @ np.array([0.2126, 0.7152, 0.0722])).mean())
    sat = float((px.max(axis=1) - px.min(axis=1)).mean())
    return {"r": round(float(r), 4), "g": round(float(g), 4), "b": round(float(b), 4),
            "luma": round(luma, 4), "saturation": round(sat, 4)}


def loudness(path: Path) -> float | None:
    out = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"])
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", out.stderr)
    return float(m[-1]) if m else None


def analyze(path: Path) -> dict:
    info = probe(path)
    report = {"file": path.name, **info, "scenes": detect_scenes(path), "color": color_stats(path)}
    if info["has_audio"]:
        sil = detect_silences(path)
        report["silences"] = [(round(s, 2), round(min(e, info["duration"]), 2)) for s, e in sil]
        report["silence_total_sec"] = round(sum(min(e, info["duration"]) - s for s, e in sil), 2)
        report["loudness_lufs"] = loudness(path)
    return report
