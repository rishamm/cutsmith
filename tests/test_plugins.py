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
