"""The Edit Plan: the single contract between the AI planner and the renderer.

The planner (Claude or the offline rules) only ever produces an EditPlan.
The renderer turns an EditPlan into an ffmpeg job deterministically, so the
same plan always gives the same video. That makes edits reproducible,
diffable, undoable and cheap to re-render at different resolutions.
"""
from __future__ import annotations

from typing import List, Literal, Optional

import re

from pydantic import BaseModel, Field, field_validator

LookName = Literal[
    "none", "natural", "teal_orange", "warm_film", "cool_cinematic", "bleach_bypass",
    "noir", "moody_green", "pastel_dream", "vibrant_pop", "vintage_fade", "golden_hour",
]
Aspect = Literal["original", "16:9", "9:16", "1:1", "4:5"]
Position = Literal["top", "center", "bottom", "lower_third"]
Font = Literal["sans", "serif", "mono"]
TextAnimation = Literal["none", "fade", "pop", "slide_up"]
Corner = Literal["top_left", "top_right", "bottom_left", "bottom_right", "center"]
Transition = Literal["cut", "crossfade", "fade_black", "fade_white", "dissolve", "wipe_left", "wipe_right",
                     "slide_left", "slide_right", "slide_up", "zoom_in", "circle", "blur", "pixelize"]
Ramp = Literal["none", "in", "out", "both"]

COLOR_NAMES = {
    "white": "#ffffff", "black": "#000000", "red": "#ef4444", "yellow": "#facc15", "orange": "#f97316",
    "green": "#22c55e", "blue": "#3b82f6", "purple": "#a855f7", "violet": "#8b5cf6", "pink": "#ec4899",
    "cyan": "#22d3ee", "teal": "#14b8a6", "gold": "#eab308", "grey": "#9ca3af", "gray": "#9ca3af",
    "brown": "#92400e", "lime": "#84cc16", "magenta": "#d946ef", "navy": "#1e3a8a", "silver": "#d1d5db",
}


def to_hex(value, default="#ffffff") -> str:
    """'red', '#f00', '#FF0000' or 'ff0000' -> '#ff0000'. Anything else -> default."""
    v = str(value or "").strip().lower()
    if v in COLOR_NAMES:
        return COLOR_NAMES[v]
    v = v.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{3}", v):
        v = "".join(c * 2 for c in v)
    return f"#{v}" if re.fullmatch(r"[0-9a-f]{6}", v) else default


class Segment(BaseModel):
    start: float = Field(description="Start time in seconds in the SOURCE video")
    end: float = Field(description="End time in seconds in the SOURCE video")
    speed: float = Field(1.0, description="Speed of this clip, multiplied with the plan speed: 0.5 = slow motion, "
                                          "2 = fast. 0.2-5")
    ramp: Ramp = Field("none", description="Speed ramp: ease from normal speed into this clip's speed at its start "
                                           "('in'), back to normal at its end ('out'), or both")
    transition: Transition = Field("cut", description="Transition INTO this clip from the previous one")
    transition_sec: float = Field(0.5, description="Transition length in seconds, 0.1-2")


class SilenceRemoval(BaseModel):
    enabled: bool = False
    min_silence_sec: float = Field(0.6, description="Pauses longer than this are cut")
    padding_sec: float = Field(0.12, description="Breathing room kept around speech")
    threshold_db: float = Field(-35.0, description="Audio below this level counts as silence")


class Reframe(BaseModel):
    aspect: Aspect = "original"
    mode: Literal["crop", "blur", "black"] = Field(
        "crop", description="How to fit a new aspect: crop the frame, or show it whole on a blurred or black background")
    focus_x: float = Field(0.5, description="Horizontal crop center 0=left 1=right")
    focus_y: float = Field(0.5, description="Vertical crop center 0=top 1=bottom")


class SplitTone(BaseModel):
    hue: float = Field(0.0, description="Hue in degrees 0-360 (0 red, 30 orange, 180 teal, 220 blue)")
    amount: float = Field(0.0, description="Strength 0-1")


class Look(BaseModel):
    """A parametric color grade. base_look is a starting recipe; every
    numeric field is applied on top, so the planner can invent new looks."""
    base_look: LookName = "none"
    intensity: float = Field(1.0, description="Blend of the whole grade with the original, 0-1")
    auto_balance: bool = Field(True, description="Neutralize color cast and exposure first")
    exposure: float = Field(0.0, description="Stops, -2 to 2")
    contrast: float = Field(1.0, description="0.5 flat to 1.6 punchy")
    saturation: float = Field(1.0, description="0 = black and white, 1.5 = very saturated")
    temperature: float = Field(0.0, description="-1 cool/blue to 1 warm/orange")
    tint: float = Field(0.0, description="-1 magenta to 1 green")
    lift: float = Field(0.0, description="Shadow level -0.2 to 0.2")
    gamma: float = Field(1.0, description="Midtones 0.7 darker to 1.4 brighter")
    gain: float = Field(1.0, description="Highlights 0.8 to 1.2")
    shadows: SplitTone = Field(default_factory=SplitTone)
    highlights: SplitTone = Field(default_factory=SplitTone)
    fade: float = Field(0.0, description="Milky lifted blacks 0-0.3 (film look)")
    vignette: float = Field(0.0, description="Edge darkening 0-1")
    grain: float = Field(0.0, description="Film grain 0-1")


