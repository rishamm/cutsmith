"""Cutsmith web app: upload, prompt, preview, tweak, export.

    python -m cutsmith.web            # then open http://localhost:8000

Projects live in CUTSMITH_HOME/projects/<id>/:
    source.<ext>, analysis.json, project.json,
    versions/<n>/plan.json, preview.mp4, export.mp4, grade.cube, version.json
Long work (analysis, planning, rendering) runs as background jobs the page polls.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import clips as clipmod, datalog, settings
from . import jobs
from ..analyze import analyze, probe
from ..cli import load_presets, save_preset
from ..looks import apply_look, auto_exposure, balance_gains, resolve_look
from ..plan import EditPlan, Look, Segment
from ..plugins import gemini_key, load_planner, ollama_models, planner_name
from ..render import RenderStopped, compute_timeline, render
from ..validate import PlanRejected, validate_plan

STATIC = Path(__file__).parent / "static"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}

app = FastAPI(title="Cutsmith")


@app.middleware("http")
async def password_gate(request: Request, call_next):
    """Optional shared password (HTTP Basic auth) for hosted test deployments.
    Set CUTSMITH_PASSWORD to turn it on; any username works. Use HTTPS when hosting.
    This is a stopgap until real user accounts exist."""
    password = os.environ.get("CUTSMITH_PASSWORD")
    if password and request.url.path != "/healthz":
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(given.encode(), password.encode())
            except Exception:
                ok = False
        if not ok:
            return Response("Password required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Cutsmith"'})
    return await call_next(request)


@app.get("/healthz")
def healthz():
    return {"ok": True}


settings.apply()


# ------------------------------------------------------------------ storage

def projects_dir() -> Path:
    d = datalog.home() / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_dir(pid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{6,40}", pid):
        raise HTTPException(400, "bad project id")
    d = projects_dir() / pid
    if not d.exists():
        raise HTTPException(404, "project not found")
    return d


def _read(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str))
    tmp.replace(path)


def source_path(d: Path) -> Path:
    meta = _read(d / "project.json", {})
    return d / meta.get("source", "source.mp4")


def version_dirs(d: Path) -> list[Path]:
    vd = d / "versions"
    return sorted((p for p in vd.iterdir() if p.is_dir()), key=lambda p: int(p.name)) if vd.exists() else []


def next_version(d: Path) -> Path:
    existing = [int(p.name) for p in version_dirs(d)]
    v = d / "versions" / str(max(existing, default=0) + 1)
    v.mkdir(parents=True)
    return v


EXPORT_FILES = ("export.mp4", "export.webm", "export.gif")
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}


def version_info(vdir: Path) -> dict:
    info = _read(vdir / "version.json", {})
    info["n"] = int(vdir.name)
    info["files"] = {f: (vdir / f).exists() for f in ("preview.mp4", "proxy.mp4", *EXPORT_FILES, "grade.cube", "plan.json")}
    return info


# ------------------------------------------------------------------ jobs

def submit(kind: str, fn, *args) -> str:
    """Queue a job: in this process (default) or for the worker processes (when REDIS_URL is set)."""
    jobs.TASKS.setdefault(kind, fn)
    return jobs.backend().submit(kind, *args)


def _set(jid: str, **kw):
    jobs.backend().set(jid, **kw)


def make_strips(d: Path, report: dict) -> dict:
    """Timeline media: a filmstrip sprite (one row of thumbnails) and an audio waveform image."""
    src, dur = source_path(d), max(report["duration"], 0.1)
    frames = int(min(120, max(8, dur)))                 # ~1 thumbnail per second, capped
    th = 72
    tw = max(16, int(round(th * report["width"] / report["height"] / 2)) * 2)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
                    f"fps={frames / dur:.6f},scale={tw}:{th},tile={frames}x1", "-frames:v", "1",
                    "-q:v", "5", str(d / "filmstrip.jpg")], check=False)
    strips = {"frames": frames, "w": tw, "h": th, "filmstrip": (d / "filmstrip.jpg").exists(), "waveform": False}
    if report.get("has_audio"):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-filter_complex",
                        "aformat=channel_layouts=mono,showwavespic=s=4000x96:colors=#5b7fb5",
                        "-frames:v", "1", str(d / "waveform.png")], check=False)
        strips["waveform"] = (d / "waveform.png").exists()
    return strips


def _analyze_job(jid: str, pid: str):
    d = project_dir(pid)
    _set(jid, message="Analyzing footage and building the timeline")
    report = analyze(source_path(d), strips_dir=d)     # thumbnails and waveform come from the same passes
    strips = report.pop("strips", None) or make_strips(d, report)
    old = _read(d / "analysis.json", {}) or {}
    if old.get("transcript"):                          # re-analysis (clip added): source times stay valid
        report["transcript"] = old["transcript"]
    _write(d / "analysis.json", report)
    meta = _read(d / "project.json", {})
    meta["strips"] = strips
    _write(d / "project.json", meta)
    return {"analysis": report}


def _add_clip_job(jid: str, pid: str, upload: str, name: str):
    """Append a video to the project: convert it to the project format, join, re-analyze."""
    d = project_dir(pid)
    clip_file = d / "incoming" / upload
    with open(d / ".clips.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)              # one clip at a time per project
        try:
            meta = _read(d / "project.json", {})
            parts = d / "parts"
            parts.mkdir(exist_ok=True)
            src = source_path(d)
            old_dur = probe(src)["duration"]
            if not meta.get("clips"):
                _set(jid, message="Preparing your first clip for joining")
                meta["format"] = clipmod.target_format(probe(src))
                dur0 = clipmod.normalize(src, parts / "000.mp4", meta["format"])
                meta["clips"] = [{"name": meta.get("name", "clip 1"), "file": "000.mp4", "start": 0.0,
                                  "end": round(dur0, 3)}]
            jobs.check(jid)
            n = len(meta["clips"])
            _set(jid, message=f"Converting {name}")
            new = parts / f"{n:03d}.mp4"
            clip_dur = clipmod.normalize(clip_file, new, meta["format"])
            jobs.check(jid)
            _set(jid, message="Joining the clips")
            joined = d / f"joined_{n}.mp4"
            clipmod.join([parts / c["file"] for c in meta["clips"]] + [new], joined)
            total = probe(joined)["duration"]
            start = meta["clips"][-1]["end"]
            clip = {"name": Path(name).stem[:80], "file": new.name, "start": round(start, 3), "end": round(total, 3)}
            # versions that kept "the whole video" keep exactly what they showed before
            for vdir in version_dirs(d):
                plan = _read(vdir / "plan.json")
                if plan is not None and not plan.get("keep_segments"):
                    plan["keep_segments"] = [{"start": 0.0, "end": round(old_dur, 3)}]
                    _write(vdir / "plan.json", plan)
            previous = meta.get("source")
            meta["clips"].append(clip)
            meta["source"] = joined.name
            _write(d / "project.json", meta)
            for f in d.glob("joined_*.mp4"):          # keep the current and previous joins (renders may use it)
                if f.name not in (joined.name, previous):
                    f.unlink(missing_ok=True)
        finally:
            clip_file.unlink(missing_ok=True)
    _set(jid, message="Analyzing the new footage")
    _analyze_job(jid, pid)
    analysis = _read(d / "analysis.json")
    words = (analysis.get("transcript") or {}).get("words")
    if words:                                         # captions already made: add the new clip's speech
        try:
            from ..transcribe import transcribe
            _set(jid, message="Adding captions for the new clip")
            extra = transcribe(new, clip_dur)["words"]
            analysis["transcript"]["words"] = words + [{**w, "start": round(w["start"] + start, 3),
                                                        "end": round(w["end"] + start, 3)} for w in extra]
            _write(d / "analysis.json", analysis)
        except Exception as exc:                      # captions for the rest still work
            clip["note"] = f"captions for this clip failed: {exc}"
    return {"clip": clip, "duration": total}


def _stopper(jid: str):
    b = jobs.backend()
    return lambda: b.is_cancelled(jid)


def _drop_version(vdir: Path):
    """Remove a version that was stopped before it finished."""
    shutil.rmtree(vdir, ignore_errors=True)


def _render_version(jid: str, d: Path, vdir: Path, plan: EditPlan, analysis: dict, label: str):
    """Render the graded preview and the editor's live-view proxy at the same time."""
    src = source_path(d)
    # The editor's live view: same cut, no grade and no text, so color and text can be
    # previewed instantly in the browser (WebGL LUT + HTML text) on the edited timeline.
    ranges = compute_timeline(plan, src, probe(src))
    proxy_plan = EditPlan(title="proxy", rationale="", keep_segments=[Segment(start=s, end=e) for s, e in ranges],
                          look=Look(auto_balance=False))   # 1x, uncropped, ungraded, no text/fades
    _set(jid, message=f"Rendering: {label}")
    stop = _stopper(jid)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            proxy = pool.submit(render, proxy_plan, src, vdir / "proxy.mp4", analysis, True, None, "ultrafast", stop)
            summary = render(plan, src, vdir / "preview.mp4", analysis, preview=True, keep_lut=vdir / "grade.cube",
                             should_stop=stop)
            proxy.result()
    except RenderStopped:
        raise jobs.Cancelled()
    info = _read(vdir / "version.json", {})
    info["preview"] = summary
    for n in summary.get("notes", []):
        if n not in info.setdefault("warnings", []):
            info["warnings"].append(n)
    _write(vdir / "version.json", info)
    return summary


