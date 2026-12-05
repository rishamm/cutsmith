"""The Edit Plan: the single contract between the AI planner and the renderer.

The planner (Claude or the offline rules) only ever produces an EditPlan.
The renderer turns an EditPlan into an ffmpeg job deterministically, so the
same plan always gives the same video. That makes edits reproducible,
diffable, undoable and cheap to re-render at different resolutions.
"""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

LookName = Literal[
    "none", "natural", "teal_orange", "warm_film", "cool_cinematic", "bleach_bypass",
    "noir", "moody_green", "pastel_dream", "vibrant_pop", "vintage_fade", "golden_hour",
]
Aspect = Literal["original", "16:9", "9:16", "1:1", "4:5"]
Position = Literal["top", "center", "bottom", "lower_third"]


class Segment(BaseModel):
    start: float = Field(description="Start time in seconds in the SOURCE video")
    end: float = Field(description="End time in seconds in the SOURCE video")


class SilenceRemoval(BaseModel):
    enabled: bool = False
    min_silence_sec: float = Field(0.6, description="Pauses longer than this are cut")
    padding_sec: float = Field(0.12, description="Breathing room kept around speech")
    threshold_db: float = Field(-35.0, description="Audio below this level counts as silence")


class Reframe(BaseModel):
    aspect: Aspect = "original"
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


class Transitions(BaseModel):
    fade_in: float = Field(0.0, description="Seconds of fade from black at the start")
    fade_out: float = Field(0.0, description="Seconds of fade to black at the end")


class Audio(BaseModel):
    normalize: bool = Field(False, description="Loudness-normalize speech")
    target_lufs: float = Field(-14.0, description="-14 for social, -16 for podcasts, -23 broadcast")
    mute: bool = False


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
    transitions: Transitions = Field(default_factory=Transitions)
    audio: Audio = Field(default_factory=Audio)
    max_duration: Optional[float] = Field(
        None, description="Hard cap on the output length in seconds, or null")


class PlanSet(BaseModel):
    """One or more alternative edits for the same request."""
    plans: List[EditPlan]
