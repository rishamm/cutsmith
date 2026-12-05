import subprocess
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    from cutsmith.web.app import app
    return TestClient(app)


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-shortest",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


def wait(client, jid, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            assert j["status"] == "done", j["error"]
            return j["result"]
        time.sleep(0.3)
    raise TimeoutError(jid)


def test_full_flow(client, clip):
    with open(clip, "rb") as f:
        r = client.post("/api/projects", files={"file": ("clip.mp4", f, "video/mp4")}).json()
    pid = r["id"]
    assert wait(client, r["job"])["analysis"]["duration"] == pytest.approx(3, abs=0.2)

    res = wait(client, client.post(f"/api/projects/{pid}/edit",
                                   json={"prompt": "black and white, square", "planner": "rules"}).json()["job"])
    n = res["versions"][0]
    v = client.get(f"/api/projects/{pid}").json()["versions"][0]
    assert v["planner"] == "rules" and v["files"]["preview.mp4"] and v["preview"]["size"] == "180x180"
    assert client.get(f"/api/projects/{pid}/versions/{n}/preview.mp4").status_code == 200
    assert client.get(f"/api/projects/{pid}/source", headers={"Range": "bytes=0-99"}).status_code == 206

    plan = client.get(f"/api/projects/{pid}/versions/{n}/plan.json").json()
    plan["look"]["saturation"] = 9           # out of range: the checker should clamp it
    res2 = wait(client, client.post(f"/api/projects/{pid}/versions", json={"plan": plan, "parent": n}).json()["job"])
    v2 = client.get(f"/api/projects/{pid}").json()["versions"][-1]
    assert v2["n"] == res2["versions"][0] and v2["planner"] == "manual" and v2["warnings"]

    wait(client, client.post(f"/api/projects/{pid}/versions/{n}/export").json()["job"])
    r = client.get(f"/api/projects/{pid}/versions/{n}/export.mp4")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert client.post(f"/api/projects/{pid}/versions/{n}/feedback", json={"verdict": "accepted"}).json()["ok"]


def test_lut_endpoint_matches_render_math(client):
    r = client.post("/api/lut", json={"look": {"base_look": "noir", "auto_balance": False}, "size": 17})
    data = r.content
    assert r.headers["X-Lut-Size"] == "17" and len(data) == 17 ** 3 * 3
    assert all(data[i] == data[i + 1] == data[i + 2] for i in range(0, len(data), 3 * 97))  # monochrome


def test_rejects_bad_input(client):
    assert client.get("/api/projects/nope-123456").status_code == 404
    assert client.get("/api/projects/NOT_valid!").status_code == 400
    r = client.post("/api/projects", files={"file": ("notes.txt", b"hi", "text/plain")})
    assert r.status_code == 400


def test_password_gate(client, monkeypatch):
    monkeypatch.setenv("CUTSMITH_PASSWORD", "s3cret")
    assert client.get("/healthz").status_code == 200            # health checks stay open
    assert client.get("/api/planners").status_code == 401
    assert client.get("/api/planners", auth=("any", "wrong")).status_code == 401
    assert client.get("/api/planners", auth=("any", "s3cret")).status_code == 200
    monkeypatch.delenv("CUTSMITH_PASSWORD")
    assert client.get("/api/planners").status_code == 200       # off by default for local use


def test_chunked_upload(client, clip, monkeypatch):
    import cutsmith.web.app as webapp
    monkeypatch.setattr(webapp, "CHUNK_SIZE", 20_000)          # force many chunks
    data = clip.read_bytes()
    init = client.post("/api/uploads", json={"filename": "big.mp4", "size": len(data)}).json()
    assert init["chunks"] == -(-len(data) // 20_000) and init["chunks"] > 2
    uid, cs = init["upload_id"], init["chunk_size"]
    assert client.post(f"/api/uploads/{uid}/complete").status_code == 400      # nothing sent yet
    for i in range(init["chunks"]):
        assert client.put(f"/api/uploads/{uid}/{i}", content=data[i * cs:(i + 1) * cs]).status_code == 200
    assert client.put(f"/api/uploads/{uid}/0", content=data[:cs]).status_code == 200   # retry overwrites
    assert client.put(f"/api/uploads/{uid}/1", content=b"short").status_code == 400    # truncated chunk
    assert client.put(f"/api/uploads/{uid}/1", content=data[cs:2 * cs]).status_code == 200
    res = client.post(f"/api/uploads/{uid}/complete").json()
    assert wait(client, res["job"])["analysis"]["duration"] == pytest.approx(3, abs=0.2)
    assert client.get(f"/api/projects/{res['id']}/source").content == data           # byte-identical


def test_chunked_upload_limits(client, monkeypatch):
    import cutsmith.web.app as webapp
    monkeypatch.setattr(webapp, "MAX_UPLOAD", 1000)
    assert client.post("/api/uploads", json={"filename": "a.mp4", "size": 5000}).status_code == 413
    assert client.post("/api/uploads", json={"filename": "a.txt", "size": 10}).status_code == 400
    assert client.post("/api/uploads", json={"filename": "a.mp4", "size": 0}).status_code == 400
    assert client.put("/api/uploads/0123456789abcdef/0", content=b"x").status_code == 404


def test_editor_timeline_media(client, clip):
    """The timeline editor needs thumbnails, a waveform, the cut list and an ungraded 1x proxy."""
    with open(clip, "rb") as f:
        r = client.post("/api/projects", files={"file": ("clip.mp4", f, "video/mp4")}).json()
    pid = r["id"]
    wait(client, r["job"])
    p = client.get(f"/api/projects/{pid}").json()
    assert p["strips"]["filmstrip"] and p["strips"]["waveform"] and p["strips"]["frames"] >= 3
    for name in ("filmstrip.jpg", "waveform.png"):
        assert client.get(f"/api/projects/{pid}/strip/{name}").status_code == 200
    assert client.get(f"/api/projects/{pid}/strip/other.png").status_code == 404

    # a manual cut from the editor: two pieces, double speed, square crop
    plan = {"title": "Manual edit", "rationale": "", "speed": 2.0, "reframe": {"aspect": "1:1"},
            "keep_segments": [{"start": 0.0, "end": 1.0}, {"start": 2.0, "end": 3.0}]}
    n = wait(client, client.post(f"/api/projects/{pid}/versions", json={"plan": plan}).json()["job"])["versions"][0]
    v = client.get(f"/api/projects/{pid}").json()["versions"][-1]
    assert v["files"]["proxy.mp4"]
    assert v["preview"]["timeline"]["ranges"] == [[0.0, 1.0], [2.0, 3.0]] and v["preview"]["timeline"]["speed"] == 2.0
    assert client.get(f"/api/projects/{pid}/versions/{n}/proxy.mp4").status_code == 200
    from cutsmith.analyze import probe
    from cutsmith.web.app import project_dir
    info = probe(project_dir(pid) / "versions" / str(n) / "proxy.mp4")
    assert info["duration"] == pytest.approx(2.0, abs=0.15)          # 1x: both pieces at normal speed
    assert info["width"] / info["height"] == pytest.approx(16 / 9, abs=0.02)   # uncropped
