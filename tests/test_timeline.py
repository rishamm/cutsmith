"""Timeline tools: multiple clips, transitions, speed ramps, per-clip speed, camera keyframes."""
import json
import subprocess

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cutsmith.plan import Captions, EditPlan, Effects, Keyframe, Segment
from cutsmith.render import Timeline, captions_out, compute_clips, render


def _dur(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    return float(json.loads(out.stdout)["format"]["duration"])


def _frame(path, t, w, h):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(int)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("tl")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=6",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=6", "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "a.mp4")], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "smptebars=size=240x240:rate=30:duration=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "b.mov")], check=True)
    return d


def test_timeline_math():
    tl = Timeline([{"s": 0, "e": 4}, {"s": 10, "e": 12, "speed": 2, "transition": "crossfade", "transition_sec": 0.4}])
    assert tl.durs == [4, 1] and tl.ov == [0, 0.4] and tl.starts == [0, 3.6] and tl.total == pytest.approx(4.6)
    assert tl.out(11) == pytest.approx(3.6 + 0.5)            # 1 source second at 2x
    assert tl.out(6) == pytest.approx(3.6)                    # cut material snaps to the next clip
    # a transition never takes more than 45% of either clip
    assert Timeline([{"s": 0, "e": 1}, {"s": 2, "e": 3, "transition": "fade_black", "transition_sec": 2}]).ov[1] == 0.45


def test_ramp_eases_into_the_clip_speed():
    tl = Timeline([{"s": 0, "e": 10, "speed": 0.5, "ramp": "both"}])
    speeds = [sp for _, _, sp in tl.pieces[0]]
    assert speeds == pytest.approx([0.9, 0.8, 0.7, 0.6, 0.5, 0.6, 0.7, 0.8, 0.9])
    assert tl.pieces[0][0][0] == 0 and tl.pieces[0][-1][1] == 10
    assert all(a[1] == pytest.approx(b[0]) for a, b in zip(tl.pieces[0], tl.pieces[0][1:]))   # gapless
    assert 10 < tl.total < 20
    assert tl.src_len(0, tl.total / 2) == pytest.approx(5, abs=0.01)                          # symmetric


def test_reordered_clips_map_correctly():
    tl = Timeline([{"s": 5, "e": 6}, {"s": 0, "e": 2}])
    assert tl.out(5.5) == pytest.approx(0.5) and tl.out(1) == pytest.approx(2)


def test_pause_removal_keeps_transitions_at_clip_starts(monkeypatch, media):
    import cutsmith.render as R
    monkeypatch.setattr(R, "detect_silences", lambda *a, **k: [(1.0, 2.0), (4.0, 4.6)])
    plan = EditPlan(title="t", rationale="", silence_removal={"enabled": True},
                    keep_segments=[Segment(start=0, end=3, ramp="both", speed=0.5),
                                   Segment(start=3, end=6, transition="slide_left")])
    clips = compute_clips(plan, media / "a.mp4", {"duration": 6, "has_audio": True})
    assert [c["transition"] for c in clips] == ["cut", "cut", "slide_left", "cut"]
    assert [c["ramp"] for c in clips] == ["in", "out", "none", "none"]


def test_transitions_ramps_and_reorder_render(media):
    plan = EditPlan(title="t", rationale="", look={"auto_balance": False}, keep_segments=[
        Segment(start=4, end=6),
        Segment(start=0, end=2, speed=0.5, ramp="in", transition="crossfade", transition_sec=0.5),
        Segment(start=2, end=3, speed=2, transition="zoom_in")])
    s = render(plan, media / "a.mp4", media / "t.mp4", preview=True)
    tl = Timeline(compute_clips(plan, media / "a.mp4", {"duration": 6, "has_audio": True}))
    assert s["output_sec"] == pytest.approx(tl.total, abs=0.01)
    assert _dur(media / "t.mp4") == pytest.approx(tl.total, abs=0.1)
    assert [c["transition"] for c in s["timeline"]["clips"]] == ["cut", "crossfade", "zoom_in"]


def test_transitions_without_sound(media):
    plan = EditPlan(title="t", rationale="", keep_segments=[Segment(start=0, end=1.5),
                                                              Segment(start=1.5, end=3, transition="wipe_left")])
    render(plan, media / "b.mov", media / "ns.mp4", preview=True)
    assert _dur(media / "ns.mp4") == pytest.approx(3 - 0.5, abs=0.1)


def test_camera_keyframes_zoom_in(media):
    flat = EditPlan(title="t", rationale="", look={"auto_balance": False})
    moving = flat.model_copy(update={"effects": Effects(keyframes=[Keyframe(time=0, zoom=1), Keyframe(time=1, zoom=2, x=0, y=0)])})
    render(flat, media / "a.mp4", media / "k0.mp4", preview=True)
    render(moving, media / "a.mp4", media / "k1.mp4", preview=True)
    a0, b0 = _frame(media / "k0.mp4", 0.0, 320, 180), _frame(media / "k1.mp4", 0.0, 320, 180)
    a, b = _frame(media / "k0.mp4", 3, 320, 180), _frame(media / "k1.mp4", 3, 320, 180)
    assert np.abs(a0 - b0).mean() < 6                       # starts unzoomed
    # 2x zoom anchored top-left: the top-left quarter of the frame fills the screen
    quarter = a[:90, :160].repeat(2, 0).repeat(2, 1)
    assert np.abs(b - quarter).mean() < np.abs(b - a).mean() * 0.6