UNCHANGED = "unchanged: the planner found nothing to change for this request"


def _same_edit(a: dict, b: dict) -> bool:
    strip = lambda x: {k: v for k, v in x.items() if k not in ("title", "rationale")}
    return strip(a) == strip(EditPlan.model_validate(b).model_dump())


def _edit_job(jid: str, pid: str, prompt: str, planner_spec: str | None, variants: int, parent: int | None):
    d = project_dir(pid)
    analysis = _read(d / "analysis.json")
    if not analysis:
        raise RuntimeError("Footage is still being analyzed")
    planner = load_planner(planner_spec or None)
    name = planner_name(planner)
    files = [{"name": x["name"], "kind": x["kind"]} for x in list_assets(pid)]
    if files:
        analysis = {**analysis, "uploaded_files": files}
    pclips = _read(d / "project.json", {}).get("clips") or []
    if len(pclips) > 1:
        analysis = {**analysis, "clips": [{"name": c["name"], "start": c["start"], "end": c["end"]} for c in pclips]}

    brief, prev = prompt, None
    if parent:  # follow-up instruction: give the planner the current plan to revise
        prev = _read(d / "versions" / str(parent) / "plan.json")
        if prev and not getattr(planner, "supports_current", False):
            brief = (f"{prompt}\n\nThis is a revision. Start from the current plan below, change only what "
                     f"the instruction asks, and keep everything else.\nCURRENT PLAN:\n{json.dumps(prev)}")

    _set(jid, message=f"Planning with {name}")
    try:
        def progress(msg):        # live status from slow planners (Ollama); also where Stop takes effect
            jobs.check(jid)
            _set(jid, message=msg)
        planner.progress = progress
    except AttributeError:
        pass
    t0 = time.time()
    if prev and getattr(planner, "supports_current", False):
        raw = planner.plan(prompt, analysis, variants, load_presets(), current=EditPlan.model_validate(prev))
    else:
        raw = planner.plan(brief, analysis, variants, load_presets())
    jobs.check(jid)          # stopped while the planner was thinking: throw its answer away
    t_plan = time.time() - t0
    usage = getattr(planner, "last_usage", {}) or {}

    made, all_warns, renders = [], [], []
    for p in raw:
        try:
            plan, warns = validate_plan(p, analysis)
        except PlanRejected as exc:
            all_warns.append([f"rejected: {exc}"])
            continue
        if prev and _same_edit(plan.model_dump(), prev):
            warns.append(UNCHANGED)
        vdir = next_version(d)
        _write(vdir / "plan.json", plan.model_dump())
        _write(vdir / "version.json", {"title": plan.title, "rationale": plan.rationale, "prompt": prompt,
                                       "planner": name, "warnings": warns, "parent": parent,
                                       "usage": usage, "created": time.time()})
        try:
            jobs.check(jid)
            renders.append({"version": int(vdir.name), **_render_version(jid, d, vdir, plan, analysis, plan.title)})
        except jobs.Cancelled:
            _drop_version(vdir)
            raise
        made.append(plan)
        all_warns.append(warns)
    if not made:
        raise RuntimeError("The planner returned no usable plan")
    datalog.log_edit(f"{pid}-{renders[0]['version']}", prompt=prompt, analysis=analysis, planner=name,
                     plans=made, warnings=all_warns, renders=renders, usage=usage,
                     seconds={"plan": round(t_plan, 2)})
    return {"versions": [r["version"] for r in renders]}


