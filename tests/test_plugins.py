import json
import sys

import pytest

from cutsmith import datalog
from cutsmith.evals import check, run_eval
from cutsmith.plan import ColorBeat, EditPlan, Look, Segment, TextOverlay
from cutsmith.plugins import RouterPlanner, is_creative, load_planner, parse_plans
from cutsmith.validate import PlanRejected, validate_plan

A = {"duration": 30.0, "width": 1920, "height": 1080, "has_audio": True, "scenes": [], "color": {}}


def test_validator_repairs_common_mistakes():
    bad = EditPlan(title="t", rationale="r", speed=9,
                   keep_segments=[Segment(start=12, end=4), Segment(start=40, end=50)],
                   look=Look(saturation=5, exposure=-9),
                   color_script=[ColorBeat(start=3, mood="x", look=Look())],
                   text_overlays=[TextOverlay(text="hi", start=5, end=1), TextOverlay(text=" ", start=0, end=1)])
    fixed, warns = validate_plan(bad, A)
    assert fixed.speed == 2.0 and fixed.look.saturation == 1.6 and fixed.look.exposure == -2
    assert [(s.start, s.end) for s in fixed.keep_segments] == [(4, 12)]
    assert fixed.color_script[0].start == 0 and fixed.text_overlays[0].end == 8
    assert len(fixed.text_overlays) == 1 and len(warns) >= 7


def test_validator_rejects_unfixable_plan():
    with pytest.raises(PlanRejected):
        validate_plan(EditPlan(title="t", rationale="r", keep_segments=[Segment(start=99, end=120)]), A)


def test_good_plan_passes_untouched():
    plan = EditPlan(title="t", rationale="r", look=Look(base_look="noir"))
    fixed, warns = validate_plan(plan, A)
    assert warns == [] and fixed == plan


def test_parse_plans_accepts_three_shapes():
    one = {"title": "a", "rationale": "b"}
    assert len(parse_plans({"plans": [one, one]})) == 2
    assert len(parse_plans([one])) == 1
    assert parse_plans(json.dumps(one))[0].title == "a"


def test_load_builtin_and_python_planners(tmp_path):
    assert load_planner("rules").name == "rules"
    f = tmp_path / "mine.py"
    f.write_text("from cutsmith.plan import EditPlan\n"
                 "class P:\n    def plan(self, prompt, analysis, variants=1, presets=None):\n"
                 "        return [EditPlan(title='mine', rationale=prompt)]\n")
    assert load_planner(f"{f}:P").plan("hello", A)[0].rationale == "hello"
    with pytest.raises(ValueError):
        load_planner("nonsense")


