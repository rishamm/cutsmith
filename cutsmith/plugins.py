"""Pluggable planners: bring any model or agent.

A planner is anything with:
    plan(prompt: str, analysis: dict, variants: int, presets: dict) -> list[EditPlan]
and optionally a `last_usage` dict (tokens, cost) for logging.

Choose one with --planner SPEC or the CUTSMITH_PLANNER environment variable:

    auto                      Claude if credentials work, else Gemini if GEMINI_API_KEY is set, else rules
    rules                     offline keyword planner (free)
    claude[:MODEL]            Claude API, e.g. claude:claude-sonnet-5-5 (paid)
    gemini[:MODEL]            Google Gemini API with a Google AI Studio key (free tier available)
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
import urllib.error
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


def ollama_models(host: str | None = None, timeout: float = 0.5) -> list[str]:
    """Models installed in a local Ollama, or [] if Ollama isn't running."""
    host = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
    if not host.startswith("http"):
        host = "http://" + host
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as resp:
            return sorted(m["name"] for m in json.loads(resp.read().decode()).get("models", []))
    except Exception:
        return []


class OllamaPlanner:
    """Free local open models through Ollama (https://ollama.com).
    The JSON schema is passed as `format`, so the model can only answer with valid plans."""

    def __init__(self, model: str, host: str | None = None, timeout: float = 1200):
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
            "model": self.model, "stream": True, "format": PlanSet.model_json_schema(),
            # Thinking models (qwen3, deepseek-r1...) otherwise write long hidden reasoning first,
            # which takes many minutes on a CPU. The schema keeps the answer on track without it.
            "think": False, "keep_alive": "30m",
            "options": {"temperature": 0.6, "num_predict": 3000},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": _brief(prompt, analysis, variants, presets or {})}],
        }
        try:
            text, done = self._stream(body)
        except RuntimeError as exc:
            if "think" not in str(exc).lower():
                raise
            body.pop("think")          # older Ollama, or a model that can't switch thinking off
            text, done = self._stream(body)
        self.last_usage = {"model": self.model, "input_tokens": done.get("prompt_eval_count"),
                           "output_tokens": done.get("eval_count"), "cost_usd": 0.0}
        return parse_plans(text)

    def _stream(self, body):
        """POST /api/chat with streaming, reporting progress so slow CPUs don't look frozen."""
        import time
        req = urllib.request.Request(f"{self.host}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        report = getattr(self, "progress", None) or (lambda msg: None)
        report(f"Loading {self.model} (first run after a restart can take a minute)")
        parts, done, n, t0, last = [], {}, 0, time.time(), 0.0
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for line in resp:
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise RuntimeError(f"Ollama error: {chunk['error']}")
                    msg = chunk.get("message", {})
                    parts.append(msg.get("content", ""))
                    if msg.get("content") or msg.get("thinking"):
                        n += 1
                    now = time.time()
                    if now - last > 1:
                        last = now
                        if n == 0:
                            report(f"{self.model} is reading the brief ({now - t0:.0f}s)")
                        else:
                            report(f"{self.model} is writing the plan: {n} tokens, {now - t0:.0f}s "
                                   f"(about {n / max(now - t0, 1e-3):.1f} tokens/s; a plan is ~300 to 800)")
                    if chunk.get("done"):
                        done = chunk
                        break
        except urllib.error.HTTPError as exc:
            if exc.code == 404:   # Ollama is running but this model isn't downloaded
                have = ollama_models(self.host)
                hint = f" Installed: {', '.join(have)}." if have else " No models are installed yet."
                raise RuntimeError(f"The Ollama model '{self.model}' isn't downloaded. Run: ollama pull {self.model}"
                                   f" (or pick an installed model).{hint}") from exc
            detail = exc.read().decode(errors="replace")[:300]
            if re.search(r"terminated|killed|out of memory|signal|exit status", detail, re.I):
                raise RuntimeError(
                    f"Ollama's model process stopped while planning ({detail}). This usually means the computer "
                    f"ran out of memory. Try a smaller model (ollama pull qwen3:1.7b), a machine with more RAM, "
                    f"or the Gemini planner (free key from aistudio.google.com). "
                    f"Check `free -h` and the Ollama log for details.") from exc
            raise RuntimeError(f"Ollama error {exc.code}: {detail}") from exc
        except TimeoutError as exc:
            raise RuntimeError(f"Ollama took longer than {self.timeout / 60:.0f} minutes. On a computer without a "
                               "graphics card, use a smaller model (e.g. qwen3:1.7b) or the Gemini planner.") from exc
        except OSError as exc:
            raise RuntimeError(f"Can't reach Ollama at {self.host} ({exc}). Is `ollama serve` running "
                               f"and `ollama pull {self.model}` done?") from exc
        return "".join(parts), done


def gemini_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


_GEMINI_MODEL: dict[str, str] = {}      # endpoint -> picked model, so the model list is fetched once


def _gemini_thinking(model: str) -> dict | None:
    """Turn reasoning down: an edit plan doesn't need it, and it's most of the wait."""
    if re.search(r"gemini-2\.5-flash", model):
        return {"thinkingBudget": 0}
    if re.search(r"gemini-[3-9]", model):
        return {"thinkingLevel": "low"}
    return None


class GeminiPlanner:
    """Google Gemini through the Gemini API, with a key from Google AI Studio (aistudio.google.com).
    The free tier has rate limits but no cost. Set GEMINI_API_KEY (or GOOGLE_API_KEY).
    With no model given, the newest available "flash" model is picked automatically."""

    FALLBACK_MODEL = "gemini-2.5-flash"

    def __init__(self, model: str | None = None, key: str | None = None, timeout: float = 240):
        self.key = key or gemini_key()
        if not self.key:
            raise RuntimeError("No Gemini key: create one at aistudio.google.com and set GEMINI_API_KEY")
        self.base = (os.environ.get("CUTSMITH_GEMINI_URL") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        self.timeout = timeout
        if not model:
            if self.base not in _GEMINI_MODEL:
                _GEMINI_MODEL[self.base] = self._pick_model()
            model = _GEMINI_MODEL[self.base]
        self.model = model
        self.name = f"gemini:{self.model}"
        self.supports_current = True
        self.last_usage: dict = {}

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"{self.base}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "x-goog-api-key": self.key})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            try:
                detail = json.loads(detail)["error"]["message"]
            except Exception:
                detail = detail[:300]
            if exc.code == 429:
                raise RuntimeError("Gemini free-tier limit reached. Wait a minute (or until tomorrow for the "
                                   f"daily limit) and try again. ({detail})") from exc
            if exc.code in (400, 401, 403) and "key" in detail.lower():
                raise RuntimeError(f"Gemini rejected the API key: {detail}") from exc
            raise GeminiHTTPError(exc.code, detail) from exc
        except OSError as exc:
            raise RuntimeError(f"Can't reach the Gemini API ({exc})") from exc

    def _pick_model(self) -> str:
        """Newest stable 'flash' model that can generate content (flash has the most generous free tier)."""
        try:
            models = self._call("GET", "models?pageSize=200").get("models", [])
        except Exception:
            return self.FALLBACK_MODEL
        def version(name):
            m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
            return float(m.group(1)) if m else 0.0
        names = [m["name"].split("/")[-1] for m in models
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = [n for n in names if re.fullmatch(r"gemini-[\d.]+-flash", n)] or \
                [n for n in names if "flash" in n and not re.search(r"lite|image|tts|live|audio|thinking", n)]
        return max(flash, key=version) if flash else self.FALLBACK_MODEL

    def plan(self, prompt, analysis, variants=1, presets=None, current=None):
        from .planner import SYSTEM_PROMPT, _brief
        schema = PlanSet.model_json_schema()
        if current is not None:
            # A revision: a short brief (the current plan + the essentials of the footage) is much faster
            # than re-sending the whole analysis and planning from scratch.
            facts = {k: analysis.get(k) for k in ("duration", "width", "height", "has_audio", "loudness_lufs",
                                                  "silence_total_sec", "color", "uploaded_files", "clips") if k in analysis}
            facts["has_transcript"] = bool((analysis.get("transcript") or {}).get("words"))
            brief = (f"REVISION REQUEST:\n{prompt}\n\nCURRENT PLAN (JSON):\n{current.model_dump_json()}\n\n"
                     f"FOOTAGE: {json.dumps(facts)}\n\n"
                     f"Return exactly {variants} plan(s): the current plan with ONLY the requested change applied. "
                     "Copy every other field unchanged.")
        else:
            brief = _brief(prompt, analysis, variants, presets or {})
        gen = {"temperature": 0.2 if current is not None else 0.7, "responseMimeType": "application/json",
               "responseJsonSchema": schema}
        thinking = _gemini_thinking(self.model)
        if thinking:
            gen["thinkingConfig"] = thinking
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": brief}]}],
            "generationConfig": gen,
        }
        path = f"models/{self.model}:generateContent"
        data = None
        try:
            data = self._call("POST", path, body)
        except GeminiHTTPError as exc:
            if exc.code != 400:
                raise RuntimeError(f"Gemini error {exc.code}: {exc.detail}") from exc
            if "thinking" in exc.detail.lower() and gen.pop("thinkingConfig", None) is not None:
                try:                                          # this model doesn't take the thinking setting
                    data = self._call("POST", path, body)
                except GeminiHTTPError as exc2:
                    if exc2.code != 400:
                        raise RuntimeError(f"Gemini error {exc2.code}: {exc2.detail}") from exc2
        if data is None:
            # Older models/APIs reject a full JSON schema: describe it in the prompt instead.
            gen.pop("responseJsonSchema", None)
            body["contents"][0]["parts"][0]["text"] = (
                f"{brief}\n\nAnswer with JSON only, matching this JSON schema:\n{json.dumps(schema)}")
            try:
                data = self._call("POST", path, body)
            except GeminiHTTPError as exc2:
                raise RuntimeError(f"Gemini error {exc2.code}: {exc2.detail}") from exc2
        u = data.get("usageMetadata", {})
        self.last_usage = {"model": data.get("modelVersion", self.model), "input_tokens": u.get("promptTokenCount"),
                           "output_tokens": u.get("candidatesTokenCount"), "cost_usd": 0.0}
        cands = data.get("candidates") or []
        if not cands:
            raise RuntimeError(f"Gemini returned no answer ({data.get('promptFeedback', {}).get('blockReason', 'unknown reason')})")
        text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []) if not p.get("thought"))
        if not text.strip():
            raise RuntimeError(f"Gemini returned an empty answer (finish reason: {cands[0].get('finishReason')})")
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        return parse_plans(text)


class GeminiHTTPError(Exception):
    def __init__(self, code: int, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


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
            if gemini_key():
                print(f"[cutsmith] Claude not available: {why}. Using Gemini (GEMINI_API_KEY).")
                spec = "gemini"
            else:
                print(f"[cutsmith] Claude not available: {why}. Using the free rules planner.")
                spec = "rules"
    if spec == "rules":
        p = RulePlanner(); p.name = "rules"; return p
    if spec == "claude" or spec.startswith("claude:"):
        model = spec.partition(":")[2] or MODEL
        p = ClaudePlanner(model=model); p.name = f"claude:{model}"; return p
    if spec == "gemini" or spec.startswith("gemini:"):
        return GeminiPlanner(spec.partition(":")[2] or None)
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
