"""Pluggable planners: bring any model or agent.

A planner is anything with:
    plan(prompt: str, analysis: dict, variants: int, presets: dict) -> list[EditPlan]
and optionally a `last_usage` dict (tokens, cost) for logging.

Choose one with --planner SPEC or the CUTSMITH_PLANNER environment variable:

    auto                      Claude if credentials work, else rules (default)
    rules                     offline keyword planner (free)
    claude[:MODEL]            Claude API, e.g. claude:claude-sonnet-5-5 (paid)
    ollama:MODEL[@HOST]       local open model via Ollama, e.g. ollama:qwen3:14b (free)
    path/to/file.py:Class     your own Python planner class
    package.module:Class      the same, from an installed module
    cmd:COMMAND               any program, any language: JSON request on stdin, plans on stdout
    http(s)://URL             a web service: JSON request POSTed, plans in the response
    route:SIMPLE|CREATIVE     send simple briefs to one planner, creative ones to another,
                              e.g. route:rules|claude  or  route:ollama:qwen3:14b|claude

External planners (cmd:, http) speak the protocol below. `cutsmith schema` prints it.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import urllib.request
from pathlib import Path

from .plan import EditPlan, PlanSet

PROTOCOL = "cutsmith.planner/v1"


def request_payload(prompt: str, analysis: dict, variants: int, presets: dict) -> dict:
    return {"protocol": PROTOCOL, "prompt": prompt, "analysis": analysis, "variants": variants,
            "presets": presets, "plan_schema": EditPlan.model_json_schema()}


def parse_plans(data) -> list[EditPlan]:
    """Accept {"plans": [...]}, a bare list, or a single plan object."""
    if isinstance(data, str):
        data = json.loads(data)
    if isinstance(data, dict) and "plans" in data:
        data = data["plans"]
    if isinstance(data, dict):
        data = [data]
    return PlanSet.model_validate({"plans": data}).plans


class CommandPlanner:
    """Runs a program per request. Works with agents in any language."""

    def __init__(self, command: str, timeout: float = 300):
        self.command, self.timeout = command, timeout
        self.name = f"cmd:{command}"

    def plan(self, prompt, analysis, variants=1, presets=None):
        payload = json.dumps(request_payload(prompt, analysis, variants, presets or {}))
        res = subprocess.run(shlex.split(self.command), input=payload, capture_output=True,
                             text=True, timeout=self.timeout)
        if res.returncode != 0:
            raise RuntimeError(f"Planner command failed ({res.returncode}): {res.stderr.strip()[-800:]}")
        return parse_plans(res.stdout)


class HttpPlanner:
    """POSTs the request to a web service (your hosted agent, a serverless function...)."""

    def __init__(self, url: str, timeout: float = 300):
        self.url, self.timeout = url, timeout
        self.name = url
        self.token = os.environ.get("CUTSMITH_PLANNER_TOKEN")

    def plan(self, prompt, analysis, variants=1, presets=None):
        body = json.dumps(request_payload(prompt, analysis, variants, presets or {})).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return parse_plans(resp.read().decode())


class OllamaPlanner:
    """Free local open models through Ollama (https://ollama.com).
    The JSON schema is passed as `format`, so the model can only answer with valid plans."""

    def __init__(self, model: str, host: str | None = None, timeout: float = 600):
        self.model = model
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host
        self.timeout = timeout
        self.name = f"ollama:{model}"
        self.last_usage: dict = {}

    def plan(self, prompt, analysis, variants=1, presets=None):
        from .planner import SYSTEM_PROMPT, _brief
        body = {
            "model": self.model, "stream": False, "format": PlanSet.model_json_schema(),
            "options": {"temperature": 0.7},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": _brief(prompt, analysis, variants, presets or {})}],
        }
        req = urllib.request.Request(f"{self.host}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
        except OSError as exc:
            raise RuntimeError(f"Can't reach Ollama at {self.host} ({exc}). Is `ollama serve` running "
                               f"and `ollama pull {self.model}` done?") from exc
        self.last_usage = {"model": self.model, "input_tokens": data.get("prompt_eval_count"),
                           "output_tokens": data.get("eval_count"), "cost_usd": 0.0}
        return parse_plans(data["message"]["content"])


CREATIVE_HINTS = re.compile(
    r"cinematic|story|mood|creative|vibe|feel|emotion|surprise|direction|versions?|variants?|"
    r"make it (?:pop|better|interesting)|style|aesthetic|arc|like a (?:movie|film|trailer)")


def is_creative(prompt: str, variants: int = 1) -> bool:
    """Rough brief classifier: concrete instructions vs. open creative asks."""
    return variants > 1 or bool(CREATIVE_HINTS.search(prompt.lower())) or len(prompt.split()) > 40


class RouterPlanner:
    """Model routing: cheap planner for simple briefs, strong planner for creative ones."""

    def __init__(self, simple, creative):
        self.simple, self.creative = simple, creative
        self.name = f"route:{planner_name(simple)}|{planner_name(creative)}"
        self.last_usage: dict = {}

    def plan(self, prompt, analysis, variants=1, presets=None):
        chosen = self.creative if is_creative(prompt, variants) else self.simple
        plans = chosen.plan(prompt, analysis, variants, presets)
        self.last_usage = {**getattr(chosen, "last_usage", {}), "routed_to": planner_name(chosen)}
        return plans


def _load_python(spec: str):
    target, _, cls = spec.rpartition(":")
    if target.endswith(".py"):
        path = Path(target).resolve()
        mod_spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(module)
    else:
        module = importlib.import_module(target)
    obj = getattr(module, cls)
    planner = obj() if isinstance(obj, type) else obj
    if not callable(getattr(planner, "plan", None)):
        raise TypeError(f"{spec} has no plan(prompt, analysis, variants, presets) method")
    return planner


def planner_name(planner) -> str:
    return getattr(planner, "name", None) or type(planner).__name__


def load_planner(spec: str | None = None):
    from .planner import ClaudePlanner, MODEL, RulePlanner
    spec = (spec or os.environ.get("CUTSMITH_PLANNER") or "auto").strip()

    if spec == "auto":
        try:
            p = ClaudePlanner()
            p.client.models.retrieve(p.model)       # cheap credential check, no tokens used
            p.name = f"claude:{p.model}"
            return p
        except Exception as exc:
            why = "no API key set (ANTHROPIC_API_KEY)" if not os.environ.get("ANTHROPIC_API_KEY") else type(exc).__name__
            print(f"[cutsmith] Claude not available: {why}. Using the free rules planner.")
            spec = "rules"
    if spec == "rules":
        p = RulePlanner(); p.name = "rules"; return p
    if spec == "claude" or spec.startswith("claude:"):
        model = spec.partition(":")[2] or MODEL
        p = ClaudePlanner(model=model); p.name = f"claude:{model}"; return p
    if spec.startswith("ollama:"):
        model, _, host = spec[len("ollama:"):].partition("@")
        return OllamaPlanner(model, host or None)
    if spec.startswith("cmd:"):
        return CommandPlanner(spec[4:])
    if spec.startswith(("http://", "https://")):
        return HttpPlanner(spec)
    if spec.startswith("route:"):
        simple, sep, creative = spec[len("route:"):].partition("|")
        if not sep:
            raise ValueError("route needs two planners: route:SIMPLE|CREATIVE")
        return RouterPlanner(load_planner(simple), load_planner(creative))
    if ":" in spec:
        return _load_python(spec)
    raise ValueError(f"Unknown planner spec: {spec!r}. See `cutsmith planners`.")
