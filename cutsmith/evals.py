"""Eval harness: score any planner on a fixed set of real-world briefs.

Run before changing a model, prompt or planner, and compare the numbers:
    cutsmith eval --planner rules --planner claude:claude-sonnet-5-5
Checks run on the plan (no rendering), so a full run is fast and cheap.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .looks import resolve_look
from .plan import EditPlan
from .plugins import load_planner, planner_name
from .validate import PlanRejected, validate_plan

CASES = Path(__file__).resolve().parent.parent / "evals" / "cases.json"


def derived(plan: EditPlan, plans: list[EditPlan], analysis: dict, valid: bool) -> dict:
    """Plan fields plus computed facts the checks can refer to."""
    d = plan.model_dump()
    d["resolved_look"] = resolve_look(plan.look).model_dump()
    beats = sorted(plan.color_script, key=lambda b: b.start)
    d["n_color_beats"] = len(beats)
    if beats:
        d["first_beat_temperature"] = resolve_look(beats[0].look).temperature
        d["last_beat_temperature"] = resolve_look(beats[-1].look).temperature
    d["n_plans"] = len(plans)
    d["distinct_looks"] = len({json.dumps(resolve_look(p.look).model_dump(), sort_keys=True) for p in plans})
    src = sum(s.end - s.start for s in plan.keep_segments) or analysis.get("duration", 0)
    out = src / max(plan.speed, 0.01)
    if plan.max_duration:
        out = min(out, plan.max_duration)
    d["planned_output_sec"] = round(out, 2)
    d["valid"] = valid
    return d


def _get(d, path: str):
    cur = d
    for part in path.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


def check(d: dict, chk) -> bool:
    if chk[0] == "any":
        return any(check(d, c) for c in chk[1])
    path, op, want = chk
    try:
        got = _get(d, path)
    except (KeyError, IndexError, ValueError, TypeError):
        return False
    try:
        return {
            "eq": lambda: got == want, "ne": lambda: got != want, "in": lambda: got in want,
            "lt": lambda: got < want, "lte": lambda: got <= want, "gt": lambda: got > want,
            "gte": lambda: got >= want, "between": lambda: want[0] <= got <= want[1],
            "approx": lambda: abs(got - want) <= max(0.05 * abs(want), 0.5),
            "icontains": lambda: str(want).lower() in str(got).lower(),
        }[op]()
    except TypeError:
        return False


def run_eval(spec: str, cases_path: Path = CASES, only: list[str] | None = None) -> dict:
    data = json.loads(Path(cases_path).read_text())
    planner = load_planner(spec)
    name = planner_name(planner)
    results, cost = [], 0.0
    for case in data["cases"]:
        if only and case["id"] not in only:
            continue
        analysis = data["footage"][case["footage"]]
        t0 = time.time()
        rec = {"id": case["id"], "prompt": case["prompt"], "checks": [], "warnings": [], "error": None}
        try:
            plans = planner.plan(case["prompt"], analysis, case.get("variants", 1), {})
            fixed, valid = [], True
            for p in plans:
                try:
                    q, w = validate_plan(p, analysis)
                    fixed.append(q)
                    rec["warnings"] += w
                except PlanRejected as exc:
                    valid = False
                    rec["warnings"].append(f"rejected: {exc}")
                    fixed.append(p)
            d = derived(fixed[0], fixed, analysis, valid)
            rec["checks"] = [(chk, check(d, chk)) for chk in case["checks"]]
            cost += getattr(planner, "last_usage", {}).get("cost_usd") or 0.0
        except Exception as exc:  # a crash counts as failing every check
            rec["error"] = f"{type(exc).__name__}: {exc}"
            rec["checks"] = [(chk, False) for chk in case["checks"]]
        rec["seconds"] = round(time.time() - t0, 2)
        rec["passed"] = all(ok for _, ok in rec["checks"])
        results.append(rec)

    n = len(results)
    n_checks = sum(len(r["checks"]) for r in results)
    summary = {
        "planner": name, "cases": n,
        "case_pass_rate": round(sum(r["passed"] for r in results) / max(n, 1), 3),
        "check_pass_rate": round(sum(ok for r in results for _, ok in r["checks"]) / max(n_checks, 1), 3),
        "errors": sum(1 for r in results if r["error"]),
        "avg_validator_fixes": round(sum(len(r["warnings"]) for r in results) / max(n, 1), 2),
        "avg_seconds": round(sum(r["seconds"] for r in results) / max(n, 1), 2),
        "total_cost_usd": round(cost, 4),
    }
    return {"summary": summary, "results": results}


def print_report(report: dict, verbose: bool = True):
    s = report["summary"]
    if verbose:
        print(f"\n== {s['planner']} ==")
        for r in report["results"]:
            mark = "PASS" if r["passed"] else "FAIL"
            failed = [c for c, ok in r["checks"] if not ok]
            extra = f"  error: {r['error']}" if r["error"] else (f"  failed: {failed}" if failed else "")
            print(f"  {mark}  {r['id']:<18}{extra}")
    print(f"  -> cases {s['case_pass_rate']:.0%} | checks {s['check_pass_rate']:.0%} | errors {s['errors']} | "
          f"fixes/case {s['avg_validator_fixes']} | {s['avg_seconds']}s/case | ${s['total_cost_usd']}")
