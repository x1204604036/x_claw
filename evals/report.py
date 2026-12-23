"""Stable JSON summaries and before/after comparisons."""
from datetime import datetime, timezone
from typing import Any
from statistics import median


def summarize(results):
    total = len(results)
    passed = sum(item["passed"] for item in results)
    summary = {"attempts": total, "passed": passed, "success_rate": passed / total if total else None,
               "execution_errors": sum(any(c["name"] == "execution" and not c["passed"] for c in item.get("checks", [])) for item in results)}
    for metric in ("model_steps", "tool_steps", "duration_ms", "case_duration_ms", "chat_duration_ms", "model_duration_ms", "extraction_duration_ms"):
        values = [item[metric] for item in results if item.get(metric) is not None]
        summary[metric + "_median"] = median(values) if values else None
        summary[metric + "_samples"] = len(values)
    for check_name, metric in (("response_json", "json_valid_rate"), ("response_schema", "schema_valid_rate")):
        checks = [c for item in results for c in item.get("checks", []) if c["name"] == check_name]
        summary[metric] = sum(c["passed"] for c in checks) / len(checks) if checks else None
        summary[metric + "_samples"] = len(checks)
    return summary


def group_cases(results):
    grouped = {}
    for item in results:
        grouped.setdefault(item["id"], []).append(item)
    return {name: summarize(items) for name, items in sorted(grouped.items())}


def make_report(results: list[dict[str, Any]], mode: str, *, experiment: dict | None = None) -> dict[str, Any]:
    return {"version": 2, "mode": mode, "created_at": datetime.now(timezone.utc).isoformat(),
            "total": len(results), "passed": sum(item["passed"] for item in results), "cases": results,
            "summary": summarize(results), "case_summary": group_cases(results), "experiment": experiment}


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    if baseline["mode"] != candidate["mode"]:
        raise ValueError("cannot compare reports from different modes")
    warnings = []
    a, b = baseline.get("experiment"), candidate.get("experiment")
    if a and b:
        if a["dataset_sha256"] != b["dataset_sha256"]:
            raise ValueError("cannot compare reports from different datasets")
        if a["model"] != b["model"] or a.get("execution") != b.get("execution"):
            raise ValueError("cannot compare reports with different model/execution configurations")
        if a["repeat"] != b["repeat"]:
            warnings.append("repetition counts differ")
    else:
        warnings.append("experiment metadata missing; model and dataset compatibility unverified")
    before = group_cases(baseline["cases"])
    after = group_cases(candidate["cases"])
    shared = before.keys() & after.keys()
    metrics = {}
    for name in sorted(shared):
        old, new = before[name], after[name]
        metrics[name] = {"success_rate_delta": new["success_rate"] - old["success_rate"],
                         "baseline_attempts": old["attempts"], "candidate_attempts": new["attempts"]}
        for metric in ("model_steps", "tool_steps", "duration_ms", "chat_duration_ms", "model_duration_ms", "extraction_duration_ms"):
            x, y = old[metric + "_median"], new[metric + "_median"]
            metrics[name][metric + "_delta"] = round(y - x, 3) if x is not None and y is not None else None
    return {
        "baseline_passed": baseline["passed"], "candidate_passed": candidate["passed"],
        "regressed": sorted(name for name in shared if after[name]["success_rate"] < before[name]["success_rate"]),
        "improved": sorted(name for name in shared if after[name]["success_rate"] > before[name]["success_rate"]),
        "added": sorted(after.keys() - before.keys()), "removed": sorted(before.keys() - after.keys()),
        "metrics": metrics, "warnings": warnings,
    }
