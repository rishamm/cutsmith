import argparse

import uvicorn

ap = argparse.ArgumentParser(prog="python -m cutsmith.web")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8000)
args = ap.parse_args()
print(f"Cutsmith is running: open http://{args.host}:{args.port}")
uvicorn.run("cutsmith.web.app:app", host=args.host, port=args.port, log_level="warning")
