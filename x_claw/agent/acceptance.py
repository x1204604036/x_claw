"""Explicit, deterministic acceptance contracts for observable task outputs."""
import json
import hashlib
from pathlib import Path, PureWindowsPath

from jsonschema import Draft202012Validator
from referencing import Registry


def local_schema(schema):
    Draft202012Validator.check_schema(schema)
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {'$ref', '$dynamicRef'} and (not isinstance(child, str) or not child.startswith('#')):
                    raise ValueError('acceptance schemas support local fragment references only')
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)


def schema_matches(schema, text):
    try:
        return Draft202012Validator(schema, registry=Registry()).is_valid(strict_json(text))
    except Exception:
        return False


def validate_contract(contract):
    if not isinstance(contract, dict) or set(contract) - {'response_schema', 'response_contains', 'files'}:
        raise ValueError('unsupported acceptance contract')
    if 'response_schema' in contract:
        local_schema(contract['response_schema'])
    if 'response_contains' in contract and (not isinstance(contract['response_contains'], list) or
            not all(isinstance(x, str) and x for x in contract['response_contains'])):
        raise ValueError('response_contains requires nonempty strings')
    files = contract.get('files', {})
    if not isinstance(files, dict) or len(files) > 20:
        raise ValueError('files requires at most 20 file checks')
    for name, rule in files.items():
        path = Path(name)
        if not name or path.is_absolute() or PureWindowsPath(name).drive or '\\' in name or '..' in path.parts:
            raise ValueError('acceptance file paths must be workspace relative')
        if not isinstance(rule, dict) or not rule or set(rule) - {'exists', 'equals', 'contains', 'json_schema'}:
            raise ValueError('unsupported file acceptance rule')
        if 'exists' in rule and not isinstance(rule['exists'], bool):
            raise ValueError('exists must be boolean')
        if 'equals' in rule and not isinstance(rule['equals'], str):
            raise ValueError('equals requires text')
        if 'contains' in rule and (not isinstance(rule['contains'], list) or not all(isinstance(x, str) for x in rule['contains'])):
            raise ValueError('contains requires a list of strings')
        if rule.get('exists') is False and len(rule) != 1:
            raise ValueError('absent files cannot have content checks')
        if 'json_schema' in rule:
            local_schema(rule['json_schema'])


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    def invalid(value):
        raise ValueError('nonfinite JSON number')
    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def verify(contract, content, root, *, finish_reason=None, protected_paths=()):
    validate_contract(contract)
    root = Path(root).resolve()
    checks = []
    artifacts = []
    def check(name, passed):
        checks.append({'name': name, 'passed': bool(passed)})
    check('nonempty_response', isinstance(content, str) and bool(content.strip()))
    check('model_completed', finish_reason not in {'length', 'content_filter'})
    for index, text in enumerate(contract.get('response_contains', [])):
        check(f'response_contains:{index}', text in content)
    if 'response_schema' in contract:
        try:
            check('response_schema', schema_matches(contract['response_schema'], content))
        except (ValueError, TypeError, RecursionError):
            check('response_schema', False)
    for name, rule in contract.get('files', {}).items():
        try:
            target = (root/name).resolve()
            allowed = target.is_relative_to(root) and not any(target.is_relative_to(Path(p).resolve()) for p in protected_paths)
            check(f'file_boundary:{name}', allowed)
            if not allowed:
                continue
            exists = target.is_file()
            check(f'file_exists:{name}', exists if rule.get('exists', True) else not target.exists())
            if not exists or rule.get('exists') is False:
                continue
            if set(rule) == {'exists'}:
                continue
            if target.stat().st_size > 100_000:
                check(f'file_size:{name}', False)
                continue
            raw = target.read_bytes()
            if len(raw) > 100_000:
                check(f'file_size:{name}', False)
                continue
            text = raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
            artifacts.append({'path': name, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
            if 'equals' in rule:
                expected = rule['equals'].replace('\r\n', '\n').replace('\r', '\n')
                check(f'file_equals:{name}', text == expected)
            for index, part in enumerate(rule.get('contains', [])):
                check(f'file_contains:{name}:{index}', part in text)
            if 'json_schema' in rule:
                check(f'file_json_schema:{name}', schema_matches(rule['json_schema'], text))
        except (OSError, ValueError, UnicodeError, RecursionError):
            check(f'file_readable:{name}', False)
    return {'passed': all(item['passed'] for item in checks), 'contract_provided': bool(contract),
            'verification_level': 'contract' if contract else 'basic', 'checks': checks, 'artifacts': artifacts}
