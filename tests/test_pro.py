"""Pro tools: captions, music with ducking, logos, framing, effects, voice cleanup, export formats."""
import json
import subprocess

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cutsmith.plan import Captions, EditPlan, Effects, ImageOverlay, Music, Reframe, Segment, TextOverlay
from cutsmith.render import captions_out, render


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height",
                          "-show_entries", "format=duration", "-of", "json", str(path)], capture_output=True, text=True)
    return json.loads(out.stdout)


def _frame(path, t):
    pr = _probe(path)
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(v["height"], v["width"], 3).astype(int)


@pytest.fixture(scope="module")
def proj(tmp_path_factory):
    d = tmp_path_factory.mktemp("proj")
    (d / "assets").mkdir()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=gray:size=320x180:rate=15:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=4", "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "source.mp4")], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
                    str(d / "assets" / "song.mp3")], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:size=100x50", "-frames:v", "1",
                    str(d / "assets" / "logo.png")], check=True)
    return d


def test_captions_follow_cuts_and_speed():
    words = [{"start": float(i), "end": i + 0.5, "text": f"w{i}"} for i in range(10)]
    lines = captions_out(words, [(0, 3), (6, 10)], 2.0, 1)
    flat = " ".join(l["text"] for l in lines)
    assert "w4" not in flat and "w5" not in flat                      # cut words are not captioned
    w6 = next(l for l in lines if l["text"] == "w6")
    assert w6["start"] == pytest.approx(1.5, abs=0.01)                 # 3s kept, then 2x speed
    assert all(len(l["text"].split()) == 1 for l in lines)
    assert len(captions_out(words, [(0, 10)], 1.0, 3)[0]["text"].split()) == 3


def test_everything_renders(proj):
    words = [{"start": 0.2 + i * 0.3, "end": 0.45 + i * 0.3, "text": w} for i, w in enumerate("hello there from cutsmith".split())]
    plan = EditPlan(title="t", rationale="", keep_segments=[Segment(start=0, end=1.5), Segment(start=2, end=4)],
                    reframe=Reframe(aspect="9:16", mode="blur"), effects=Effects(zoom=1.2, flip=True, sharpen=0.4),
                    look={"auto_balance": False},
                    text_overlays=[TextOverlay(text="Big title here", start=0, end=2, animation="pop", outline=True,
                                               font="serif", box=False)],
                    captions=Captions(enabled=True, uppercase=True, box=True),
                    images=[ImageOverlay(file="logo.png", position="top_left", size=0.3)],
                    music=Music(file="song.mp3", volume=0.5), audio={"denoise": True, "enhance_voice": True})
    s = render(plan, proj / "source.mp4", proj / "out.mp4", {"transcript": {"words": words}}, preview=True)
    pr = _probe(proj / "out.mp4")
    kinds = {x["codec_type"] for x in pr["streams"]}
    assert kinds == {"video", "audio"} and s["size"] == "180x320" and not s.get("notes")
    assert float(pr["format"]["duration"]) == pytest.approx(3.5, abs=0.15)
    px = _frame(proj / "out.mp4", 1.0)
    logo = px[12:22, 12:40]
    assert (logo[..., 0] > 180).mean() > 0.8 and (logo[..., 1] < 90).mean() > 0.8      # red logo, top left


def test_music_only_when_muted_and_missing_files_noted(proj):
    plan = EditPlan(title="t", rationale="", audio={"mute": True}, music=Music(file="song.mp3"),
                    images=[ImageOverlay(file="nope.png")])
    s = render(plan, proj / "source.mp4", proj / "m.mp4", preview=True)
    assert "audio" in {x["codec_type"] for x in _probe(proj / "m.mp4")["streams"]}     # music loops under it
    assert any("nope.png" in n for n in s["notes"])


@pytest.mark.parametrize("fmt,codec", [("webm", "vp9"), ("gif", "gif")])
def test_export_formats(proj, fmt, codec):
    out = proj / f"e.{fmt}"
    render(EditPlan(title="t", rationale=""), proj / "source.mp4", out, export={"format": fmt, "fps": 10})
    v = next(x for x in _probe(out)["streams"] if x["codec_type"] == "video")
    assert v["codec_name"] == codec


def test_export_resolution_cap(proj):
    s = render(EditPlan(title="t", rationale=""), proj / "source.mp4", proj / "r.mp4", export={"height": 144})
    assert s["size"] == "256x144"


def test_black_bars(proj):
    s = render(EditPlan(title="t", rationale="", reframe=Reframe(aspect="1:1", mode="black"), look={"auto_balance": False}),
               proj / "source.mp4", proj / "b.mp4")
    px = _frame(proj / "b.mp4", 1)
    assert s["size"] == "320x320" and px[5, 160].max() < 20 and px[160, 160].min() > 90


def test_validator_drops_unsafe_files():
    from cutsmith.validate import validate_plan
    plan = EditPlan(title="t", rationale="", images=[ImageOverlay(file="../../etc/passwd")],
                    music=Music(file="/etc/passwd"), effects=Effects(zoom=9))
    fixed, warns = validate_plan(plan, {"duration": 10})
    assert fixed.images == [] and fixed.music.file is None and fixed.effects.zoom == 3 and warns


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    from cutsmith.web.app import app
    return TestClient(app)


