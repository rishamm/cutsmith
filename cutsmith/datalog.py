"""Edit logging and dataset export: the data flywheel.

Every edit is appended to CUTSMITH_HOME/logs/edits.jsonl, and feedback
(accepted / rejected / the user's corrected plan) to feedback.jsonl. Together
they become training data: brief + footage features -> the plan the user
actually kept. Logs stay on this machine. Set CUTSMITH_NO_LOG=1 to turn off.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from .plan import EditPlan


def home() -> Path:
    return Path(os.environ.get("CUTSMITH_HOME", Path.home() / ".cutsmith"))


def log_dir() -> Path:
    d = home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def enabled() -> bool:
    return os.environ.get("CUTSMITH_NO_LOG", "") not in ("1", "true", "yes")


def _append(name: str, record: dict):
    if enabled():
        with open(log_dir() / name, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")


def new_edit_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def log_edit(edit_id: str, *, prompt: str, analysis: dict, planner: str, plans: list[EditPlan],
             warnings: list[list[str]], renders: list[dict], usage: dict, seconds: dict, error: str | None = None):
    _append("edits.jsonl", {
        "edit_id": edit_id, "ts": time.time(), "prompt": prompt, "planner": planner,
        "analysis": analysis, "plans": [p.model_dump() for p in plans], "validator_warnings": warnings,
        "renders": renders, "usage": usage, "seconds": seconds, "error": error,
    })


def log_feedback(edit_id: str, verdict: str, variant: int = 1, final_plan: EditPlan | None = None, note: str = ""):
    _append("feedback.jsonl", {
        "edit_id": edit_id, "ts": time.time(), "verdict": verdict, "variant": variant,
        "final_plan": final_plan.model_dump() if final_plan else None, "note": note,
    })


def read_jsonl(name: str) -> list[dict]:
    path = log_dir() / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def last_edit_id() -> str | None:
    edits = read_jsonl("edits.jsonl")
    return edits[-1]["edit_id"] if edits else None


def changed_fields(before: dict, after: dict, prefix="") -> list[str]:
    """Which plan fields the user changed (what the AI got wrong)."""
    out = []
    for key in sorted(set(before) | set(after)):
        a, b = before.get(key), after.get(key)
        if isinstance(a, dict) and isinstance(b, dict):
            out += changed_fields(a, b, f"{prefix}{key}.")
        elif a != b:
            out.append(prefix + key)
    return out


def build_dataset() -> tuple[list[dict], dict]:
    """Join edits with feedback into training examples.

    Each example: input = brief + footage analysis, target = the plan the user kept
    (their corrected plan if they edited it, else the accepted AI plan). Rejected
    plans are kept as negative examples (useful for preference training / ranking).
    """
    edits = {e["edit_id"]: e for e in read_jsonl("edits.jsonl")}
    examples, stats = [], {"edits": len(edits), "accepted": 0, "corrected": 0, "rejected": 0, "no_feedback": 0}
    seen = set()
    for fb in read_jsonl("feedback.jsonl"):
        e = edits.get(fb["edit_id"])
        if not e or not e["plans"]:
            continue
        seen.add(fb["edit_id"])
        idx = min(max(fb.get("variant", 1), 1), len(e["plans"])) - 1
        ai_plan = e["plans"][idx]
        if fb["verdict"] == "rejected":
            stats["rejected"] += 1
            target, kind = ai_plan, "negative"
        elif fb.get("final_plan"):
            stats["corrected"] += 1
            target, kind = fb["final_plan"], "positive"
        else:
            stats["accepted"] += 1
            target, kind = ai_plan, "positive"
        examples.append({
            "edit_id": e["edit_id"], "label": kind, "planner": e["planner"],
            "input": {"prompt": e["prompt"], "analysis": e["analysis"]},
            "target_plan": target, "ai_plan": ai_plan,
            "fields_user_changed": changed_fields(ai_plan, fb["final_plan"]) if fb.get("final_plan") else [],
        })
    stats["no_feedback"] = len(set(edits) - seen)
    return examples, stats
