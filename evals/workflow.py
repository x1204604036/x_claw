"""Versioned feature suites: model × stage, with per-cell release decisions."""
import json
import re
from dataclasses import replace
from pathlib import Path

from evals.cases import load_cases
from evals.experiment import digest, snapshot_prompts, make_manifest, write_artifacts
from evals.gates import evaluate_gates, validate_policy
from evals.report import make_report, compare_reports
from evals.runner import run_suite
from x_claw.config.settings import Settings


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def finalize_matrix(report, *, record_baseline):
    mandatory = [cell for cell in report['cells'] if cell['required']] or report['cells']
    report['passed'] = bool(mandatory) and all(cell['passed'] for cell in mandatory)
    report['status'] = 'completed'
    report['release_eligible'] = bool(report['passed'] and report['scope_complete']
        and report['mode'] == 'live' and not record_baseline)


def load_workflow(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding='utf-8'))
    allowed = {'version', 'id', 'description', 'repeat', 'models', 'stages', 'require_baseline'}
    if not isinstance(data, dict) or data.keys() - allowed or data.get('version') != 1:
        raise ValueError('workflow must use version 1 and supported fields')
    identifier = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}')
    if not isinstance(data.get('id'), str) or not identifier.fullmatch(data['id']):
        raise ValueError('workflow needs a safe id')
    repeat = data.get('repeat', 3)
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise ValueError('workflow repeat must be a positive integer')
    if not isinstance(data.get('require_baseline', False), bool):
        raise ValueError('require_baseline must be boolean')
    for section in ('models', 'stages'):
        entries = data.get(section)
        if not isinstance(entries, list) or not entries:
            raise ValueError(f'workflow needs {section}')
        seen = set()
        for item in entries:
            fields = {'id', 'config_model', 'model', 'required'} if section == 'models' else {'id', 'cases', 'gate', 'required'}
            if not isinstance(item, dict) or item.keys() - fields:
                raise ValueError(f'unsupported {section} fields')
            name = item.get('id')
            if not isinstance(name, str) or not identifier.fullmatch(name) or name in seen:
                raise ValueError(f'invalid or duplicate {section} id')
            seen.add(name)
            if not isinstance(item.get('required', True), bool):
                raise ValueError('required must be boolean')
            if section == 'models':
                if not isinstance(item.get('config_model'), str) or not item['config_model']:
                    raise ValueError('model needs config_model from application settings')
                if 'model' in item and (not isinstance(item['model'], str) or not item['model']):
                    raise ValueError('model override must be nonempty text')
            else:
                for key in ('cases', 'gate'):
                    if not isinstance(item.get(key), str) or not item[key]:
                        raise ValueError(f'stage needs {key}')
        if not any(item.get('required', True) for item in entries):
            raise ValueError(f'workflow needs at least one required entry in {section}')
    return data, path.parent


