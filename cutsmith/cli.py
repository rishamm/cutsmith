"""Cutsmith command line.

  cutsmith analyze in.mp4
  cutsmith edit in.mp4 "make a moody vertical reel, cut the pauses" -o out.mp4 [--variants 3] [--offline]
  cutsmith render in.mp4 plan.json -o out.mp4
  cutsmith preset save "My Brand Look" plan.json      # save a plan's style as a preset
  cutsmith preset list
  cutsmith lut plan.json grade.cube                   # export the grade for Premiere/Resolve

Bring your own model or agent:
  cutsmith edit in.mp4 "..." --planner ollama:qwen3:14b       # free local model
  cutsmith edit in.mp4 "..." --planner my_agent.py:MyPlanner  # your Python class
  cutsmith edit in.mp4 "..." --planner "cmd:node agent.js"    # any language
  cutsmith planners | cutsmith schema

Data flywheel and evals:
  cutsmith feedback accept|reject|edited [--plan fixed.json] [--edit ID] [--variant N]
  cutsmith dataset -o train.jsonl
  cutsmith eval --planner rules --planner claude:claude-sonnet-5-5
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from .analyze import analyze
from .looks import resolve_look, write_cube
from .plan import EditPlan
import time

from . import datalog
from .plugins import load_planner, planner_name, request_payload
from .render import render
from .validate import PlanRejected, validate_plan

PRESET_DIR = Path(os.environ.get("CUTSMITH_HOME", Path.home() / ".cutsmith")) / "presets"
# A preset stores the reusable *style* of a plan, not content-specific cuts.
PRESET_FIELDS = ("look", "reframe", "silence_removal", "speed", "transitions", "audio")


def load_presets() -> dict:
    if not PRESET_DIR.exists():
        return {}
    return {p.stem.replace("_", " "): json.loads(p.read_text()) for p in sorted(PRESET_DIR.glob("*.json"))}


def save_preset(name: str, plan: EditPlan) -> Path:
    PRESET_DIR.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in plan.model_dump().items() if k in PRESET_FIELDS}
    path = PRESET_DIR / (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + ".json")
    path.write_text(json.dumps(data, indent=2))
    return path


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "edit"


def cmd_edit(args):
    src = Path(args.input)
    edit_id = datalog.new_edit_id()
    t0 = time.time()
    print(f"Analyzing {src.name} ...")
    report = analyze(src)
    print(f"  {report['duration']:.1f}s {report['width']}x{report['height']} | "
          f"{len(report['scenes'])} scene cuts | silence {report.get('silence_total_sec', 0)}s | "
          f"luma {report['color'].get('luma')}")
    t_analyze = time.time() - t0

    planner = load_planner("rules" if args.offline else args.planner)
    name = planner_name(planner)
    print(f"Planning with {name} ...")
    plans, warnings, renders, error = [], [], [], None
    t1 = time.time()
    try:
        raw = planner.plan(args.prompt, report, args.variants, load_presets())
        for p in raw:
            try:
                fixed, warns = validate_plan(p, report)
            except PlanRejected as exc:
                print(f"  ! plan '{p.title}' rejected: {exc}")
                warnings.append([f"rejected: {exc}"])
                continue
            plans.append(fixed)
            warnings.append(warns)
            for w in warns:
                print(f"  ~ fixed: {w}")
        if not plans:
            raise PlanRejected("The planner returned no usable plan")
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    t_plan = time.time() - t1

    t2 = time.time()
    out = Path(args.output)
    if not error:
        for i, plan in enumerate(plans):
            target = out if len(plans) == 1 else out.with_name(f"{out.stem}-{i + 1}-{_slug(plan.title)}{out.suffix}")
            target.with_suffix(".plan.json").write_text(plan.model_dump_json(indent=2))
            print(f"\n[{i + 1}/{len(plans)}] {plan.title}\n  {plan.rationale}")
            try:
                summary = render(plan, src, target, report, preview=args.preview,
                                 keep_lut=target.with_suffix(".cube"))
            except Exception as exc:
                error = f"render: {exc}"
                break
            renders.append({"file": str(target), **summary})
            print(f"  -> {target}  { {k: v for k, v in summary.items() if k != 'timeline'} }")

    usage = getattr(planner, "last_usage", {}) or {}
    datalog.log_edit(edit_id, prompt=args.prompt, analysis=report, planner=name, plans=plans,
                     warnings=warnings, renders=renders, usage=usage, error=error,
                     seconds={"analyze": round(t_analyze, 2), "plan": round(t_plan, 2),
                              "render": round(time.time() - t2, 2)})
    if usage.get("cost_usd") is not None:
        print(f"\nPlanner cost: ${usage['cost_usd']}  ({usage.get('input_tokens')} in / {usage.get('output_tokens')} out tokens)")
    if error:
        raise SystemExit(f"Edit failed: {error}")
    if datalog.enabled():
        print(f"\nEdit {edit_id} logged. Rate it: cutsmith feedback accept | reject | edited --plan <fixed.plan.json>")


def cmd_feedback(args):
    edit_id = args.edit or datalog.last_edit_id()
    if not edit_id:
        raise SystemExit("No edits logged yet.")
    final = EditPlan.model_validate_json(Path(args.plan).read_text()) if args.plan else None
    if args.verdict == "edited" and not final:
        raise SystemExit("'edited' needs --plan with your corrected plan JSON")
    verdict = {"accept": "accepted", "reject": "rejected"}.get(args.verdict, args.verdict)
    datalog.log_feedback(edit_id, verdict, args.variant, final, args.note or "")
    print(f"Feedback '{verdict}' saved for edit {edit_id}")


def cmd_dataset(args):
    examples, stats = datalog.build_dataset()
    Path(args.output).write_text("".join(json.dumps(e) + "\n" for e in examples))
    print(f"Wrote {len(examples)} examples to {args.output}  {stats}")


def cmd_eval(args):
    from .evals import print_report, run_eval
    reports = [run_eval(spec, only=args.case) for spec in (args.planner or ["auto"])]
    for r in reports:
        print_report(r, verbose=not args.quiet)
    if args.save:
        Path(args.save).write_text(json.dumps(reports, indent=1, default=str))
        print(f"Saved results to {args.save}")


def cmd_schema(args):
    if args.what == "plan":
        print(json.dumps(EditPlan.model_json_schema(), indent=1))
    else:
        example = request_payload("Turn this into a moody TikTok", {"duration": 42.0, "...": "analysis"}, 1, {})
        example["plan_schema"] = "<EditPlan JSON schema: see `cutsmith schema plan`>"
        print("Request (stdin for cmd:, POST body for http):")
        print(json.dumps(example, indent=1))
        print('\nResponse: {"plans": [EditPlan, ...]}  (a bare list or a single plan also works)')


def cmd_planners(args):
    from . import plugins
    print(plugins.__doc__.split("Choose one with")[1].split("External planners")[0].strip())


def cmd_render(args):
    src = Path(args.input)
    plan = EditPlan.model_validate_json(Path(args.plan).read_text())
    summary = render(plan, src, Path(args.output), analyze(src), preview=args.preview)
    print({k: v for k, v in summary.items() if k != "timeline"})


def cmd_preset(args):
    if args.action == "list":
        for name, data in load_presets().items():
            print(f"- {name}: look={data['look']['base_look']} aspect={data['reframe']['aspect']}")
    else:
        plan = EditPlan.model_validate_json(Path(args.plan).read_text())
        print(f"Saved preset to {save_preset(args.name, plan)}")


def cmd_lut(args):
    plan = EditPlan.model_validate_json(Path(args.plan).read_text())
    print(write_cube(Path(args.output), resolve_look(plan.look), title=plan.title))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cutsmith", description="Prompt-driven video editor (prototype)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze"); a.add_argument("input")
    a.set_defaults(func=lambda x: print(json.dumps(analyze(Path(x.input)), indent=2)))

    e = sub.add_parser("edit"); e.add_argument("input"); e.add_argument("prompt")
    e.add_argument("-o", "--output", default="out.mp4"); e.add_argument("--variants", type=int, default=1)
    e.add_argument("--offline", action="store_true", help="Same as --planner rules")
    e.add_argument("--planner", help="Planner spec (see `cutsmith planners`); default $CUTSMITH_PLANNER or auto")
    e.add_argument("--preview", action="store_true", help="Fast 540p render"); e.set_defaults(func=cmd_edit)

    r = sub.add_parser("render"); r.add_argument("input"); r.add_argument("plan")
    r.add_argument("-o", "--output", default="out.mp4"); r.add_argument("--preview", action="store_true")
    r.set_defaults(func=cmd_render)

    p = sub.add_parser("preset"); p.add_argument("action", choices=["save", "list"])
    p.add_argument("name", nargs="?"); p.add_argument("plan", nargs="?"); p.set_defaults(func=cmd_preset)

    l = sub.add_parser("lut"); l.add_argument("plan"); l.add_argument("output"); l.set_defaults(func=cmd_lut)

    fb = sub.add_parser("feedback", help="Rate the last (or a given) edit")
    fb.add_argument("verdict", choices=["accept", "reject", "edited"])
    fb.add_argument("--plan", help="Your corrected plan JSON (for 'edited')")
    fb.add_argument("--edit", help="Edit ID (default: the most recent)")
    fb.add_argument("--variant", type=int, default=1); fb.add_argument("--note")
    fb.set_defaults(func=cmd_feedback)

    ds = sub.add_parser("dataset", help="Export logged edits + feedback as training data")
    ds.add_argument("-o", "--output", default="train.jsonl"); ds.set_defaults(func=cmd_dataset)

    ev = sub.add_parser("eval", help="Score planners on the eval set")
    ev.add_argument("--planner", action="append", help="Repeat to compare several planners")
    ev.add_argument("--case", action="append", help="Only run these case IDs")
    ev.add_argument("--save", help="Write full results JSON here")
    ev.add_argument("-q", "--quiet", action="store_true"); ev.set_defaults(func=cmd_eval)

    sc = sub.add_parser("schema", help="Print the plan schema or the planner protocol")
    sc.add_argument("what", nargs="?", choices=["plan", "protocol"], default="protocol")
    sc.set_defaults(func=cmd_schema)

    pl = sub.add_parser("planners", help="List planner specs"); pl.set_defaults(func=cmd_planners)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
