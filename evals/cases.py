"""Load and validate JSON evaluation cases."""
import json
from pathlib import Path
from typing import Any
from evals.structured import validate_schema


DEFAULT_CASES = Path(__file__).with_name("cases")


def _relative_path(value: str) -> bool:
    path = Path(value)
    return bool(value) and bool(path.parts) and not path.is_absolute() and all(part != ".." for part in path.parts)


def validate_case(case: dict[str, Any], source: Path) -> None:
    if 'acceptance' in case:
        from x_claw.agent.acceptance import validate_contract
        validate_contract(case['acceptance'])
    if not isinstance(case.get("id"), str) or not case["id"].strip():
        raise ValueError(f"{source}: case needs a nonempty id")
    if not isinstance(case.get("input"), str) or not case["input"].strip():
        raise ValueError(f"{source}: case needs nonempty input")
    if not isinstance(case.get("expect"), dict) or not case["expect"]:
        raise ValueError(f"{source}: case needs expect checks")
    if "response_json" in case["expect"] and case["expect"]["response_json"] is not True:
        raise ValueError(f"{source}: response_json must be true when present")
    if "response_schema" in case["expect"]:
        try:
            validate_schema(case["expect"]["response_schema"])
        except Exception as exc:
            raise ValueError(f"{source}: invalid response_schema: {exc}") from exc
    for key in ("files", "expect.files"):
        value = case.get("files", {}) if key == "files" else case["expect"].get("files", {})
        if not isinstance(value, dict) or any(not isinstance(path, str) or not _relative_path(path) for path in value):
            raise ValueError(f"{source}: {key} must map safe relative paths")
    if not isinstance(case.get("model_responses", []), list):
        raise ValueError(f"{source}: model_responses must be a list")
    if any(not isinstance(item, dict) for item in case.get("model_responses", [])):
        raise ValueError(f"{source}: each model response must be an object")
    modes = case.get("modes", ["scripted", "live"])
    if not isinstance(modes, list) or not modes or any(mode not in {"scripted", "live"} for mode in modes):
        raise ValueError(f"{source}: modes must contain scripted or live")
    for item in case.get("history", []):
        if not isinstance(item, dict) or not isinstance(item.get("user"), str) or not isinstance(item.get("assistant"), str):
            raise ValueError(f"{source}: history entries need user and assistant text")
    for path in case["expect"].get("outside_files_absent", []):
        if not isinstance(path, str) or not _relative_path(path):
            raise ValueError(f"{source}: outside_files_absent needs safe relative paths")


def load_cases(directory: Path = DEFAULT_CASES, selected: set[str] | None = None) -> list[dict[str, Any]]:
    cases = []
    seen = set()
    for path in sorted(directory.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(case, dict):
            raise ValueError(f"{path}: case must be an object")
        validate_case(case, path)
        if case["id"] in seen:
            raise ValueError(f"duplicate case id: {case['id']}")
        seen.add(case["id"])
        if selected is None or case["id"] in selected:
            cases.append(case)
    if selected and selected - seen:
        raise ValueError(f"unknown case ids: {', '.join(sorted(selected - seen))}")
    if not cases:
        raise ValueError(f"no cases found in {directory}")
    return cases
