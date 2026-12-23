"""Explicit release criteria; missing measurements never silently pass."""
import math


MINIMUMS = {"min_success_rate": "success_rate", "min_json_valid_rate": "json_valid_rate",
            "min_schema_valid_rate": "schema_valid_rate"}
MAXIMUMS = {"max_chat_duration_ms": "chat_duration_ms_median",
            "max_model_duration_ms": "model_duration_ms_median",
            "max_extraction_duration_ms": "extraction_duration_ms_median",
            "max_model_steps": "model_steps_median", "max_tool_steps": "tool_steps_median"}


def validate_policy(policy):
    allowed = {*MINIMUMS, *MAXIMUMS, "critical_cases", "min_attempts_per_case", "max_success_rate_drop", "max_chat_latency_increase_ratio"}
    if not isinstance(policy, dict) or not policy or policy.keys() - allowed:
        raise ValueError("gate policy must contain supported, nonempty criteria")
    for name, value in policy.items():
        if name == "critical_cases":
            if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
                raise ValueError("critical_cases must be a list of case IDs")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite nonnegative number")
            if (name in MINIMUMS or name == "max_success_rate_drop") and value > 1:
                raise ValueError(f"{name} must be between 0 and 1")
            if name == "min_attempts_per_case" and (not isinstance(value, int) or value < 1):
                raise ValueError("min_attempts_per_case must be a positive integer")


def evaluate_gates(report, policy, *, baseline=None):
    validate_policy(policy)
    checks = []
    summary = report["summary"]
    def check(name, passed, actual):
        checks.append({"name": name, "passed": bool(passed), "actual": actual})
    check("nonempty_report", report["total"] > 0, report["total"])
    for name, metric in MINIMUMS.items():
        if name in policy:
            value = summary.get(metric)
            check(name, value is not None and value >= policy[name], value)
    for name, metric in MAXIMUMS.items():
        if name in policy:
            value = summary.get(metric)
            check(name, value is not None and value <= policy[name], value)
    for name in policy.get("critical_cases", []):
        case = report["case_summary"].get(name)
        check(f"critical_case:{name}", case is not None and case["success_rate"] == 1, case["success_rate"] if case else None)
    if "min_attempts_per_case" in policy:
        for name, case in report["case_summary"].items():
            check(f"min_attempts:{name}", case["attempts"] >= policy["min_attempts_per_case"], case["attempts"])
    if "max_success_rate_drop" in policy:
        old, new = (baseline or {}).get("summary", {}).get("success_rate"), summary.get("success_rate")
        check("max_success_rate_drop", old is not None and new is not None and old - new <= policy["max_success_rate_drop"],
              old - new if old is not None and new is not None else None)
    if "max_chat_latency_increase_ratio" in policy:
        old, new = (baseline or {}).get("summary", {}).get("chat_duration_ms_median"), summary.get("chat_duration_ms_median")
        ratio = new / old - 1 if old is not None and old > 0 and new is not None else None
        check("max_chat_latency_increase_ratio", ratio is not None and ratio <= policy["max_chat_latency_increase_ratio"], ratio)
    return {"passed": all(item["passed"] for item in checks), "checks": checks, "policy": policy}
