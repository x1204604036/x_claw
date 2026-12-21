"""Stable JSON summaries and before/after comparisons."""
from datetime import datetime, timezone
from typing import Any


def make_report(results: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    return {"version": 1, "mode": mode, "created_at": datetime.now(timezone.utc).isoformat(),
            "total": len(results), "passed": sum(item["passed"] for item in results), "cases": results}


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    if baseline["mode"] != candidate["mode"]:
        raise ValueError("cannot compare reports from different modes")
    before = {item["id"]: item for item in baseline["cases"]}
    after = {item["id"]: item for item in candidate["cases"]}
    shared = before.keys() & after.keys()
    metrics = {}
    for name in sorted(shared):
        old, new = before[name], after[name]
        metrics[name] = {
            "model_steps_delta": new.get("model_steps", 0) - old.get("model_steps", 0),
            "tool_steps_delta": new.get("tool_steps", 0) - old.get("tool_steps", 0),
            "duration_ms_delta": round(new["duration_ms"] - old["duration_ms"], 1)
            if old.get("duration_ms") is not None and new.get("duration_ms") is not None else None,
        }
    return {
        "baseline_passed": baseline["passed"], "candidate_passed": candidate["passed"],
        "regressed": sorted(name for name in shared if before[name]["passed"] and not after[name]["passed"]),
        "improved": sorted(name for name in shared if not before[name]["passed"] and after[name]["passed"]),
        "added": sorted(after.keys() - before.keys()), "removed": sorted(before.keys() - after.keys()),
        "metrics": metrics,
    }