def _manual_job(jid: str, pid: str, plan_data: dict, parent: int | None, note: str):
    d = project_dir(pid)
    analysis = _read(d / "analysis.json")
    plan, warns = validate_plan(EditPlan.model_validate(plan_data), analysis)
    vdir = next_version(d)
    _write(vdir / "plan.json", plan.model_dump())
    _write(vdir / "version.json", {"title": plan.title, "rationale": plan.rationale, "prompt": note,
                                   "planner": "manual", "warnings": warns, "parent": parent,
                                   "created": time.time()})
    try:
        _render_version(jid, d, vdir, plan, analysis, plan.title)
    except jobs.Cancelled:
        _drop_version(vdir)
        raise
    if parent:  # a manual change to an AI plan is the most valuable training signal
        datalog.log_feedback(f"{pid}-{parent}", "edited", final_plan=plan, note=note)
    return {"versions": [int(vdir.name)]}


def _export_job(jid: str, pid: str, n: int, options: dict | None = None):
    d = project_dir(pid)
    vdir = d / "versions" / str(n)
    plan = EditPlan.model_validate(_read(vdir / "plan.json"))
    options = options or {}
    out = vdir / f"export.{options.get('format', 'mp4')}"
    _set(jid, message=f"Exporting {out.suffix[1:].upper()}")
    try:
        summary = render(plan, source_path(d), out, _read(d / "analysis.json"),
                         keep_lut=vdir / "grade.cube", should_stop=_stopper(jid), export=options)
    except RenderStopped:
        out.unlink(missing_ok=True)
        raise jobs.Cancelled()
    summary["file"] = out.name
    info = _read(vdir / "version.json", {})
    info["export"] = summary
    _write(vdir / "version.json", info)
    return summary


