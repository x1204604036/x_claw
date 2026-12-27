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
    if case.get('target') in {'prompt', 'unified_extraction'}:
        target = case['target']
        text_checks = {'response_json', 'response_schema', 'response_contains', 'response_not_contains', 'response_prefix'}
        allowed = text_checks | ({'changes', 'memories', 'evidence_from_input'} if target == 'unified_extraction' else set())
        wanted = case['expect']
        if wanted.keys() - allowed:
            raise ValueError(f'{source}: unsupported prompt expectations')
        if target == 'prompt':
            if not isinstance(case.get('prompt'), str) or not case['prompt']:
                raise ValueError(f'{source}: prompt case needs a template name')
            if not isinstance(case.get('variables', {}), dict):
                raise ValueError(f'{source}: prompt variables must be an object')
            options = case.get('options', {})
            if not isinstance(options, dict) or options.keys() - {'response_format', 'reasoning_effort'}:
                raise ValueError(f'{source}: unsupported model options')
        else:
            for key in ('changes', 'memories'):
                if key not in wanted:
                    continue
                rule = wanted[key]
                if not isinstance(rule, dict) or not rule or rule.keys() - {'count', 'items'}:
                    raise ValueError(f'{source}: invalid extraction expectation {key}')
                if 'count' in rule and (isinstance(rule['count'], bool) or not isinstance(rule['count'], int) or rule['count'] < 0):
                    raise ValueError(f'{source}: extraction count must be a nonnegative integer')
                if 'items' in rule and (not isinstance(rule['items'], list) or not rule['items'] or not all(isinstance(item, dict) and item for item in rule['items'])):
                    raise ValueError(f'{source}: extraction items must be nonempty objects')
        for key in ('response_contains', 'response_not_contains'):
            if key in wanted and (not isinstance(wanted[key], list) or not wanted[key] or not all(isinstance(v, str) and v for v in wanted[key])):
                raise ValueError(f'{source}: {key} must contain nonempty strings')
        if 'response_prefix' in wanted and (not isinstance(wanted['response_prefix'], str) or not wanted['response_prefix']):
            raise ValueError(f'{source}: response_prefix must be nonempty text')
        if 'evidence_from_input' in wanted and wanted['evidence_from_input'] is not True:
            raise ValueError(f'{source}: evidence_from_input must be true when specified')
    if case.get('target') == 'persona':
        steps = case.get('steps')
        if not isinstance(steps, list) or not steps or not any(isinstance(s, dict) and s.get('type') == 'chat' for s in steps):
            raise ValueError(f'{source}: persona case needs chat steps')
        for step in steps:
            if not isinstance(step, dict) or step.get('type') not in {'chat', 'clear', 'unlock'}:
                raise ValueError(f'{source}: invalid persona step')
            if step['type'] == 'chat' and (not isinstance(step.get('input'), str) or not step['input'].strip()
                                         or not isinstance(step.get('expect'), dict) or not step['expect']):
                raise ValueError(f'{source}: persona chat needs input and expectations')
            if step['type'] in {'clear', 'unlock'}:
                documents = step.get('documents', ['user', 'soul'])
                if not isinstance(documents, list) or not documents or any(n not in {'user', 'soul'} for n in documents):
                    raise ValueError(f'{source}: invalid persona documents')
                continue
            wanted = step['expect']
            allowed = {'fields', 'absent_fields', 'response_contains', 'response_not_contains',
                       'response_prefix', 'injected', 'memory_contains', 'durable_contains'}
            if wanted.keys() - allowed or not any(wanted.values()):
                raise ValueError(f'{source}: unsupported or empty persona expectations')
            for key, value in wanted.items():
                if key == 'response_prefix':
                    valid = isinstance(value, str) and bool(value)
                elif key in {'fields', 'injected'}:
                    valid = isinstance(value, dict) and bool(value) and all(
                        name in {'user', 'soul'} and isinstance(fields, dict) and bool(fields)
                        and all(isinstance(field, str) and isinstance(text, str) for field, text in fields.items())
                        for name, fields in value.items())
                elif key == 'absent_fields':
                    valid = isinstance(value, dict) and bool(value) and all(
                        name in {'user', 'soul'} and isinstance(fields, list) and bool(fields)
                        and all(isinstance(field, str) for field in fields) for name, fields in value.items())
                else:
                    valid = isinstance(value, list) and bool(value) and all(isinstance(text, str) and text for text in value)
                if not valid:
                    raise ValueError(f'{source}: invalid persona expectation {key}')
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