class ColorBeat(BaseModel):
    """One chapter of a color script: from `start` on, the grade moves to `look`."""
    start: float = Field(description="When this mood begins, in SOURCE seconds (first beat at 0)")
    mood: str = Field(description="Story moment, e.g. 'tension', 'turning point', 'resolution'")
    look: Look = Field(description="Grade for this beat. Vignette and grain come from the main look")
    transition_sec: float = Field(1.5, description="Seconds to blend from the previous grade")


class TextOverlay(BaseModel):
    text: str
    start: float = Field(description="Seconds in the OUTPUT timeline")
    end: float = Field(description="Seconds in the OUTPUT timeline")
    position: Position = "bottom"
    size: float = Field(0.06, description="Font size as fraction of frame height")
    box: bool = Field(True, description="Draw a translucent box behind text")
    color: str = Field("#ffffff", description="Text color as hex, e.g. '#ffffff' white, '#ef4444' red")
    font: Font = "sans"
    outline: bool = Field(False, description="Dark outline around the letters (readable without a box)")
    animation: TextAnimation = Field("none", description="How the text appears: fade, pop (scale in), slide_up")

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, v):
        return to_hex(v)


class Captions(BaseModel):
    """Subtitles from the speech (the transcript is made once per video and follows every cut)."""
    enabled: bool = False
    position: Position = "bottom"
    size: float = Field(0.055, description="Font size as fraction of frame height")
    color: str = "#ffffff"
    outline: bool = True
    box: bool = False
    max_words: int = Field(5, description="Words per caption line, 2-10")
    uppercase: bool = False

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, v):
        return to_hex(v)


class Music(BaseModel):
    """Background music from a file the user uploaded to the project."""
    file: Optional[str] = Field(None, description="Uploaded file name, or null for no music")
    volume: float = Field(0.25, description="0-1, relative to the voice")
    duck: bool = Field(True, description="Lower the music automatically while someone speaks")
    fade_out: float = Field(2.0, description="Seconds of music fade at the end")


class ImageOverlay(BaseModel):
    """A logo, watermark or sticker from an uploaded image."""
    file: str
    position: Corner = "top_right"
    size: float = Field(0.18, description="Width as a fraction of the frame width")
    opacity: float = Field(1.0, description="0-1")
    start: float = Field(0.0, description="Seconds in the OUTPUT timeline")
    end: Optional[float] = Field(None, description="Seconds in the OUTPUT timeline, or null for the whole video")


class Keyframe(BaseModel):
    """A camera-move keyframe on the finished frame; the move eases smoothly between keyframes."""
    time: float = Field(description="Seconds in the OUTPUT timeline")
    zoom: float = Field(1.0, description="1 = whole frame, 2 = 2x punch-in. 1-4")
    x: float = Field(0.5, description="Zoom center, 0 = left edge, 1 = right edge")
    y: float = Field(0.5, description="Zoom center, 0 = top, 1 = bottom")


class Effects(BaseModel):
    zoom: float = Field(1.0, description="Punch-in zoom 1.0-2.0 (crops in on the focus point)")
    flip: bool = Field(False, description="Mirror horizontally")
    sharpen: float = Field(0.0, description="0-1")
    stabilize: bool = Field(False, description="Reduce camera shake (slower render)")
    keyframes: List[Keyframe] = Field(default_factory=list,
                                      description="Animated zoom/pan (Ken Burns, punch-ins). Empty = no motion")


class Transitions(BaseModel):
    fade_in: float = Field(0.0, description="Seconds of fade from black at the start")
    fade_out: float = Field(0.0, description="Seconds of fade to black at the end")


class Audio(BaseModel):
    normalize: bool = Field(False, description="Loudness-normalize speech")
    target_lufs: float = Field(-14.0, description="-14 for social, -16 for podcasts, -23 broadcast")
    mute: bool = False
    volume: float = Field(1.0, description="Voice/original audio volume 0-2")
    denoise: bool = Field(False, description="Reduce background noise and hiss")
    enhance_voice: bool = Field(False, description="Clearer, more present voice (EQ + compression)")


class EditPlan(BaseModel):
    title: str = Field(description="Short name for this version, e.g. 'Moody vertical cut'")
    rationale: str = Field(description="One or two sentences on the creative choices")
    keep_segments: List[Segment] = Field(
        default_factory=list,
        description="Source ranges to keep, in order. Empty list keeps the whole video.")
    silence_removal: SilenceRemoval = Field(default_factory=SilenceRemoval)
    speed: float = Field(1.0, description="Playback speed 0.5-2.0")
    reframe: Reframe = Field(default_factory=Reframe)
    look: Look = Field(default_factory=Look)
    color_script: List[ColorBeat] = Field(
        default_factory=list,
        description="Optional story-driven grade changes over time. Empty = one look throughout.")
    text_overlays: List[TextOverlay] = Field(default_factory=list)
    captions: Captions = Field(default_factory=Captions)
    images: List[ImageOverlay] = Field(default_factory=list, description="Logos/stickers from uploaded images")
    effects: Effects = Field(default_factory=Effects)
    music: Music = Field(default_factory=Music)
    transitions: Transitions = Field(default_factory=Transitions)
    audio: Audio = Field(default_factory=Audio)
    max_duration: Optional[float] = Field(
        None, description="Hard cap on the output length in seconds, or null")


class PlanSet(BaseModel):
    """One or more alternative edits for the same request."""
    plans: List[EditPlan]
