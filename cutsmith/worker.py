"""Render worker: runs queued jobs (analysis, AI edits, renders) from Redis.

    REDIS_URL=redis://localhost:6379/0 python -m cutsmith.worker

Run as many as your CPUs allow (each ffmpeg job already uses several cores; about one worker per
4 cores is a good start). Workers must see the same CUTSMITH_HOME (data volume) as the web app.
"""
from __future__ import annotations

import os
import signal
import sys
import time


def main():
    if not os.environ.get("REDIS_URL"):
        sys.exit("Set REDIS_URL (e.g. redis://localhost:6379/0). Without Redis the web app runs jobs itself.")
    import importlib
    importlib.import_module("cutsmith.web.app")   # registers the job types
    from .web import jobs
    import redis
    b = jobs.backend()
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))   # finish the current job, then exit
    print(f"[cutsmith] worker ready, waiting for jobs on {jobs.QUEUE}", flush=True)
    delay = 1
    while not stop:
        try:
            b.work_one(timeout=5)
            delay = 1
        except (redis.ConnectionError, redis.TimeoutError) as exc:   # Redis restarting: wait and retry
            print(f"[cutsmith] Redis unavailable ({exc}); retrying in {delay}s", flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 30)


if __name__ == "__main__":
    main()
