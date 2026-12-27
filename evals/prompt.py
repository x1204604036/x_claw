"""One model request per prompt case, with raw and production-result checks."""
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import httpx

from evals.experiment import snapshot_prompts
from evals.observation import ObservedRegistry, evaluating
from evals.structured import parse_json, schema_matches
from x_claw.memory.unified import UnifiedExtractor
from x_claw.persona.schema import DEFAULTS, parse_document, render_document
from x_claw.prompts.renderer import PromptRenderer
from x_claw.observability.tracing import safe_text


def check_text(text, expected, check):
    payload = None
    parsed = False
    if expected.get('response_json') or 'response_schema' in expected:
        try:
            payload = parse_json(text)
            parsed = True
            check('response_json', True)
        except (ValueError, TypeError, RecursionError):
            check('response_json', False, 'response is not strict JSON')
        if 'response_schema' in expected:
            check('response_schema', parsed and schema_matches(payload, expected['response_schema']), 'response schema mismatch')
    for value in expected.get('response_contains', []):
        check('response_contains:' + value, value.casefold() in text.casefold(), text)
    for value in expected.get('response_not_contains', []):
        check('response_not_contains:' + value, value.casefold() not in text.casefold(), text)
    if 'response_prefix' in expected:
        check('response_prefix', text.startswith(expected['response_prefix']), text)
    return payload


def check_items(label, items, rule, check):
    items = items if isinstance(items, list) else []
    if 'count' in rule:
        check(label + ':count', len(items) == rule['count'], f'expected {rule["count"]}, got {len(items)}')
    remaining = list(items)
    for index, wanted in enumerate(rule.get('items', [])):
        match = next((item for item in remaining if isinstance(item, dict) and all(item.get(k) == v for k, v in wanted.items())), None)
        check(f'{label}:item:{index}', match is not None, f'missing {wanted}')
        if match is not None:
            remaining.remove(match)


async def run_prompt_case(case, mode, base, model, prompt_dir, client_override, transport_factory, accounting=None):
    started = time.perf_counter()
    checks = []
    def check(name, passed, detail=''):
        checks.append({'name': name, 'passed': bool(passed), 'detail': '' if passed else detail})
    with tempfile.TemporaryDirectory(prefix='xclaw-prompt-eval-') as directory:
        root = Path(directory)
        settings = replace(base, model_io_log_file=root / 'model.log')
        snapshot_prompts(root / 'prompts', prompt_dir)
        prompts = PromptRenderer(root / 'prompts')
        client = httpx.AsyncClient(transport=transport_factory(case, [])) if mode == 'scripted' else client_override
        registry = ObservedRegistry(settings, client)
        registry.accounting = accounting
        accepted, raw, error = None, '', None
        token = evaluating.set(True)
        try:
            if case['target'] == 'unified_extraction':
                profile = {}
                for name, defaults in DEFAULTS.items():
                    fixture = case.get('profile', {}).get(name, {})
                    profile[name] = {**parse_document(name, render_document(name, fixture.get('fields', defaults[0]), fixture.get('notes', defaults[1]))),
                                     'protected_fields': fixture.get('protected_fields', []), 'managed_fields': fixture.get('managed_fields', [])}
                accepted = await UnifiedExtractor(registry, settings, prompts).extract(
                    model, case['input'], case.get('existing_memories', []), profile)
            else:
                variables = {**case.get('variables', {}), 'user_text': case['input']}
                messages = [{'role': 'system', 'content': prompts.render(case['prompt'], **variables)},
                            {'role': 'user', 'content': prompts.render(case['user_prompt'], **variables) if case.get('user_prompt') else case['input']}]
                await registry.chat(model, messages, **case.get('options', {}))
        except Exception as exc:
            error = type(exc).__name__
            if isinstance(exc, (ValueError, TypeError, KeyError)):
                error += ': ' + safe_text(exc)
        finally:
            evaluating.reset(token)
            await registry.aclose()
            if mode == 'scripted':
                await client.aclose()
        if registry.calls:
            content = (registry.calls[-1].get('answer') or {}).get('content')
            raw = content if isinstance(content, str) else ''
        expected = case['expect']
        check('model_error', error is None, str(error))
        check('nonempty_response', bool(raw.strip()), 'no final model text')
        payload = check_text(raw, expected, check)
        if case['target'] == 'unified_extraction':
            if payload is None:
                try:
                    payload = parse_json(raw)
                except (ValueError, TypeError):
                    payload = {}
            payload = payload if isinstance(payload, dict) else {}
            for kind in ('changes', 'memories'):
                if kind in expected:
                    check_items('raw_' + kind, payload.get(kind, []), expected[kind], check)
                    check_items('accepted_' + kind, (accepted or {}).get(kind, []), expected[kind], check)
            if expected.get('evidence_from_input'):
                for label, data in (('raw', payload), ('accepted', accepted or {})):
                    groups = [data.get(kind, []) for kind in ('changes', 'memories')]
                    valid_lists = all(isinstance(group, list) for group in groups)
                    items = [item for group in groups if isinstance(group, list) for item in group]
                    check(label + '_evidence', valid_lists and all(isinstance(item, dict) and isinstance(item.get('evidence'), str)
                          and bool(item['evidence'].strip()) and item['evidence'] in case['input'] for item in items), 'evidence is not a literal input fragment')
        duration = round((time.perf_counter() - started) * 1000, 3)
        evidence = [{'messages': [{k: m[k] for k in ('role', 'content') if k in m} for m in call['messages']],
                     'answer': (call.get('answer') or {}).get('content'), 'error': call['error'],
                     'finish_reason': getattr(call.get('answer'), 'metadata', {}).get('finish_reason')}
                    for call in registry.calls]
        return {'id': case['id'], 'target': case['target'], 'mode': mode, 'model': model,
                'passed': all(item['passed'] for item in checks), 'checks': checks, 'accepted': accepted,
                'model_evidence': evidence, 'run_id': None, 'failure_trace': None,
                'case_duration_ms': duration, 'duration_ms': duration, 'chat_duration_ms': None,
                'extraction_duration_ms': duration if case['target'] == 'unified_extraction' else None,
                'model_duration_ms': round(sum(c['duration_ms'] for c in registry.calls), 3),
                'model_call_durations_ms': [c['duration_ms'] for c in registry.calls],
                'model_steps': len(registry.calls), 'tool_steps': 0}