def test_captions_switch_at_transition_middle():
    words = [{"start": i * 0.5, "end": i * 0.5 + 0.4, "text": f"w{i}"} for i in range(20)]
    tl = Timeline([{"s": 0, "e": 4}, {"s": 6, "e": 10, "transition": "crossfade", "transition_sec": 1}])
    lines = captions_out(words, tl, max_words=3)
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(lines, lines[1:]))     # never two at once
    assert not any(l["start"] < 3.5 < l["end"] and "w12" in l["text"] for l in lines)


def test_validator_clamps_timeline_values():
    from cutsmith.validate import validate_plan
    plan = EditPlan(title="t", rationale="", keep_segments=[Segment(start=0, end=5, speed=50, transition_sec=9)],
                    effects=Effects(keyframes=[Keyframe(time=3, zoom=9, x=2), Keyframe(time=-1, zoom=0.5)]))
    fixed, warns = validate_plan(plan, {"duration": 10})
    seg, kf = fixed.keep_segments[0], fixed.effects.keyframes
    assert seg.speed == 5 and seg.transition_sec == 2 and warns
    assert [k.time for k in kf] == [0, 3] and kf[0].zoom == 1 and kf[1].zoom == 4 and kf[1].x == 1


@pytest.mark.parametrize("prompt,kind", [("crossfade between clips", "crossfade"), ("add transitions", "crossfade"),
                                         ("slide transitions", "slide_left"), ("fade to black between scenes", "fade_black"),
                                         ("no transitions", "cut")])
def test_quick_transitions(prompt, kind):
    from cutsmith.quick import quick_edit
    plan = EditPlan(title="t", rationale="", keep_segments=[Segment(start=0, end=2), Segment(start=3, end=5),
                                                              Segment(start=6, end=8, transition="dissolve")])
    new, _ = quick_edit(prompt, plan, 10)
    assert [s.transition for s in new.keep_segments] == ["cut", kind, kind]


def test_quick_transitions_need_two_clips_and_use_project_clips():
    from cutsmith.quick import NeedsFile, quick_edit
    with pytest.raises(NeedsFile) as e:
        quick_edit("add crossfade transitions", EditPlan(title="t", rationale=""), 10)
    assert e.value.kind == "clips"
    new, _ = quick_edit("crossfade between clips", EditPlan(title="t", rationale=""), 10, clips=[(0, 4), (4, 10)])
    assert [(s.start, s.transition) for s in new.keep_segments] == [(0, "cut"), (4, "crossfade")]


def test_quick_camera_moves():
    from cutsmith.quick import quick_edit
    p = EditPlan(title="t", rationale="")
    zin, _ = quick_edit("slow zoom in", p, 12)
    assert [(k.time, k.zoom) for k in zin.effects.keyframes] == [(0, 1.0), (12, 1.25)]
    zout = quick_edit("slowly zoom out", p, 12)[0]
    assert zout.effects.keyframes[0].zoom == 1.25
    assert quick_edit("remove camera motion", zin, 12)[0].effects.keyframes == []
    assert quick_edit("zoom in", p, 12)[0].effects.zoom > 1                    # plain zoom is still a punch-in


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    from cutsmith.web.app import app
    return TestClient(app)


def test_add_clip_api(client, media, monkeypatch, tmp_path):
    from tests.test_web import wait
    with open(media / "a.mp4", "rb") as f:
        r = client.post("/api/projects", files={"file": ("first.mp4", f, "video/mp4")}).json()
    pid = r["id"]
    wait(client, r["job"])
    plan = EditPlan(title="t", rationale="").model_dump()
    wait(client, client.post(f"/api/projects/{pid}/versions", json={"plan": plan}).json()["job"])
    apath = tmp_path / "projects" / pid / "analysis.json"
    an = json.loads(apath.read_text())
    an["transcript"] = {"engine": "fake", "words": [{"start": 1.0, "end": 1.5, "text": "first"}]}
    apath.write_text(json.dumps(an))
    from cutsmith import transcribe as T
    monkeypatch.setattr(T, "transcribe", lambda src, dur: {"engine": "fake", "words": [{"start": 0.5, "end": 1, "text": "second"}]})

    assert client.post(f"/api/projects/{pid}/clips", files={"file": ("x.txt", b"hi")}).status_code == 400
    with open(media / "b.mov", "rb") as f:          # different shape, frame rate and no sound
        res = wait(client, client.post(f"/api/projects/{pid}/clips", files={"file": ("second.mov", f)}).json()["job"])
    assert res["clip"]["name"] == "second" and res["clip"]["start"] == pytest.approx(6, abs=0.05)
    p = client.get(f"/api/projects/{pid}").json()
    assert [c["name"] for c in p["clips"]] == ["first", "second"]
    a = p["analysis"]
    assert a["duration"] == pytest.approx(9, abs=0.15) and (a["width"], a["height"]) == (320, 180) and a["has_audio"]
    assert [w["text"] for w in a["transcript"]["words"]] == ["first", "second"]
    assert a["transcript"]["words"][1]["start"] == pytest.approx(6.5, abs=0.05)
    # the earlier version still shows only the first clip
    old = client.get(f"/api/projects/{pid}/versions/1/plan.json").json()
    assert old["keep_segments"] == [{**old["keep_segments"][0], "start": 0.0, "end": pytest.approx(6, abs=0.05)}]
    assert client.get(f"/api/projects/{pid}/source").status_code == 200

    # chunked upload path (what the web page uses)
    data = (media / "b.mov").read_bytes()
    up = client.post("/api/uploads", json={"filename": "third.mov", "size": len(data)}).json()
    client.put(f"/api/uploads/{up['upload_id']}/0", content=data)
    done = client.post(f"/api/uploads/{up['upload_id']}/complete?project={pid}").json()
    assert done["id"] == pid
    res = wait(client, done["job"])
    assert [c["name"] for c in client.get(f"/api/projects/{pid}").json()["clips"]] == ["first", "second", "third"]
