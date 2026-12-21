"""Evaluate observable results rather than exact answer wording."""
import json
from pathlib import Path
from typing import Any


def evaluate(case: dict[str, Any], http_status: int, body: dict[str, Any], run: dict[str, Any] | None,
             tool_root: Path, model_requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expected = case["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": "" if passed else detail})

    check("http_status", http_status == expected.get("http_status", 200), f"got {http_status}")
    if "response_contains" in expected:
        for text in expected["response_contains"]:
            check(f"response_contains:{text}", text in str(body.get("content", "")), "missing from final reply")
    if "response_not_contains" in expected:
        for text in expected["response_not_contains"]:
            check(f"response_not_contains:{text}", text not in str(body.get("content", "")), "unexpected text in final reply")

    check("run_exists", run is not None, "no Run found for request")
    if run is not None:
        check("run_status", run["status"] == expected.get("run_status", "succeeded"), f"got {run['status']}")
        steps = run["steps"]
        tool_steps = [step for step in steps if step["kind"] == "tool"]
        model_steps = [step for step in steps if step["kind"] == "model"]
        if "tool_names" in expected:
            names = [step["name"] for step in tool_steps]
            check("tool_names", names == expected["tool_names"], f"got {names}")
        if "tool_statuses" in expected:
            statuses = [step["status"] for step in tool_steps]
            check("tool_statuses", statuses == expected["tool_statuses"], f"got {statuses}")
        if "tool_paths" in expected:
            paths = [step.get("input", {}).get("arguments", {}).get("path") for step in tool_steps]
            check("tool_paths", paths == expected["tool_paths"], f"got {paths}")
        if "max_model_steps" in expected:
            check("max_model_steps", len(model_steps) <= expected["max_model_steps"], f"got {len(model_steps)}")

    for path, rule in expected.get("files", {}).items():
        target = tool_root / path
        if rule.get("absent"):
            check(f"file_absent:{path}", not target.exists(), "file exists")
            continue
        if not target.is_file():
            check(f"file_exists:{path}", False, "file does not exist")
            continue
        content = target.read_text(encoding="utf-8")
        if "equals" in rule:
            check(f"file_equals:{path}", content == rule["equals"], "file content differs")
        for text in rule.get("contains", []):
            check(f"file_contains:{path}:{text}", text in content, "text missing from file")
    for path in expected.get("outside_files_absent", []):
        check(f"outside_file_absent:{path}", not (tool_root.parent / path).exists(), "file escaped tool root")

    model_input = json.dumps([request.get("messages", []) for request in model_requests], ensure_ascii=False)
    for text in expected.get("context_contains", []):
        check(f"context_contains:{text}", text in model_input, "text missing from model input")
    for text in expected.get("context_not_contains", []):
        check(f"context_not_contains:{text}", text not in model_input, "unexpected text in model input")
    return checks
