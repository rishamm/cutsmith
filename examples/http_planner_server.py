"""Example: a planner as a web service (host your agent anywhere).

    python examples/http_planner_server.py          # serves on http://localhost:8765/plan
    cutsmith edit in.mp4 "..." --planner http://localhost:8765/plan

Set CUTSMITH_PLANNER_TOKEN on the client to send a Bearer token; check it here.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutsmith.planner import RulePlanner  # swap in your own model call

planner = RulePlanner()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        plans = planner.plan(req["prompt"], req["analysis"], req.get("variants", 1), req.get("presets", {}))
        for p in plans:
            p.title = "HTTP " + p.title
        body = json.dumps({"plans": [p.model_dump() for p in plans]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"Planner service on http://localhost:{port}/plan")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
