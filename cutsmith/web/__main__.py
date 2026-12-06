import argparse
import os
import shutil
import sys

from importlib.util import find_spec

missing = [pkg for pkg, mods in (("uvicorn", ["uvicorn"]), ("fastapi", ["fastapi"]),
                                 ("python-multipart", ["python_multipart", "multipart"]))
           if not any(find_spec(m) for m in mods)]
if missing:
    sys.exit(f"Missing Python packages: {', '.join(missing)}. Install the requirements first:\n"
             f"    pip install -r requirements.txt")

import uvicorn  # noqa: E402
if not shutil.which("ffmpeg"):
    sys.exit("ffmpeg is not installed. Install it first:\n"
             "    Linux/Codespaces: sudo apt-get install -y ffmpeg\n"
             "    Mac: brew install ffmpeg    Windows: winget install ffmpeg")

ap = argparse.ArgumentParser(prog="python -m cutsmith.web")
ap.add_argument("--host", default=os.environ.get("CUTSMITH_HOST", "127.0.0.1"))
ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
args = ap.parse_args()
if args.host not in ("127.0.0.1", "localhost") and not os.environ.get("CUTSMITH_PASSWORD"):
    print("WARNING: listening on a public address with no CUTSMITH_PASSWORD set; anyone who can reach "
          "this server can use it (and your planner credits).")
shown = "localhost" if args.host in ("0.0.0.0", "127.0.0.1") else args.host
print(f"Cutsmith is running: open http://{shown}:{args.port}")
# Several web processes only make sense with the Redis queue (local jobs live inside one process).
workers = int(os.environ.get("WEB_CONCURRENCY", "1")) if os.environ.get("REDIS_URL") else 1
uvicorn.run("cutsmith.web.app:app", host=args.host, port=args.port, log_level="warning", workers=workers,
            proxy_headers=True, forwarded_allow_ips="*")