async def run_workflow(profile_path, output, *, settings=None, mode='live', baseline=None,
                       prompt_dir=None, repeat=None, stages=None, models=None,
                       record_baseline=False, on_result=None):
    profile, folder = load_workflow(profile_path)
    output = Path(output).resolve()
    if output.exists():
        raise ValueError('workflow output already exists; choose a new experiment directory')
    if mode not in {'live', 'scripted'}:
        raise ValueError('invalid workflow mode')
    if baseline and record_baseline:
        raise ValueError('baseline comparison and baseline recording are mutually exclusive')
    if profile.get('require_baseline') and not baseline and not record_baseline:
        raise ValueError('this workflow requires --baseline, or --record-baseline for the initial measurement')
    repeats = profile.get('repeat', 3) if repeat is None else repeat
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError('repeat must be a positive integer')
    base = settings or Settings.load()
    selected_stages, selected_models = set(stages or []), set(models or [])
    if selected_stages - {s['id'] for s in profile['stages']} or selected_models - {m['id'] for m in profile['models']}:
        raise ValueError('unknown workflow stage or model id')
    stage_items = [s for s in profile['stages'] if not selected_stages or s['id'] in selected_stages]
    model_items = [m for m in profile['models'] if not selected_models or m['id'] in selected_models]
    cells = []
    # Validate all selected inputs and baseline compatibility before provider calls.
    for model in model_items:
        alias = model['config_model']
        config = base.models.get(alias)
        if config is None or not config.api_key:
            raise ValueError(f'configured model unavailable: {alias}')
        configured = replace(config, model=model.get('model', config.model))
        isolated = replace(base, models={**base.models, alias: configured}, default_model=alias)
        for stage in stage_items:
            cases = [c for c in load_cases((folder / stage['cases']).resolve())
                     if mode in c.get('modes', ['scripted', 'live'])]
            if not cases:
                raise ValueError(f'no {mode} cases for stage {stage["id"]}')
            policy = json.loads((folder / stage['gate']).resolve().read_text(encoding='utf-8'))
            validate_policy(policy)
            if not policy.get('critical_cases') and not any(policy.get(key, 0) > 0 for key in (
                'min_success_rate', 'min_json_valid_rate', 'min_schema_valid_rate'
            )):
                raise ValueError(f'stage {stage["id"]} needs a functional quality gate, not only latency limits')
            if set(policy.get('critical_cases', [])) - {case['id'] for case in cases}:
                raise ValueError(f'critical cases missing from stage {stage["id"]}')
            descriptor = {'model_id': model['id'], 'stage_id': stage['id'], 'required': model.get('required', True) and stage.get('required', True),
                          'model': configured.model, 'config_model': alias, 'cases_sha256': digest(cases), 'policy': policy,
                          'model_config': {'context_window_tokens': configured.context_window_tokens,
                                           'max_output_tokens': configured.max_output_tokens}}
            cells.append((descriptor, isolated, cases))
    contract = digest({'feature': profile['id'], 'mode': mode, 'repeat': repeats, 'cells': [c[0] for c in cells],
                       'execution': {'max_steps': base.max_steps, 'agent_timeout_seconds': base.agent_timeout_seconds,
                                     'request_timeout_seconds': base.request_timeout_seconds,
                                     'memory_extract_timeout_seconds': base.memory_extract_timeout_seconds,
                                     'persona_timeout_seconds': base.persona_timeout_seconds}})
    before = None
    if baseline:
        before = json.loads((Path(baseline) / 'matrix.json').read_text(encoding='utf-8'))
        if before.get('status') != 'completed' or before.get('contract_sha256') != contract:
            raise ValueError('baseline has incompatible models, cases, policies, scope, repetitions or execution settings')
    complete_scope = all(not s.get('required', True) or s in stage_items for s in profile['stages']) and all(
        not m.get('required', True) or m in model_items for m in profile['models'])
    output.mkdir(parents=True)
    info = snapshot_prompts(output / 'prompts', prompt_dir)
    write_json(output / 'workflow.json', profile)
    report = {'version': 1, 'feature': profile['id'], 'mode': mode, 'repeat': repeats,
              'contract_sha256': contract, 'prompts': info, 'scope_complete': complete_scope,
              'status': 'running', 'passed': False, 'release_eligible': False, 'cells': []}
    write_json(output / 'matrix.json', report)
    for descriptor, isolated, cases in cells:
        alias = descriptor['config_model']
        destination = output / descriptor['model_id'] / descriptor['stage_id']
        destination.mkdir(parents=True)
        snapshot_prompts(destination / 'prompts', output / 'prompts')
        write_json(destination / 'dataset.json', cases)
        manifest = make_manifest(cases, isolated, alias, mode, repeats, info)
        write_json(destination / 'manifest.json', manifest)
        def progress(result):
            with (destination / 'progress.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(result, ensure_ascii=False) + '\n')
            if on_result:
                on_result(descriptor, result)
        results = await run_suite(cases, settings=isolated, model=alias, mode=mode,
                                  repeat=repeats, prompt_dir=output / 'prompts', on_result=progress)
        current = make_report(results, mode, experiment=manifest)
        old = None
        if before:
            old = json.loads((Path(baseline) / descriptor['model_id'] / descriptor['stage_id'] / 'summary.json').read_text(encoding='utf-8'))
        current['gate'] = evaluate_gates(current, descriptor['policy'], baseline=old)
        comparison = compare_reports(old, current) if old else None
        passed = current['gate']['passed'] and not (comparison and (comparison['regressed'] or comparison['removed']))
        write_artifacts(destination, current)
        cell = {**descriptor, 'passed': bool(passed), 'attempts': current['total'], 'successful_attempts': current['passed'],
                'gate': current['gate'], 'comparison': comparison, 'report': str(destination.relative_to(output) / 'summary.json')}
        report['cells'].append(cell)
        write_json(output / 'matrix.json', report)
    finalize_matrix(report, record_baseline=record_baseline)
    write_json(output / 'matrix.json', report)
    lines = ['| Model | Stage | Required | Successful attempts | Gate / regression | Report |', '|---|---|---|---:|---|---|']
    for cell in report['cells']:
        regressions = ', '.join((cell['comparison'] or {}).get('regressed', []))
        lines.append(f'| {cell["model_id"]} ({cell["model"]}) | {cell["stage_id"]} | {cell["required"]} | {cell["successful_attempts"]}/{cell["attempts"]} | {"PASS" if cell["passed"] else "FAIL"} {regressions} | [details]({cell["report"]}) |')
    lines.append(f'\nRelease eligible: {report["release_eligible"]}\n')
    (output / 'matrix.md').write_text('\n'.join(lines), encoding='utf-8')
    return report
