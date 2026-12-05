import argparse
import os

import uvicorn

ap = argparse.ArgumentParser(prog="python -m cutsmith.web")
ap.add_argument("--host", default=os.environ.get("CUTSMITH_HOST", "127.0.0.1"))
ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
args = ap.parse_args()
if args.host not in ("127.0.0.1", "localhost") and not os.environ.get("CUTSMITH_PASSWORD"):
    print("WARNING: listening on a public address with no CUTSMITH_PASSWORD set; anyone who can reach "
          "this server can use it (and your planner credits).")
shown = "localhost" if args.host in ("0.0.0.0", "127.0.0.1") else args.host
print(f"Cutsmith is running: open http://{shown}:{args.port}")
uvicorn.run("cutsmith.web.app:app", host=args.host, port=args.port, log_level="warning")