def test_command_planner_any_language(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text("import json,sys\nreq=json.load(sys.stdin)\n"
                      "assert req['protocol']=='cutsmith.planner/v1' and 'plan_schema' in req\n"
                      "print(json.dumps({'plans':[{'title':'cmd','rationale':req['prompt'],'speed':1.5}]}))\n")
    plans = load_planner(f"cmd:{sys.executable} {script}").plan("go", A)
    assert plans[0].title == "cmd" and plans[0].speed == 1.5


def test_command_planner_reports_failures(tmp_path):
    script = tmp_path / "broken.py"
    script.write_text("import sys\nsys.stderr.write('model crashed')\nsys.exit(3)\n")
    with pytest.raises(RuntimeError, match="model crashed"):
        load_planner(f"cmd:{sys.executable} {script}").plan("go", A)


def test_router_sends_creative_briefs_to_strong_planner():
    class Tag:
        def __init__(self, n): self.name = n
        def plan(self, *a, **k): return [EditPlan(title=self.name, rationale="")]
    r = RouterPlanner(Tag("cheap"), Tag("strong"))
    assert r.plan("cut the pauses", A)[0].title == "cheap"
    assert r.plan("make it cinematic", A)[0].title == "strong"
    assert is_creative("anything", variants=3)


def test_logging_feedback_and_dataset(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    plan = EditPlan(title="ai", rationale="", look=Look(base_look="noir"))
    datalog.log_edit("e1", prompt="p", analysis=A, planner="rules", plans=[plan], warnings=[[]],
                     renders=[], usage={}, seconds={})
    datalog.log_edit("e2", prompt="q", analysis=A, planner="rules", plans=[plan], warnings=[[]],
                     renders=[], usage={}, seconds={})
    fixed = plan.model_copy(update={"speed": 1.5})
    datalog.log_feedback("e1", "edited", final_plan=fixed)
    datalog.log_feedback("e2", "rejected")
    examples, stats = datalog.build_dataset()
    assert stats == {"edits": 2, "accepted": 0, "corrected": 1, "rejected": 1, "no_feedback": 0}
    assert examples[0]["fields_user_changed"] == ["speed"] and examples[1]["label"] == "negative"


def test_logging_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTSMITH_HOME", str(tmp_path))
    monkeypatch.setenv("CUTSMITH_NO_LOG", "1")
    datalog.log_feedback("x", "accepted")
    assert datalog.read_jsonl("feedback.jsonl") == []


def test_eval_check_operators():
    d = {"a": {"b": [1, 2, 3]}, "s": "Big Launch!"}
    assert check(d, ["a.b.-1", "eq", 3]) and check(d, ["s", "icontains", "big launch"])
    assert check(d, ["any", [["a.b.0", "eq", 9], ["a.b.0", "lte", 1]]])
    assert not check(d, ["missing.path", "eq", 1])


def test_eval_runs_on_rules_planner():
    report = run_eval("rules")
    s = report["summary"]
    assert s["cases"] >= 30 and s["errors"] == 0 and 0 < s["case_pass_rate"] < 1


def _fake_gemini(behaviour):
    """A stand-in for the Gemini API. behaviour: 'ok' | 'schema400' | 'limit'."""
    import http.server
    import json as _json
    import threading
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = _json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            assert self.headers["x-goog-api-key"] == "test-key"
            self._send(200, {"models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.0-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.0-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.0-pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]})

        def do_POST(self):
            req = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, req))
            if behaviour == "limit":
                return self._send(429, {"error": {"message": "Resource has been exhausted"}})
            if behaviour == "nothinking" and "thinkingConfig" in req["generationConfig"]:
                return self._send(400, {"error": {"message": "thinking_level is not supported for this model"}})
            if behaviour == "schema400" and "responseJsonSchema" in req["generationConfig"]:
                return self._send(400, {"error": {"message": "Invalid JSON schema"}})
            plan = {"plans": [{"title": "Snowy vertical", "rationale": "cold", "reframe": {"aspect": "9:16"},
                               "text_overlays": [{"text": "WINTER", "start": 0.3, "end": 3}]}]}
            self._send(200, {"candidates": [{"content": {"parts": [{"text": "```json\n" + _json.dumps(plan) + "\n```"}]}}],
                             "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 120}})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


import pytest


@pytest.mark.parametrize("behaviour", ["ok", "schema400"])
def test_gemini_planner(monkeypatch, behaviour):
    from cutsmith.plugins import load_planner
    srv, seen = _fake_gemini(behaviour)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CUTSMITH_GEMINI_URL", f"http://127.0.0.1:{srv.server_port}")
    p = load_planner("gemini")
    assert p.model == "gemini-3.0-flash"                      # newest stable flash, not lite/pro
    plans = p.plan('add title "WINTER", vertical', {"duration": 10.0}, 1, {})
    assert plans[0].reframe.aspect == "9:16" and plans[0].text_overlays[0].text == "WINTER"
    assert seen[-1][0].endswith("/models/gemini-3.0-flash:generateContent")
    assert p.last_usage["cost_usd"] == 0.0 and p.last_usage["input_tokens"] == 900
    if behaviour == "schema400":                              # retried with the schema in the prompt
        assert len(seen) == 2 and "JSON schema" in seen[1][1]["contents"][0]["parts"][0]["text"]
    srv.shutdown()


def test_gemini_limit_message_and_auto(monkeypatch):
    from cutsmith.plugins import load_planner
    srv, _ = _fake_gemini("limit")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CUTSMITH_GEMINI_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CUTSMITH_PLANNER", raising=False)
    p = load_planner("auto")                                  # no Claude key -> Gemini
    assert p.name.startswith("gemini:")
    with pytest.raises(RuntimeError, match="free-tier limit"):
        p.plan("anything", {"duration": 5.0}, 1, {})
    srv.shutdown()


def test_ollama_missing_model_and_listing(monkeypatch):
    import http.server
    import json as _json
    import threading
    from cutsmith.plugins import OllamaPlanner, ollama_models

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = _json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(200, {"models": [{"name": "qwen3:4b"}]})

        def do_POST(self):
            req = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if req["model"] != "qwen3:4b":
                return self._send(404, {"error": f"model '{req['model']}' not found"})
            self._send(200, {"message": {"content": _json.dumps({"plans": [{"title": "t", "rationale": "r"}]})}})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{srv.server_port}"
    assert ollama_models(host) == ["qwen3:4b"]
    assert ollama_models("http://127.0.0.1:1") == []                # not running -> empty, no error
    with pytest.raises(RuntimeError, match=r"isn't downloaded.*ollama pull qwen3:14b.*Installed: qwen3:4b"):
        OllamaPlanner("qwen3:14b", host).plan("x", {"duration": 5.0})
    assert OllamaPlanner("qwen3:4b", host).plan("x", {"duration": 5.0})[0].title == "t"

    monkeypatch.setenv("OLLAMA_HOST", host)                          # the web menu lists installed models
    from fastapi.testclient import TestClient
    from cutsmith.web.app import app
    specs = [p["spec"] for p in TestClient(app).get("/api/planners").json()]
    assert "ollama:qwen3:4b" in specs and "ollama:qwen3:14b" not in specs
    srv.shutdown()


def test_ollama_streams_with_progress_and_no_thinking():
    import http.server
    import json as _json
    import threading
    from cutsmith.plugins import OllamaPlanner
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            req = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(req)
            if "think" in req and req["model"] == "old":      # an Ollama that rejects the think flag
                body = _json.dumps({"error": "think value not supported"}).encode()
                self.send_response(400); self.send_header("Content-Length", str(len(body))); self.end_headers()
                return self.wfile.write(body)
            plan = _json.dumps({"plans": [{"title": "Winter", "rationale": "r"}]})
            self.send_response(200); self.end_headers()
            for i in range(0, len(plan), 7):                   # token-ish chunks, one JSON object per line
                self.wfile.write((_json.dumps({"message": {"content": plan[i:i + 7]}, "done": False}) + "\n").encode())
            self.wfile.write((_json.dumps({"message": {"content": ""}, "done": True,
                                           "prompt_eval_count": 700, "eval_count": 40}) + "\n").encode())

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{srv.server_port}"
    p = OllamaPlanner("qwen3:4b", host)
    msgs = []
    p.progress = msgs.append
    assert p.plan("x", {"duration": 5.0})[0].title == "Winter"
    assert seen[-1]["think"] is False and seen[-1]["stream"] is True
    assert msgs and p.last_usage["output_tokens"] == 40
    old = OllamaPlanner("old", host)                            # retried without the think flag
    assert old.plan("x", {"duration": 5.0})[0].title == "Winter" and "think" not in seen[-1]
    srv.shutdown()


def test_gemini_fast_settings_and_revision(monkeypatch):
    """Reasoning turned down, model list fetched once, and revisions send a short brief."""
    from cutsmith.plan import EditPlan, TextOverlay
    from cutsmith.plugins import load_planner
    srv, seen = _fake_gemini("ok")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CUTSMITH_GEMINI_URL", f"http://127.0.0.1:{srv.server_port}/v1beta")
    p = load_planner("gemini")
    analysis = {"duration": 10.0, "width": 1920, "height": 1080, "silences": [[1, 2]] * 200, "scenes": list(range(300))}
    p.plan("make it cinematic", analysis, 1, {})
    assert seen[-1][1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    full = len(seen[-1][1]["contents"][0]["parts"][0]["text"])
    cur = EditPlan(title="a", rationale="", text_overlays=[TextOverlay(text="WINTER", start=0, end=2)])
    load_planner("gemini").plan("make the text red", analysis, 1, {}, current=cur)   # second load: no model list
    brief = seen[-1][1]["contents"][0]["parts"][0]["text"]
    assert "CURRENT PLAN" in brief and "WINTER" in brief and len(brief) < full / 2
    assert seen[-1][1]["generationConfig"]["temperature"] == 0.2
    srv.shutdown()


def test_gemini_retries_without_thinking_when_unsupported(monkeypatch):
    from cutsmith.plugins import load_planner
    srv, seen = _fake_gemini("nothinking")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CUTSMITH_GEMINI_URL", f"http://127.0.0.1:{srv.server_port}/v1beta")
    plans = load_planner("gemini").plan("vertical", {"duration": 10.0}, 1, {})
    assert plans[0].reframe.aspect == "9:16"
    assert len(seen) == 2 and "thinkingConfig" not in seen[1][1]["generationConfig"]
    assert "responseJsonSchema" in seen[1][1]["generationConfig"]
    srv.shutdown()
