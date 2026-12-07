"""Background jobs (analysis, AI edits, renders).

Two backends with the same interface:
- LocalJobs: a thread pool inside the web process. Zero setup; good for one machine.
- RedisJobs: used when REDIS_URL is set. The web process only queues jobs; any number of worker
  processes (`python -m cutsmith.worker`, on this or other machines sharing the data volume) run them.
  Job status lives in Redis, so it survives web restarts and works with several web processes.

Jobs are registered by name (`@jobs.task("edit")`) so a worker can run them from a queue message.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

TASKS: dict[str, Callable] = {}
JOB_TTL = 7 * 24 * 3600          # seconds a finished job's status is kept in Redis
QUEUE = "cutsmith:queue"


class Cancelled(Exception):
    """Raised inside a job when the user pressed Stop."""


def task(name: str):
    def deco(fn):
        TASKS[name] = fn
        return fn
    return deco


def _new(kind: str) -> dict:
    return {"id": uuid.uuid4().hex[:10], "kind": kind, "status": "queued", "message": "", "result": None,
            "error": None, "started": time.time()}


def run_task(backend, jid: str, name: str, args: list):
    """Run one job and record the outcome. Saved settings (API keys) are applied first."""
    from .. import settings
    settings.apply()
    if backend.is_cancelled(jid):
        return
    backend.set(jid, status="running", started=time.time())
    try:
        result = TASKS[name](jid, *args)
        if backend.is_cancelled(jid):
            raise Cancelled()
        backend.set(jid, status="done", result=result, finished=time.time())
    except Cancelled:
        backend.set(jid, status="cancelled", message="Stopped", finished=time.time())
    except Exception as exc:  # surfaced to the page
        if backend.is_cancelled(jid):
            backend.set(jid, status="cancelled", message="Stopped", finished=time.time())
            return
        traceback.print_exc()
        backend.set(jid, status="error", error=f"{type(exc).__name__}: {exc}", finished=time.time())


class LocalJobs:
    kind = "local"

    def __init__(self, workers: int | None = None):
        self.pool = ThreadPoolExecutor(max_workers=workers or int(os.environ.get("CUTSMITH_WORKERS", "2")))
        self.jobs: dict[str, dict] = {}
        self.cancelled: set[str] = set()
        self.lock = threading.Lock()

    def submit(self, name: str, *args) -> str:
        job = _new(name)
        with self.lock:
            self.jobs[job["id"]] = job
        self.pool.submit(run_task, self, job["id"], name, list(args))
        return job["id"]

    def set(self, jid: str, **kw):
        with self.lock:
            if jid in self.jobs:
                if jid in self.cancelled and kw.get("status") != "cancelled":
                    kw = {k: v for k, v in kw.items() if k not in ("status", "message", "result")}
                self.jobs[jid].update(kw)

    def get(self, jid: str) -> dict | None:
        with self.lock:
            return dict(self.jobs[jid]) if jid in self.jobs else None

    def cancel(self, jid: str) -> bool:
        with self.lock:
            if jid not in self.jobs or self.jobs[jid]["status"] in ("done", "error", "cancelled"):
                return False
            self.cancelled.add(jid)
            self.jobs[jid].update(status="cancelled", message="Stopped")
            return True

    def is_cancelled(self, jid: str) -> bool:
        return jid in self.cancelled


class RedisJobs:
    kind = "redis"

    def __init__(self, url: str | None = None, client=None):
        if client is None:
            import redis
            # socket_timeout must exceed the queue wait in work_one, or idle workers time out
            client = redis.Redis.from_url(url or os.environ["REDIS_URL"], decode_responses=True,
                                          socket_timeout=30, socket_connect_timeout=10,
                                          health_check_interval=30, retry_on_timeout=True)
        self.r = client

    def _key(self, jid: str) -> str:
        return f"cutsmith:job:{jid}"

    def submit(self, name: str, *args) -> str:
        job = _new(name)
        pipe = self.r.pipeline()
        pipe.set(self._key(job["id"]), json.dumps(job), ex=JOB_TTL)
        pipe.rpush(QUEUE, json.dumps({"id": job["id"], "name": name, "args": list(args)}))
        pipe.execute()
        return job["id"]

    def set(self, jid: str, **kw):
        key = self._key(jid)
        job = json.loads(self.r.get(key) or "{}")
        if kw.get("status") != "cancelled" and self.is_cancelled(jid):
            kw = {k: v for k, v in kw.items() if k not in ("status", "message", "result")}
        job.update(kw)
        self.r.set(key, json.dumps(job, default=str), ex=JOB_TTL)

    def get(self, jid: str) -> dict | None:
        raw = self.r.get(self._key(jid))
        return json.loads(raw) if raw else None

    def cancel(self, jid: str) -> bool:
        job = self.get(jid)
        if not job or job["status"] in ("done", "error", "cancelled"):
            return False
        # a separate key, so a worker's status update can't overwrite the stop request
        self.r.set(f"cutsmith:cancel:{jid}", "1", ex=JOB_TTL)
        self.set(jid, status="cancelled", message="Stopped")
        return True

    def is_cancelled(self, jid: str) -> bool:
        return bool(self.r.exists(f"cutsmith:cancel:{jid}"))

    def queued(self) -> int:
        return int(self.r.llen(QUEUE))

    def work_one(self, timeout: int = 5) -> bool:
        """Take one job off the queue and run it. Returns False if the queue stayed empty."""
        item = self.r.blpop([QUEUE], timeout=timeout)
        if not item:
            return False
        msg = json.loads(item[1])
        if msg.get("name") not in TASKS:
            self.set(msg["id"], status="error", error=f"unknown job type {msg.get('name')!r}")
            return True
        run_task(self, msg["id"], msg["name"], msg["args"])
        return True


_backend = None


def backend():
    global _backend
    if _backend is None:
        _backend = RedisJobs() if os.environ.get("REDIS_URL") else LocalJobs()
    return _backend


def check(jid: str):
    """Call at safe points inside a job: stops it if the user pressed Stop."""
    if backend().is_cancelled(jid):
        raise Cancelled()


def use(b):
    """Swap the backend (tests)."""
    global _backend
    _backend = b
