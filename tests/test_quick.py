"""Instant edits (no AI) and text color."""
import subprocess

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cutsmith.plan import EditPlan, TextOverlay
from cutsmith.quick import quick_edit


def base():
    return EditPlan(title="t", rationale="", text_overlays=[TextOverlay(text="WINTER", start=0.3, end=3)])


@pytest.mark.parametrize("prompt,check", [
    ("make the text red", lambda p: p.text_overlays[0].color == "#ef4444"),
    ("MAKE THE TEXT RED", lambda p: p.text_overlays[0].color == "#ef4444"),
    ("yellow title", lambda p: p.text_overlays[0].color == "#facc15"),
    ("text color #00ff00", lambda p: p.text_overlays[0].color == "#00ff00"),
    ("make the title white and bigger", lambda p: p.text_overlays[0].size > 0.06),
    ("move the text to the top", lambda p: p.text_overlays[0].position == "top"),
    ("remove the text box", lambda p: p.text_overlays[0].box is False),
    ('change the text to "SUMMER"', lambda p: p.text_overlays[0].text == "SUMMER"),
    ('ADD TITLE AT THE END "THE END"', lambda p: p.text_overlays[-1].text == "THE END" and p.text_overlays[-1].start > 50),
    ("vertical and black and white", lambda p: p.reframe.aspect == "9:16" and p.look.saturation == 0),
    ("teal and orange", lambda p: p.look.base_look == "teal_orange"),
    ("2x speed", lambda p: p.speed == 2 and p.text_overlays[0].end == 1.5),
    ("mute", lambda p: p.audio.mute),
    ("cut the pauses", lambda p: p.silence_removal.enabled),
    ("warmer and brighter", lambda p: p.look.temperature > 0 and p.look.exposure > 0),
    ("fade in and out", lambda p: p.transitions.fade_in > 0 and p.transitions.fade_out > 0),
    ("make it 30 seconds", lambda p: p.max_duration == 30),
    ("add grain and vignette", lambda p: p.look.grain > 0 and p.look.vignette > 0),
])
def test_quick_understands(prompt, check):
    res = quick_edit(prompt, base(), 60)
    assert res, prompt
    assert check(res[0]) and res[1]


@pytest.mark.parametrize("prompt", ["make it feel like a dream", "cinematic", "make it pop", "cut the boring parts",
                                    "make the text red and make it more emotional", "red", "make the sky blue"])
def test_quick_leaves_creative_requests_to_the_ai(prompt):
    assert quick_edit(prompt, base(), 60) is None


def test_quick_needs_text_for_text_changes():
    assert quick_edit("make the text red", EditPlan(title="t", rationale=""), 60) is None


def test_quick_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    from cutsmith.web.app import app
    c = TestClient(app)
    r = c.post("/api/quick", json={"prompt": "make the text red", "plan": base().model_dump(), "duration": 10}).json()
    assert r["ok"] and r["plan"]["text_overlays"][0]["color"] == "#ef4444" and r["changes"] == ["Text color: red"]
    assert c.post("/api/quick", json={"prompt": "make it cinematic", "plan": base().model_dump()}).json() == {"ok": False}


def test_red_text_renders_red(tmp_path):
    from cutsmith.render import render
    src = tmp_path / "black.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=black:size=320x180:rate=10:duration=2",
                    "-pix_fmt", "yuv420p", str(src)], check=True)
    plan = EditPlan(title="t", rationale="", look={"auto_balance": False},
                    text_overlays=[TextOverlay(text="██████", start=0, end=2, position="center", size=0.3, box=False,
                                               color="red")])
    render(plan, src, tmp_path / "out.mp4", preview=True)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(tmp_path / "out.mp4"), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    px = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(int)
    lit = px[px.max(axis=1) > 80]
    assert len(lit) > 100 and (lit[:, 0] > lit[:, 1] + 60).mean() > 0.8     # bright pixels are red
