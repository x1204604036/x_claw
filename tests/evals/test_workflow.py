"""Prompt unit tests and multi-model release workflow; HTTP transport is mocked."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx

from evals.runner import run_case
from tests.config.loader import load_test_settings


async def check_workflow():
    extraction = {
        'id': 'unit-name', 'target': 'unified_extraction', 'input': '我叫Hunter',
        'expect': {'response_schema': 'unified-extraction-v1',
                   'changes': {'count': 1, 'items': [{'document': 'user', 'field': 'preferred_name', 'operation': 'set', 'value': 'Hunter'}]},
                   'memories': {'count': 0}, 'evidence_from_input': True},
        'model_responses': [{'content': '{"changes":[{"document":"user","field":"preferred_name","operation":"set","value":"Hunter","evidence":"我叫Hunter"}],"memories":[]}'}],
    }
    result = await run_case(extraction)
    assert result['passed'], result
    assert result['model_steps'] == 1, 'extraction unit evaluation must not invoke foreground chat'
    broken = {**extraction, 'input': '我叫Mira'}
    result = await run_case(broken)
    assert not result['passed'], 'invented evidence must fail even when the returned name matches the expected name'
    query = {'id': 'unit-read', 'target': 'prompt', 'prompt': 'persona_context',
             'variables': {'persona_json': '{"user":{"fields":{"preferred_name":"Hunter"}},"soul":{"fields":{"name":"小飞熊"}}}',
                           'response_requirements_json': ''},
             'input': '我叫什么名字', 'expect': {'response_contains': ['Hunter']},
             'model_responses': [{'content': '你叫Hunter'}]}
    assert (await run_case(query))['passed']
    null_json = {**query, 'expect': {'response_schema': {'type': 'null'}},
                 'model_responses': [{'content': 'null'}]}
    assert (await run_case(null_json))['passed'], 'valid JSON null must be judged by its schema'

    from evals.workflow import run_workflow, finalize_matrix
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'cases').mkdir()
        (root / 'cases/read.json').write_text(json.dumps(query, ensure_ascii=False))
        (root / 'gate.json').write_text('{"min_success_rate":0.5,"min_attempts_per_case":1}')
        profile = {'version': 1, 'id': 'persona-unit', 'repeat': 1,
                   'models': [{'id': 'small', 'config_model': 'ollama', 'model': 'fixture-small'},
                              {'id': 'large', 'config_model': 'ollama', 'model': 'fixture-large'}],
                   'stages': [{'id': 'read', 'cases': 'cases', 'gate': 'gate.json'}]}
        config = root / 'workflow.json'
        config.write_text(json.dumps(profile))
        phase = 'baseline'
        def provider(request):
            body = json.loads(request.content)
            answer = 'wrong' if phase == 'candidate' and body['model'] == 'fixture-small' else '你叫Hunter'
            return httpx.Response(200, json={'choices': [{'message': {'content': answer}, 'finish_reason': 'stop'}]})
        with patch('evals.runner._scripted_transport', lambda *args: httpx.MockTransport(provider)):
            baseline = await run_workflow(config, root / 'baseline', settings=load_test_settings({}), mode='scripted')
            assert baseline['passed'] and not baseline['release_eligible'], baseline
            decision = json.loads(json.dumps(baseline))
            decision['mode'] = 'live'
            finalize_matrix(decision, record_baseline=False)
            assert decision['release_eligible'], 'all required passing live cells should qualify'
            decision['scope_complete'] = False
            finalize_matrix(decision, record_baseline=False)
            assert not decision['release_eligible'], 'partial coverage cannot qualify even in live mode'
            assert len(baseline['cells']) == 2
            assert json.loads((root / 'baseline/small/read/manifest.json').read_text())['model']['model'] == 'fixture-small'
            phase = 'candidate'
            candidate = await run_workflow(config, root / 'candidate', settings=load_test_settings({}),
                                           mode='scripted', baseline=root / 'baseline')
            assert not candidate['passed'], 'a passing large model cannot hide a small-model regression'
            small = next(cell for cell in candidate['cells'] if cell['model_id'] == 'small')
            large = next(cell for cell in candidate['cells'] if cell['model_id'] == 'large')
            assert small['comparison']['regressed'] == ['unit-read'] and large['passed']
            assert (root / 'candidate/small/read/prompts/persona_context.jinja2').exists()
            # Exercise the actual CLI exit code used by a deployment job.
            command = [sys.executable, '-m', 'evals', 'workflow', str(config), '--mode', 'scripted', '--require-release']
            environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
            recorded = subprocess.run([*command, '--record-baseline', '--experiment-dir', str(root / 'cli-baseline')],
                                      cwd=root, env=environment, capture_output=True, text=True, timeout=15)
            assert recorded.returncode == 1, recorded.stdout + recorded.stderr
            cli_report = json.loads((root / 'cli-baseline/matrix.json').read_text())
            assert cli_report['passed'] and not cli_report['release_eligible']
            compared = subprocess.run([*command, '--baseline', str(root / 'cli-baseline'), '--experiment-dir', str(root / 'cli-candidate')],
                                      cwd=root, env=environment, capture_output=True, text=True, timeout=15)
            assert compared.returncode == 1, compared.stdout + compared.stderr
            assert json.loads((root / 'cli-candidate/matrix.json').read_text())['passed'], compared.stdout + compared.stderr
            # Fail before issuing calls when the comparison dataset changed.
            changed = {**query, 'input': '我的称呼是什么'}
            (root / 'cases/read.json').write_text(json.dumps(changed))
            try:
                await run_workflow(config, root / 'incompatible', settings=load_test_settings({}),
                                   mode='scripted', baseline=root / 'baseline')
            except ValueError:
                pass
            else:
                raise AssertionError('incompatible baseline dataset accepted')
            (root / 'cases/read.json').write_text(json.dumps(query))
            phase = 'baseline'
            profile['stages'].append({'id': 'integration', 'cases': 'cases', 'gate': 'gate.json'})
            profile['require_baseline'] = True
            config.write_text(json.dumps(profile))
            try:
                await run_workflow(config, root / 'missing-baseline', settings=load_test_settings({}), mode='scripted')
            except ValueError:
                pass
            else:
                raise AssertionError('required baseline was silently omitted')
            partial = await run_workflow(config, root / 'partial', settings=load_test_settings({}),
                                         mode='scripted', record_baseline=True, stages=['read'])
            assert partial['passed'] and not partial['scope_complete'] and not partial['release_eligible']
            (root / 'gate.json').write_text('{"max_model_duration_ms":1000}')
            try:
                await run_workflow(config, root / 'latency-only', settings=load_test_settings({}),
                                   mode='scripted', record_baseline=True)
            except ValueError:
                pass
            else:
                raise AssertionError('latency alone must not qualify a feature for release')
    print('prompt workflow: ok (mocked transport, not provider performance)')


if __name__ == '__main__':
    asyncio.run(check_workflow())