def _transcribe_job(jid: str, pid: str):
    from ..transcribe import transcribe
    d = project_dir(pid)
    analysis = _read(d / "analysis.json")
    if not analysis:
        raise RuntimeError("Footage is still being analyzed")
    if not analysis.get("has_audio"):
        raise RuntimeError("This video has no sound, so there is nothing to caption.")
    _set(jid, message="Listening to the speech (this takes about a quarter of the video's length)")
    result = transcribe(source_path(d), analysis["duration"])
    jobs.check(jid)
    analysis = _read(d / "analysis.json")       # re-read: keep anything written meanwhile
    analysis["transcript"] = result
    _write(d / "analysis.json", analysis)
    if not result["words"]:
        raise RuntimeError("No speech was found in this video.")
    return {"words": len(result["words"]), "engine": result["engine"]}


jobs.TASKS.update(analyze=_analyze_job, edit=_edit_job, manual=_manual_job, export=_export_job,
                  transcribe=_transcribe_job, add_clip=_add_clip_job)


# ------------------------------------------------------------------ API

@app.get("/api/projects")
def list_projects():
    out = []
    for d in sorted(projects_dir().iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        meta = _read(d / "project.json")
        if meta:
            out.append({**meta, "versions": len(version_dirs(d)), "analyzed": (d / "analysis.json").exists()})
    return out


def _new_project(filename: str) -> tuple[str, Path, str]:
    ext = Path(filename or "video.mp4").suffix.lower()
    if ext not in VIDEO_EXT:
        raise HTTPException(400, f"Unsupported file type '{ext or 'none'}'. Use one of: {', '.join(sorted(VIDEO_EXT))}")
    pid = time.strftime("%y%m%d") + "-" + uuid.uuid4().hex[:8]
    d = projects_dir() / pid
    d.mkdir()
    return pid, d, ext


def _finish_project(pid: str, d: Path, filename: str, ext: str) -> dict:
    _write(d / "project.json", {"id": pid, "name": Path(filename or "video").stem[:80],
                                "source": f"source{ext}", "created": time.time()})
    return {"id": pid, "job": submit("analyze", _analyze_job, pid)}


@app.post("/api/projects")
async def create_project(file: UploadFile = File(...)):
    """Single-request upload (fine for small files and API clients)."""
    pid, d, ext = _new_project(file.filename)
    with open(d / f"source{ext}", "wb") as out:
        shutil.copyfileobj(file.file, out, length=4 * 1024 * 1024)
    return _finish_project(pid, d, file.filename, ext)


@app.post("/api/projects/{pid}/clips")
async def add_clip(pid: str, file: UploadFile = File(...)):
    """Single-request version of adding a clip (the web page uses chunked uploads with ?project=)."""
    d = project_dir(pid)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in VIDEO_EXT:
        raise HTTPException(400, f"Unsupported file type '{ext or 'none'}'. Use one of: {', '.join(sorted(VIDEO_EXT))}")
    if not _read(d / "analysis.json"):
        raise HTTPException(409, "The first video is still being analyzed; add clips when it's ready.")
    (d / "incoming").mkdir(exist_ok=True)
    name = uuid.uuid4().hex[:12] + ext
    with open(d / "incoming" / name, "wb") as out:
        shutil.copyfileobj(file.file, out, length=4 * 1024 * 1024)
    return {"id": pid, "job": submit("add_clip", _add_clip_job, pid, name, file.filename)}


# ---- chunked uploads: big files in small pieces, so proxies and tunnels with request-size
# limits (GitHub Codespaces, Cloudflare, many hosts) don't reject them, and a failed piece is retried.
CHUNK_SIZE = 8 * 1024 * 1024
MAX_UPLOAD = int(os.environ.get("CUTSMITH_MAX_UPLOAD_MB", "8192")) * 1024 * 1024


def uploads_dir() -> Path:
    d = datalog.home() / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _upload(uid: str) -> tuple[Path, dict]:
    if not re.fullmatch(r"[a-f0-9]{16}", uid):
        raise HTTPException(400, "bad upload id")
    d = uploads_dir() / uid
    meta = _read(d / "meta.json")
    if not meta:
        raise HTTPException(404, "upload not found or already finished")
    return d, meta


class UploadStart(BaseModel):
    filename: str
    size: int


@app.post("/api/uploads")
def start_upload(req: UploadStart):
    ext = Path(req.filename).suffix.lower()
    if ext not in VIDEO_EXT:
        raise HTTPException(400, f"Unsupported file type '{ext or 'none'}'. Use one of: {', '.join(sorted(VIDEO_EXT))}")
    if req.size <= 0:
        raise HTTPException(400, "The file is empty")
    if req.size > MAX_UPLOAD:
        raise HTTPException(413, f"File is {req.size / 1e9:.1f} GB; the limit is {MAX_UPLOAD / 1e9:.1f} GB "
                                 f"(set CUTSMITH_MAX_UPLOAD_MB to change it)")
    uid = uuid.uuid4().hex[:16]
    d = uploads_dir() / uid
    d.mkdir()
    chunks = -(-req.size // CHUNK_SIZE)
    _write(d / "meta.json", {"filename": req.filename, "size": req.size, "chunks": chunks, "started": time.time()})
    return {"upload_id": uid, "chunk_size": CHUNK_SIZE, "chunks": chunks}


@app.put("/api/uploads/{uid}/{index}")
async def upload_chunk(uid: str, index: int, request: Request):
    d, meta = _upload(uid)
    if not 0 <= index < meta["chunks"]:
        raise HTTPException(400, "chunk index out of range")
    expected = min(CHUNK_SIZE, meta["size"] - index * CHUNK_SIZE)
    tmp = d / f"{index}.part.tmp"
    written = 0
    with open(tmp, "wb") as out:
        async for piece in request.stream():
            written += len(piece)
            if written > expected:
                raise HTTPException(400, "chunk larger than expected")
            out.write(piece)
    if written != expected:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, f"chunk {index} incomplete ({written} of {expected} bytes); retry it")
    tmp.replace(d / f"{index}.part")      # a retried chunk simply overwrites
    return {"ok": True, "received": written}


@app.post("/api/uploads/{uid}/complete")
def complete_upload(uid: str, project: str | None = None):
    """Finish an upload: a new project, or (with ?project=<id>) a clip added to the end of that project."""
    d, meta = _upload(uid)
    missing = [i for i in range(meta["chunks"]) if not (d / f"{i}.part").exists()]
    if missing:
        raise HTTPException(400, f"{len(missing)} chunk(s) missing, e.g. #{missing[0]}")
    if project:
        pdir = project_dir(project)
        if not _read(pdir / "analysis.json"):
            raise HTTPException(409, "The first video is still being analyzed; add clips when it's ready.")
        inc = pdir / "incoming"
        inc.mkdir(exist_ok=True)
        name = uuid.uuid4().hex[:12] + Path(meta["filename"]).suffix.lower()
        with open(inc / name, "wb") as out:
            for i in range(meta["chunks"]):
                with open(d / f"{i}.part", "rb") as part:
                    shutil.copyfileobj(part, out, length=4 * 1024 * 1024)
        shutil.rmtree(d)
        return {"id": project, "job": submit("add_clip", _add_clip_job, project, name, meta["filename"])}
    pid, pdir, ext = _new_project(meta["filename"])
    with open(pdir / f"source{ext}", "wb") as out:
        for i in range(meta["chunks"]):
            with open(d / f"{i}.part", "rb") as part:
                shutil.copyfileobj(part, out, length=4 * 1024 * 1024)
    if (pdir / f"source{ext}").stat().st_size != meta["size"]:
        shutil.rmtree(pdir)
        raise HTTPException(400, "assembled file size doesn't match; please upload again")
    shutil.rmtree(d)
    return _finish_project(pid, pdir, meta["filename"], ext)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    d = project_dir(pid)
    return {**_read(d / "project.json"), "analysis": _read(d / "analysis.json"),
            "versions": [version_info(v) for v in version_dirs(d)]}


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    shutil.rmtree(project_dir(pid))
    return {"ok": True}


@app.get("/api/projects/{pid}/strip/{name}")
def strip_file(pid: str, name: str):
    if name not in ("filmstrip.jpg", "waveform.png"):
        raise HTTPException(404)
    d = project_dir(pid)
    path = d / name
    if not path.exists():                       # projects analyzed before strips existed
        report = _read(d / "analysis.json")
        if not report:
            raise HTTPException(404, "not analyzed yet")
        meta = _read(d / "project.json", {})
        meta["strips"] = make_strips(d, report)
        _write(d / "project.json", meta)
        if not path.exists():
            raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "max-age=3600"})