def test_assets_transcript_and_export_api(client, proj, monkeypatch):
    from tests.test_web import wait
    with open(proj / "source.mp4", "rb") as f:
        r = client.post("/api/projects", files={"file": ("clip.mp4", f, "video/mp4")}).json()
    pid = r["id"]
    wait(client, r["job"])
    up = client.post(f"/api/projects/{pid}/assets", files={"file": ("my song!.mp3", (proj / "assets" / "song.mp3").read_bytes())}).json()
    assert up == {"name": "my_song_.mp3", "kind": "audio"}
    assert client.post(f"/api/projects/{pid}/assets", files={"file": ("x.exe", b"MZ")}).status_code == 400
    assert [a["name"] for a in client.get(f"/api/projects/{pid}/assets").json()] == ["my_song_.mp3"]
    assert client.get(f"/api/projects/{pid}/assets/my_song_.mp3").status_code == 200
    assert client.get(f"/api/projects/{pid}/assets/..%2Fproject.json").status_code == 404

    # captions through a stand-in Gemini
    from cutsmith import transcribe as T
    monkeypatch.setattr(T, "_gemini", lambda src, dur: [{"start": 0.2, "end": 1.4, "text": "hello there world"}])
    res = wait(client, client.post(f"/api/projects/{pid}/transcribe").json()["job"])
    assert res == {"words": 3, "engine": "gemini"}
    words = client.get(f"/api/projects/{pid}").json()["analysis"]["transcript"]["words"]
    assert [w["text"] for w in words] == ["hello", "there", "world"] and words[0]["start"] == 0.2
    words[1]["text"] = "fixed"
    assert client.put(f"/api/projects/{pid}/transcript", json={"words": words}).json() == {"words": 3}

    plan = EditPlan(title="t", rationale="", captions=Captions(enabled=True), music=Music(file="my_song_.mp3")).model_dump()
    n = wait(client, client.post(f"/api/projects/{pid}/versions", json={"plan": plan}).json()["job"])["versions"][0]
    assert client.post(f"/api/projects/{pid}/versions/{n}/export", json={"format": "avi"}).status_code == 400
    e = wait(client, client.post(f"/api/projects/{pid}/versions/{n}/export", json={"format": "webm", "height": 144}).json()["job"])
    assert e["file"] == "export.webm" and e["size"] == "256x144"
    assert client.get(f"/api/projects/{pid}/versions/{n}/export.webm").status_code == 200


def test_gemini_transcription_request(monkeypatch, tmp_path, proj):
    """The audio goes inline as MP3 and phrase segments are split into timed words."""
    from tests.test_plugins import _fake_gemini
    srv, seen = _fake_gemini("ok")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("CUTSMITH_GEMINI_URL", f"http://127.0.0.1:{srv.server_port}/v1beta")
    import cutsmith.plugins as P
    orig = P.GeminiPlanner._call

    def fake_call(self, method, path, body=None):
        if body and any("inlineData" in p for p in body["contents"][0]["parts"]):
            seen.append(("audio", body))
            seg = {"segments": [{"start": 0.5, "end": 1.5, "text": "two words"}]}
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(seg)}]}}]}
        return orig(self, method, path, body)
    monkeypatch.setattr(P.GeminiPlanner, "_call", fake_call)
    from cutsmith.transcribe import transcribe
    out = transcribe(proj / "source.mp4", 4.0)
    assert out["engine"] == "gemini" and [w["text"] for w in out["words"]] == ["two", "words"]
    part = seen[-1][1]["contents"][0]["parts"][0]["inlineData"]
    assert part["mimeType"] == "audio/mpeg" and len(part["data"]) > 1000
    srv.shutdown()


@pytest.mark.parametrize("prompt,check", [
    ("add captions", lambda p: p.captions.enabled),
    ("captions uppercase", lambda p: p.captions.uppercase and p.captions.enabled),
    ("blur the background", lambda p: p.reframe.mode == "blur" and p.reframe.aspect == "9:16"),
    ("vertical with blurred background", lambda p: p.reframe.mode == "blur"),
    ("stabilize and remove background noise", lambda p: p.effects.stabilize and p.audio.denoise),
    ("enhance the voice", lambda p: p.audio.enhance_voice),
    ("mirror", lambda p: p.effects.flip),
    ("zoom in", lambda p: p.effects.zoom > 1),
    ("make the text pop", lambda p: p.text_overlays[0].animation == "pop"),
    ("outline the text", lambda p: p.text_overlays[0].outline),
    ("serif title", lambda p: p.text_overlays[0].font == "serif"),
])
def test_quick_pro_commands(prompt, check):
    from cutsmith.quick import quick_edit
    base = EditPlan(title="t", rationale="", text_overlays=[TextOverlay(text="W", start=0, end=2)])
    res = quick_edit(prompt, base, 30)
    assert res and check(res[0]), prompt


def test_quick_music_needs_a_file():
    from cutsmith.quick import NeedsFile, quick_edit
    with pytest.raises(NeedsFile):
        quick_edit("add music", EditPlan(title="t", rationale=""), 30)
