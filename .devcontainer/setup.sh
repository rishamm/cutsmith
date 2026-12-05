#!/usr/bin/env bash
# Codespaces setup. Retries network steps and never fails the container build:
# a slow mirror shouldn't drop you into a recovery container.
cd "$(dirname "$0")/.." || exit 0

try() {  # try <attempts> <command...>
  local n=$1; shift
  for i in $(seq 1 "$n"); do
    "$@" && return 0
    echo "Attempt $i of $n failed: $*"; sleep $((i * 10))
  done
  return 1
}

if [ "$1" != "pip-only" ] && ! command -v ffmpeg >/dev/null; then
  try 3 bash -c "sudo apt-get update && sudo apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core" \
    || echo "WARNING: ffmpeg could not be installed. Run: bash .devcontainer/setup.sh"
fi

PIP="python -m pip install --retries 10 --timeout 60 --disable-pip-version-check"
try 3 $PIP -r requirements.txt \
  || echo "WARNING: Python packages could not be installed. Run: bash .devcontainer/setup.sh pip-only"
$PIP pytest httpx >/dev/null 2>&1 || true   # test tools only, optional
exit 0