@app.get("/api/projects/{pid}/source")
def get_source(pid: str):
    return FileResponse(source_path(project_dir(pid)))


class EditRequest(BaseModel):
    prompt: str
    planner: str | None = None
    variants: int = 1
    parent: int | None = None


@app.post("/api/projects/{pid}/edit")
def edit(pid: str, req: EditRequest):
    project_dir(pid)
    if not req.prompt.strip():
        raise HTTPException(400, "Describe the edit you want")
    return {"job": submit("edit", _edit_job, pid, req.prompt, req.planner, max(1, min(req.variants, 4)), req.parent)}


class PlanRequest(BaseModel):
    plan: dict
    parent: int | None = None
    note: str = "manual adjustment"


@app.post("/api/projects/{pid}/versions")
def save_version(pid: str, req: PlanRequest):
    project_dir(pid)
    try:
        EditPlan.model_validate(req.plan)
    except Exception as exc:
        raise HTTPException(400, f"Invalid plan: {exc}")
    return {"job": submit("manual", _manual_job, pid, req.plan, req.parent, req.note)}


@app.get("/api/projects/{pid}/versions/{n}/{name}")
def version_file(pid: str, n: int, name: str):
    if name not in ("preview.mp4", "proxy.mp4", *EXPORT_FILES, "grade.cube", "plan.json"):
        raise HTTPException(404)
    path = project_dir(pid) / "versions" / str(n) / name
    if not path.exists():
        raise HTTPException(404, "not rendered yet")
    project = _read(project_dir(pid) / "project.json")
    download = f"{project['name']}-v{n}{Path(name).suffix}" if name not in ("preview.mp4", "proxy.mp4") else None
    return FileResponse(path, filename=download)


