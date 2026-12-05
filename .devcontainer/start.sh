#!/usr/bin/env bash
# Start the web app; if setup didn't finish (network trouble), finish it first.
cd "$(dirname "$0")/.." || exit 0
if ! python -c "import fastapi, uvicorn, multipart, numpy, pydantic" 2>/dev/null || ! command -v ffmpeg >/dev/null; then
  echo "Finishing setup first (packages missing, probably a network hiccup during creation)..."
  bash .devcontainer/setup.sh
fi
python -m cutsmith.web || echo "The web app did not start. Run: bash .devcontainer/setup.sh, then: python -m cutsmith.web"
