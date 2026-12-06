"""Server settings saved from the web app's Settings window (API keys, Ollama address, default planner).

Stored in CUTSMITH_HOME/settings.json (readable by the server's user only) and applied to the process
environment, so every planner picks them up. Saved values win over environment variables; removing a
saved value restores the environment variable the server was started with. Keys are never sent back
to the browser in full: the API returns them masked.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from . import datalog

# setting -> environment variable the planners read
FIELDS = {
    "gemini_api_key": "GEMINI_API_KEY",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "ollama_host": "OLLAMA_HOST",
    "default_planner": "CUTSMITH_PLANNER",
}
SECRET = {"gemini_api_key", "anthropic_api_key"}

_ORIGINAL = {env: os.environ.get(env) for env in FIELDS.values()}
_lock = threading.Lock()
_cache: tuple[float, dict] | None = None


def path() -> Path:
    return datalog.home() / "settings.json"


def load() -> dict:
    """Saved settings (cached until the file changes, so calling this per request is cheap)."""
    global _cache
    p = path()
    try:
        mtime = p.stat().st_mtime_ns
    except FileNotFoundError:
        return {}
    if _cache and _cache[0] == mtime:
        return dict(_cache[1])
    try:
        data = {k: v for k, v in json.loads(p.read_text()).items() if k in FIELDS and isinstance(v, str) and v}
    except (OSError, ValueError):
        data = {}
    _cache = (mtime, data)
    return dict(data)


def apply() -> dict:
    """Put saved settings into os.environ (or restore the originals). Returns the saved settings."""
    data = load()
    with _lock:
        for key, env in FIELDS.items():
            value = data.get(key) or _ORIGINAL.get(env)
            if value:
                os.environ[env] = value
            else:
                os.environ.pop(env, None)
        # GOOGLE_API_KEY is also read for Gemini; a saved key takes precedence over it
    return data


def save(changes: dict) -> dict:
    """Merge changes into the saved settings. An empty string or None removes a value."""
    data = load()
    for key, value in changes.items():
        if key not in FIELDS:
            continue
        value = (value or "").strip()
        if value:
            data[key] = value
        else:
            data.pop(key, None)
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o600)
    tmp.replace(p)
    apply()
    return data


def mask(value: str) -> str:
    return "••••" + value[-4:] if len(value) > 8 else "••••"


def public() -> dict:
    """What the browser may see: secrets masked, plus where each value comes from."""
    data = apply()
    out = {}
    for key, env in FIELDS.items():
        if key in data:
            source, value = "settings", data[key]
        elif _ORIGINAL.get(env) or (key == "gemini_api_key" and os.environ.get("GOOGLE_API_KEY")):
            source, value = "environment", _ORIGINAL.get(env) or os.environ.get("GOOGLE_API_KEY", "")
        else:
            source, value = None, ""
        if key in SECRET:
            out[key] = {"set": bool(value), "masked": mask(value) if value else "", "source": source}
        else:
            out[key] = {"value": value, "source": source}
    return out
