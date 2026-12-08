"""Multi-clip projects: more videos added to a project are joined, in order, into one footage file.

Every clip is converted once to the project's format (frame size, frame rate, H.264 + 48 kHz stereo AAC),
letterboxed if its shape differs, so the parts can be joined without re-encoding. Clips are appended, so
times in existing plans, transcripts and versions stay valid.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from .analyze import probe


def target_format(info: dict) -> dict:
    """The project format: the first clip's size (max 1920 on the long side) and frame rate."""
    w, h = info["width"], info["height"]
    scale = min(1.0, 1920 / max(w, h))
    w, h = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    fps = info.get("fps") or 30
    fps = 30 if not 1 <= fps <= 120 else min(fps, 60)
    return {"width": w, "height": h, "fps": round(fps, 3)}


def normalize(src: Path, out: Path, fmt: dict) -> float:
    """Convert one clip to the project format. Clips without sound get silence. Returns its duration."""
    info = probe(src)
    w, h, fps = fmt["width"], fmt["height"], fmt["fps"]
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps},format=yuv420p")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if not info["has_audio"]:
        cmd += ["-f", "lavfi", "-t", f"{info['duration']:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    cmd += ["-map", "0:v:0", "-map", "0:a:0" if info["has_audio"] else "1:a:0", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", str(int(fps * 2)),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-video_track_timescale", "90000", "-t", f"{info['duration']:.3f}", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Couldn't read this video: {res.stderr.strip()[-300:]}")
    return probe(out)["duration"]


def join(parts: list[Path], out: Path):
    """Join converted parts without re-encoding."""
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    res = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                          "-c", "copy", "-movflags", "+faststart", str(out)], capture_output=True, text=True)
    lst.unlink(missing_ok=True)
    if res.returncode != 0:
        raise RuntimeError(f"Couldn't join the clips: {res.stderr.strip()[-300:]}")
