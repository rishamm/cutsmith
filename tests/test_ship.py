"""Settings store, the Redis job queue (with a fake Redis) and the combined analysis passes."""
import os
import stat
import threading

import pytest
from fastapi.testclient import TestClient

from tests.test_web import clip, wait  # noqa: F401  (fixture)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    for env in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OLLAMA_HOST", "CUTSMITH_PLANNER",
                "CUTSMITH_PASSWORD", "CUTSMITH_HOST"):
        monkeypatch.delenv(env, raising=False)
    from cutsmith import settings
    monkeypatch.setattr(settings, "_ORIGINAL", {e: None for e in settings.FIELDS.values()})
    from cutsmith.web.app import app
    yield TestClient(app)
    settings.apply()


def test_settings_saved_masked_and_applied(client, tmp_path):
    st = client.get("/api/settings").json()
    assert st["ai_ready"] is False and st["gemini_api_key"] == {"set": False, "masked": "", "source": None}
    assert {p["spec"]: p.get("ready") for p in client.get("/api/planners").json()}["gemini"] is False

    st = client.put("/api/settings", json={"gemini_api_key": "AIzaSecretKey1234", "default_planner": "gemini"}).json()
    assert st["gemini_api_key"]["masked"] == "••••1234" and st["gemini_api_key"]["source"] == "settings"
    assert "AIzaSecretKey1234" not in client.get("/api/settings").text            # never sent back in full
    assert os.environ["GEMINI_API_KEY"] == "AIzaSecretKey1234" and os.environ["CUTSMITH_PLANNER"] == "gemini"
    assert stat.S_IMODE((tmp_path / "settings.json").stat().st_mode) == 0o600
    assert st["ai_ready"] is True
    assert {p["spec"]: p.get("ready") for p in client.get("/api/planners").json()}["gemini"] is True

    client.put("/api/settings", json={"gemini_api_key": ""})                         # remove
    assert "GEMINI_API_KEY" not in os.environ
    assert client.put("/api/settings", json={"default_planner": "bogus"}).status_code == 400


def test_settings_locked_on_public_address_without_password(client, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOST", "0.0.0.0")
    assert client.put("/api/settings", json={"gemini_api_key": "x" * 20}).status_code == 403
    monkeypatch.setenv("CUTSMITH_PASSWORD", "pw")
    r = client.put("/api/settings", json={"gemini_api_key": "x" * 20}, auth=("u", "pw"))
    assert r.status_code == 200 and r.json()["password_protected"] is True


def test_settings_test_endpoint_without_keys(client):
    assert client.post("/api/settings/test", json={"service": "gemini"}).json()["ok"] is False
    r = client.post("/api/settings/test", json={"service": "ollama", "value": "http://127.0.0.1:9"}).json()
    assert r["ok"] is False and "No models" in r["message"]


def test_redis_queue_runs_jobs_in_a_worker(client, clip):  # noqa: F811
    fakeredis = pytest.importorskip("fakeredis")
    from cutsmith.web import jobs
    old = jobs.backend()
    queue = jobs.RedisJobs(client=fakeredis.FakeRedis(decode_responses=True))
    jobs.use(queue)
    stop = threading.Event()

    def worker():                       # stands in for `python -m cutsmith.worker`
        while not stop.is_set():
            queue.work_one(timeout=1)
    t = threading.Thread(target=worker, daemon=True)
    try:
        with open(clip, "rb") as f:
            r = client.post("/api/projects", files={"file": ("clip.mp4", f, "video/mp4")}).json()
        assert client.get(f"/api/jobs/{r['job']}").json()["status"] == "queued"   # the web app only queues
        t.start()
        assert wait(client, r["job"])["analysis"]["duration"] > 2
        meta = client.get(f"/api/projects/{r['id']}").json()
        assert meta["strips"]["filmstrip"] and meta["strips"]["waveform"]
        res = wait(client, client.post(f"/api/projects/{r['id']}/edit",
                                       json={"prompt": "warm, vertical", "planner": "rules"}).json()["job"])
        v = client.get(f"/api/projects/{r['id']}").json()["versions"][0]
        assert v["n"] == res["versions"][0] and v["files"]["preview.mp4"] and v["files"]["proxy.mp4"]
        assert queue.queued() == 0
    finally:
        stop.set()
        jobs.use(old)


def test_analysis_passes_match_single_detectors(clip, tmp_path):  # noqa: F811
    from cutsmith import analyze as A
    rep = A.analyze(clip, strips_dir=tmp_path)
    A._SILENCE_CACHE.clear()
    assert rep["silences"] == [(round(s, 2), round(min(e, rep["duration"]), 2)) for s, e in A.detect_silences(clip)]
    assert rep["loudness_lufs"] == pytest.approx(A.loudness(clip), abs=0.2)
    assert rep["strips"]["filmstrip"] and (tmp_path / "filmstrip.jpg").exists() and (tmp_path / "waveform.png").exists()
    assert set(rep["color"]) == {"r", "g", "b", "luma", "saturation"}