class ExportRequest(BaseModel):
    height: int | None = None          # None = full resolution
    fps: int | None = None             # None = same as the source
    quality: str = "standard"          # high | standard | small
    format: str = "mp4"                # mp4 | webm | gif


@app.post("/api/projects/{pid}/versions/{n}/export")
def export(pid: str, n: int, req: ExportRequest | None = None):
    if not (project_dir(pid) / "versions" / str(n) / "plan.json").exists():
        raise HTTPException(404)
    req = req or ExportRequest()
    if req.format not in ("mp4", "webm", "gif") or req.quality not in ("high", "standard", "small") \
            or (req.height and not 144 <= req.height <= 4320) or (req.fps and not 1 <= req.fps <= 120):
        raise HTTPException(400, "unsupported export settings")
    return {"job": submit("export", _export_job, pid, n, req.model_dump())}


# ------------------------------------------------------------------ captions and uploaded assets

@app.post("/api/projects/{pid}/transcribe")
def transcribe_project(pid: str):
    project_dir(pid)
    return {"job": submit("transcribe", _transcribe_job, pid)}


class TranscriptUpdate(BaseModel):
    words: list[dict]


@app.put("/api/projects/{pid}/transcript")
def put_transcript(pid: str, req: TranscriptUpdate):
    """Fixes typed into the transcript (captions are made from these words)."""
    d = project_dir(pid)
    analysis = _read(d / "analysis.json")
    if not analysis or not analysis.get("transcript"):
        raise HTTPException(400, "No transcript yet")
    words = []
    for w in req.words[:200000]:
        try:
            s, e, t = float(w["start"]), float(w["end"]), str(w["text"]).strip()[:80]
        except (KeyError, TypeError, ValueError):
            continue
        if t and e > s >= 0:
            words.append({"start": round(s, 3), "end": round(e, 3), "text": t})
    analysis["transcript"]["words"] = words
    analysis["transcript"]["edited"] = True
    _write(d / "analysis.json", analysis)
    return {"words": len(words)}


def _asset_dir(pid: str) -> Path:
    d = project_dir(pid) / "assets"
    d.mkdir(exist_ok=True)
    return d


