"""Parametric color engine.

A Look is turned into a real 3D LUT (.cube). The same LUT drives the render
(ffmpeg lut3d) and can be exported for Premiere, Resolve, Final Cut or OBS.
That makes every AI-made grade and every user preset portable.
"""
from __future__ import annotations

import colorsys
from pathlib import Path

import numpy as np

from .plan import Look, SplitTone

# Starting recipes. Each is a partial Look; plan values are layered on top.
BASE_LOOKS: dict[str, dict] = {
    "none": {},
    "natural": {"contrast": 1.05, "saturation": 1.05},
    "teal_orange": {"contrast": 1.15, "saturation": 1.1,
                    "shadows": {"hue": 190, "amount": 0.35}, "highlights": {"hue": 30, "amount": 0.3}},
    "warm_film": {"temperature": 0.3, "contrast": 1.08, "fade": 0.06, "saturation": 0.95,
                  "highlights": {"hue": 40, "amount": 0.15}, "grain": 0.25},
    "cool_cinematic": {"temperature": -0.3, "contrast": 1.2, "saturation": 0.85, "gamma": 0.95,
                       "shadows": {"hue": 215, "amount": 0.3}},
    "bleach_bypass": {"saturation": 0.45, "contrast": 1.35, "gamma": 0.95},
    "noir": {"saturation": 0.0, "contrast": 1.4, "gamma": 0.9, "vignette": 0.5, "grain": 0.35},
    "moody_green": {"tint": 0.25, "saturation": 0.75, "contrast": 1.15, "gamma": 0.9,
                    "shadows": {"hue": 160, "amount": 0.3}, "vignette": 0.3},
    "pastel_dream": {"contrast": 0.82, "saturation": 0.8, "fade": 0.12, "gamma": 1.12,
                     "highlights": {"hue": 330, "amount": 0.12}},
    "vibrant_pop": {"saturation": 1.4, "contrast": 1.18},
    "vintage_fade": {"fade": 0.15, "saturation": 0.7, "temperature": 0.2, "contrast": 0.9,
                     "shadows": {"hue": 200, "amount": 0.15}, "highlights": {"hue": 45, "amount": 0.2},
                     "grain": 0.4, "vignette": 0.25},
    "golden_hour": {"temperature": 0.45, "saturation": 1.1, "gamma": 1.05,
                    "highlights": {"hue": 35, "amount": 0.3}, "vignette": 0.2},
}

NEUTRAL = Look().model_dump()


def resolve_look(look: Look) -> Look:
    """Merge base recipe and explicit plan values. A plan field that differs
    from the neutral default wins; otherwise the base recipe value is used."""
    base = BASE_LOOKS.get(look.base_look, {})
    explicit = look.model_dump()
    merged = dict(NEUTRAL)
    merged.update(base)
    for key, val in explicit.items():
        if key in ("shadows", "highlights"):
            if val["amount"] > 0:
                merged[key] = val
        elif key in ("exposure", "temperature", "tint", "lift", "fade", "vignette", "grain"):
            # additive parameters stack with the base recipe
            merged[key] = base.get(key, 0.0) + val
        elif key in ("contrast", "saturation", "gamma", "gain"):
            merged[key] = base.get(key, 1.0) * val
        else:
            merged[key] = val
    return Look.model_validate(merged)


def _tone_rgb(t: SplitTone) -> np.ndarray:
    r, g, b = colorsys.hsv_to_rgb((t.hue % 360) / 360.0, 1.0, 1.0)
    return (np.array([r, g, b]) - 0.5) * t.amount * 0.25


def _luma(c: np.ndarray) -> np.ndarray:
    return (c @ np.array([0.2126, 0.7152, 0.0722]))[..., None]


def apply_look(rgb: np.ndarray, look: Look, balance=(1.0, 1.0, 1.0)) -> np.ndarray:
    """Apply a resolved look to an (..., 3) array of linear-ish RGB in [0,1]."""
    src = rgb.copy()
    c = rgb * np.asarray(balance)                      # auto white balance gains
    c = c * (2.0 ** look.exposure)
    c = c * np.array([1 + 0.12 * look.temperature, 1 - 0.06 * look.tint, 1 - 0.12 * look.temperature])
    c = look.gain * (c + look.lift * (1 - c))          # lift / gain
    c = np.clip(c, 0, None) ** (1.0 / max(look.gamma, 0.05))
    # contrast as a smooth S-curve around mid grey
    pivot = 0.45
    c = pivot + (c - pivot) * look.contrast
    # split toning, weighted by luminance
    L = np.clip(_luma(c), 0, 1)
    c = c + (1 - L) ** 2 * _tone_rgb(look.shadows) + L ** 2 * _tone_rgb(look.highlights)
    # saturation around luma
    L = _luma(c)
    c = L + (c - L) * look.saturation
    # filmic fade (lifted blacks) and soft highlight roll-off
    c = look.fade * 0.6 + c * (1 - look.fade * 0.6)
    if look.exposure > 0 or look.gain > 1 or look.contrast > 1 or abs(look.temperature) > 0:
        # grade can push highlights past 1.0: soft-clip instead of hard-clipping
        knee = 0.85
        c = np.where(c > knee, knee + (1 - knee) * np.tanh((c - knee) / (1 - knee)), c)
    c = np.clip(c, 0, 1)
    return src + (c - src) * np.clip(look.intensity, 0, 1)


def write_cube(path: Path, look: Look, balance=(1.0, 1.0, 1.0), size: int = 33, title="Cutsmith") -> Path:
    grid = np.linspace(0, 1, size)
    # .cube order: red changes fastest, then green, then blue
    b, g, r = np.meshgrid(grid, grid, grid, indexing="ij")
    rgb = np.stack([r, g, b], axis=-1).reshape(-1, 3)
    out = apply_look(rgb, look, balance)
    lines = [f'TITLE "{title}"', f"LUT_3D_SIZE {size}", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    lines += [f"{x:.6f} {y:.6f} {z:.6f}" for x, y, z in out]
    path.write_text("\n".join(lines) + "\n")
    return path


def balance_gains(stats: dict) -> tuple[float, float, float]:
    """Gray-world white balance from measured average RGB (gentle, capped)."""
    avg = np.array([stats.get("r", 0.5), stats.get("g", 0.5), stats.get("b", 0.5)])
    if avg.min() <= 0.01:
        return (1.0, 1.0, 1.0)
    gains = avg.mean() / avg
    gains = 1 + (gains - 1) * 0.7          # don't fully neutralize: keep some mood
    return tuple(np.clip(gains, 0.8, 1.25).round(4))


def auto_exposure(stats: dict) -> float:
    """Stops needed to bring average luma toward ~0.42, capped to ±1."""
    y = stats.get("luma", 0.42)
    if y <= 0.01:
        return 0.0
    return float(np.clip(np.log2(0.42 / y) * 0.6, -1, 1))
