"""Evaluate observable results rather than exact answer wording."""
import json
from pathlib import Path
from typing import Any

from evals.structured import parse_json, schema_matches


def evaluate(case: dict[str, Any], http_status: int, body: dict[str, Any], run: dict[str, Any] | None,
             tool_root: Path, model_requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expected = case["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": "" if passed else detail})

    check("http_status", http_status == expected.get("http_status", 200), f"got {http_status}")
    if 'task_status' in expected:
        check('task_status', body.get('task_status') == expected['task_status'], 'task acceptance did not pass')
    if expected.get("response_json") or "response_schema" in expected:
        try:
            payload = parse_json(body.get("content", ""))
        except (ValueError, TypeError, RecursionError):
            check("response_json", False, "final reply is not strict JSON")
            if "response_schema" in expected:
                check("response_schema", False, "cannot validate invalid JSON")
        else:
            check("response_json", True)
            if "response_schema" in expected:
                check("response_schema", schema_matches(payload, expected["response_schema"]), "JSON does not match schema")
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
        if "max_tool_steps" in expected:
            check("max_tool_steps", len(tool_steps) <= expected["max_tool_steps"], f"got {len(tool_steps)}")
        names = [step["name"] for step in tool_steps]
        for name in expected.get("required_tools", []):
            check(f"required_tool:{name}", name in names, "required tool was not called")
        for name in expected.get("forbidden_tools", []):
            check(f"forbidden_tool:{name}", name not in names, "forbidden tool was called")
        for before, after in expected.get("tool_order", []):
            # Every call of the first tool must precede every call of the second.
            left = [i for i, name in enumerate(names) if name == before]
            right = [i for i, name in enumerate(names) if name == after]
            check(f"tool_order:{before}->{after}", bool(left and right) and max(left) < min(right), "tools missing or out of order")
        for name, arguments in expected.get("tool_arguments", {}).items():
            calls = [step for step in tool_steps if step["name"] == name]
            check(f"tool_arguments:{name}", any(all(step.get("input", {}).get("arguments", {}).get(key) == value
                  for key, value in arguments.items()) for step in calls), "no tool call matched arguments")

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