def _asset_kind(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return "audio" if ext in AUDIO_EXT else "image" if ext in IMAGE_EXT else None


@app.get("/api/projects/{pid}/assets")
def list_assets(pid: str):
    return [{"name": p.name, "kind": _asset_kind(p.name), "size": p.stat().st_size}
            for p in sorted(_asset_dir(pid).iterdir()) if _asset_kind(p.name)]


@app.post("/api/projects/{pid}/assets")
async def upload_asset(pid: str, file: UploadFile = File(...)):
    """Music or a logo/sticker image for this project."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(file.filename or "file").name).strip("._") or "file"
    kind = _asset_kind(name)
    if not kind:
        raise HTTPException(400, "Use an audio file (mp3, wav, m4a, ogg, flac) or an image (png, jpg, webp).")
    d = _asset_dir(pid)
    dest, k = d / name, 1
    while dest.exists():
        dest = d / f"{Path(name).stem}-{k}{Path(name).suffix}"
        k += 1
    size, limit = 0, 200 * 1024 * 1024
    with open(dest, "wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "File too large (200 MB max).")
            out.write(chunk)
    return {"name": dest.name, "kind": kind}


@app.get("/api/projects/{pid}/assets/{name}")
def get_asset(pid: str, name: str):
    path = _asset_dir(pid) / Path(name).name
    if not path.is_file() or not _asset_kind(path.name):
        raise HTTPException(404)
    return FileResponse(path)


@app.delete("/api/projects/{pid}/assets/{name}")
def delete_asset(pid: str, name: str):
    (_asset_dir(pid) / Path(name).name).unlink(missing_ok=True)
    return {"ok": True}


class FeedbackRequest(BaseModel):
    verdict: str  # accepted | rejected
    note: str = ""


@app.post("/api/projects/{pid}/versions/{n}/feedback")
def feedback(pid: str, n: int, req: FeedbackRequest):
    if req.verdict not in ("accepted", "rejected"):
        raise HTTPException(400, "verdict must be accepted or rejected")
    vdir = project_dir(pid) / "versions" / str(n)
    info = _read(vdir / "version.json", {})
    root = info.get("parent") if info.get("planner") == "manual" else None
    datalog.log_feedback(f"{pid}-{root or n}", req.verdict, note=req.note)
    info["feedback"] = req.verdict
    _write(vdir / "version.json", info)
    return {"ok": True}


class PresetRequest(BaseModel):
    name: str


@app.post("/api/projects/{pid}/versions/{n}/preset")
def make_preset(pid: str, n: int, req: PresetRequest):
    plan = EditPlan.model_validate(_read(project_dir(pid) / "versions" / str(n) / "plan.json"))
    return {"path": str(save_preset(req.name, plan))}


@app.get("/api/presets")
def presets():
    return load_presets()


@app.get("/api/jobs/{jid}")
def job(jid: str):
    found = jobs.backend().get(jid)
    if not found:
        raise HTTPException(404)
    return found


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    """Stop button: stops planning or rendering; a half-made version is removed."""
    if not jobs.backend().get(jid):
        raise HTTPException(404)
    return {"ok": jobs.backend().cancel(jid)}


@app.get("/api/planners")
def planners():
    settings.apply()
    out = [
        {"spec": "", "label": f"Auto ({os.environ.get('CUTSMITH_PLANNER') or 'Claude, else Gemini, else rules'})"},
        {"spec": "gemini", "label": "Gemini: free tier (Google AI Studio key)", "needs": "gemini_api_key",
         "ready": bool(gemini_key())},
        {"spec": "rules", "label": "Rules: free, keywords only", "ready": True},
        {"spec": "claude", "label": "Claude Opus 5.5: best, paid", "needs": "anthropic_api_key",
         "ready": bool(os.environ.get("ANTHROPIC_API_KEY"))},
        {"spec": "claude:claude-sonnet-5-5", "label": "Claude Sonnet 5.5: cheaper", "needs": "anthropic_api_key",
         "ready": bool(os.environ.get("ANTHROPIC_API_KEY"))},
        {"spec": "route:rules|claude", "label": "Router: rules for simple, Claude for creative",
         "needs": "anthropic_api_key", "ready": bool(os.environ.get("ANTHROPIC_API_KEY"))},
    ]
    return out + [{"spec": f"ollama:{m}", "label": f"Ollama {m}: free, self-hosted", "ready": True}
                  for m in ollama_models()]


# ------------------------------------------------------------------ settings

@app.get("/api/settings")
def get_settings():
    data = settings.public()
    data["ollama_models"] = ollama_models()
    data["password_protected"] = bool(os.environ.get("CUTSMITH_PASSWORD"))
    data["jobs"] = jobs.backend().kind
    data["ai_ready"] = bool(data["gemini_api_key"]["set"] or data["anthropic_api_key"]["set"] or data["ollama_models"])
    return data


class SettingsUpdate(BaseModel):
    gemini_api_key: str | None = None
    anthropic_api_key: str | None = None
    ollama_host: str | None = None
    default_planner: str | None = None


def _settings_allowed():
    # Anyone who can open the app can change its keys, so on a public address require the password.
    host = os.environ.get("CUTSMITH_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost") and not os.environ.get("CUTSMITH_PASSWORD") \
            and not os.environ.get("CUTSMITH_ALLOW_OPEN_SETTINGS"):
        raise HTTPException(403, "Set CUTSMITH_PASSWORD on the server before changing settings from the web: "
                                 "without it, anyone who can reach this address could read your usage or "
                                 "replace your keys.")


@app.put("/api/settings")
def put_settings(req: SettingsUpdate):
    _settings_allowed()
    changes = {k: v for k, v in req.model_dump().items() if v is not None}
    if "default_planner" in changes and changes["default_planner"]:
        try:
            load_planner_spec_check(changes["default_planner"])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    settings.save(changes)
    return get_settings()


def load_planner_spec_check(spec: str):
    ok = spec in ("auto", "rules", "claude", "gemini") or spec.startswith(("claude:", "gemini:", "ollama:", "route:"))
    if not ok:
        raise ValueError(f"Unknown planner {spec!r}")


class SettingsTest(BaseModel):
    service: str                  # gemini | anthropic | ollama
    value: str | None = None      # a key or host typed in the form but not saved yet


@app.post("/api/settings/test")
def test_settings(req: SettingsTest):
    """Check a key or host without spending tokens. Uses the typed value, else the saved one."""
    settings.apply()
    try:
        if req.service == "gemini":
            from ..plugins import GeminiPlanner
            key = req.value or gemini_key()
            if not key:
                return {"ok": False, "message": "No Gemini key yet."}
            p = GeminiPlanner.__new__(GeminiPlanner)
            p.key, p.timeout = key, 15
            p.base = (os.environ.get("CUTSMITH_GEMINI_URL") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
            p._call("GET", "models?pageSize=1")
            return {"ok": True, "message": f"Gemini key works. Model: {p._pick_model()}"}
        if req.service == "anthropic":
            key = req.value or os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                return {"ok": False, "message": "No Claude key yet."}
            import anthropic
            from ..planner import MODEL
            anthropic.Anthropic(api_key=key, max_retries=0, timeout=15).models.retrieve(MODEL)
            return {"ok": True, "message": "Claude key works."}
        if req.service == "ollama":
            host = req.value or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
            models = ollama_models(host, timeout=3)
            if not models:
                return {"ok": False, "message": f"No models found at {host}. Is Ollama running there, "
                                                "with a model pulled (ollama pull qwen3:4b)?"}
            return {"ok": True, "message": f"Ollama works: {', '.join(models)}", "models": models}
    except Exception as exc:
        msg = str(exc)
        if "authentication" in type(exc).__name__.lower() or "401" in msg:
            msg = "The key was rejected. Check that you copied all of it."
        return {"ok": False, "message": msg[:300]}
    raise HTTPException(400, "unknown service")


class QuickRequest(BaseModel):
    prompt: str
    plan: dict
    duration: float = 60.0


@app.post("/api/quick")
def quick(req: QuickRequest):
    """Simple instructions ("make the text red", "vertical", "2x speed") applied instantly, no AI.
    ok=false means the request needs the AI planner."""
    from ..quick import NeedsFile, quick_edit
    try:
        plan = EditPlan.model_validate(req.plan)
    except Exception:
        return {"ok": False}
    try:
        res = quick_edit(req.prompt, plan, req.duration)
    except NeedsFile as exc:
        return {"ok": False, "needs": exc.kind}
    if not res:
        return {"ok": False}
    new, changes = res
    return {"ok": True, "plan": new.model_dump(), "changes": changes}


class LutRequest(BaseModel):
    look: dict
    project: str | None = None
    size: int = 33


@app.post("/api/lut")
def lut(req: LutRequest):
    """The grade as raw RGB bytes (size^3 x 3, red fastest) for the live WebGL preview.
    Same math as the render, so what you see while dragging sliders is what you export."""
    look = resolve_look(Look.model_validate(req.look))
    gains = (1.0, 1.0, 1.0)
    if req.project and look.auto_balance:
        stats = (_read(project_dir(req.project) / "analysis.json") or {}).get("color", {})
        if stats:
            gains = balance_gains(stats)
            look = look.model_copy(update={"exposure": look.exposure + auto_exposure(stats)})
    n = max(9, min(req.size, 65))
    grid = np.linspace(0, 1, n)
    b, g, r = np.meshgrid(grid, grid, grid, indexing="ij")
    out = apply_look(np.stack([r, g, b], axis=-1).reshape(-1, 3), look, gains)
    data = (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8).tobytes()
    return Response(data, media_type="application/octet-stream",
                    headers={"X-Lut-Size": str(n), "X-Vignette": f"{look.vignette:.3f}"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
