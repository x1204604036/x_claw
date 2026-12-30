"""Run offline or live evaluations and compare JSON reports."""
import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path

from evals.cases import DEFAULT_CASES, load_cases
from evals.report import compare_reports, make_report
from evals.runner import run_suite, default_settings
from x_claw.config.settings import Settings
from evals.experiment import snapshot_prompts, make_manifest, write_artifacts
from evals.gates import evaluate_gates, validate_policy


def main() -> int:
    parser = argparse.ArgumentParser(description="XClaw evaluation runner")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute evaluation cases")
    run.add_argument("--mode", choices=("scripted", "live"), default="scripted")
    run.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    run.add_argument("--case", action="append", dest="selected")
    run.add_argument("--config", type=Path)
    run.add_argument("--model")
    run.add_argument("--output", type=Path)
    run.add_argument("--prompt-dir", type=Path, help="override selected bundled Jinja2 templates")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--experiment-dir", type=Path, help="new directory for snapshots and experiment artifacts")
    run.add_argument("--gate", type=Path, help="JSON release policy; missing metrics fail")
    compare = commands.add_parser("compare", help="compare two saved reports")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--gate", type=Path)
    workflow = commands.add_parser('workflow', help='evaluate a feature across its registered models and stages')
    workflow.add_argument('profile', type=Path)
    workflow.add_argument('--experiment-dir', required=True, type=Path)
    workflow.add_argument('--config', type=Path)
    workflow.add_argument('--prompt-dir', type=Path)
    workflow.add_argument('--repeat', type=int)
    workflow.add_argument('--stage', action='append', dest='stages')
    workflow.add_argument('--model', action='append', dest='models', help='workflow model ID, not provider tag')
    workflow.add_argument('--mode', choices=('live', 'scripted'), default='live')
    baseline_options = workflow.add_mutually_exclusive_group()
    baseline_options.add_argument('--baseline', type=Path)
    baseline_options.add_argument('--record-baseline', action='store_true')
    workflow.add_argument('--require-release', action='store_true', help='return failure unless the full live release gate passes')
    args = parser.parse_args()
    try:
        if args.command == 'workflow':
            from evals.workflow import run_workflow
            def progress(cell, result):
                print(f"{'PASS' if result['passed'] else 'FAIL'} {cell['model_id']}/{cell['stage_id']}/{result['id']} #{result['repetition']}", flush=True)
            workflow_settings = (default_settings('scripted', os.environ)
                                 if args.mode == 'scripted' and args.config is None and not os.environ.get('X_CLAW_CONFIG')
                                 else Settings.load(args.config))
            report = asyncio.run(run_workflow(args.profile, args.experiment_dir, settings=workflow_settings,
                mode=args.mode, baseline=args.baseline, record_baseline=args.record_baseline,
                prompt_dir=args.prompt_dir, repeat=args.repeat, stages=args.stages, models=args.models, on_result=progress))
            for cell in report['cells']:
                print(f"{'PASS' if cell['passed'] else 'FAIL'} {cell['model_id']}/{cell['stage_id']}: {cell['successful_attempts']}/{cell['attempts']}")
            print(f"release eligible: {report['release_eligible']}")
            print(f"report: {args.experiment_dir / 'matrix.md'}")
            return 0 if report['passed'] and (not args.require_release or report['release_eligible']) else 1
        policy = json.loads(args.gate.read_text(encoding="utf-8")) if args.gate else None
        if policy is not None:
            validate_policy(policy)
        if args.command == "compare":
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
            result = compare_reports(baseline, candidate)
            if policy is not None:
                # Recompute summaries, including for version-1 reports.
                before = make_report(baseline["cases"], baseline["mode"])
                after = make_report(candidate["cases"], candidate["mode"])
                result["gate"] = evaluate_gates(after, policy, baseline=before)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1 if result["regressed"] or result["removed"] or not result.get("gate", {"passed": True})["passed"] else 0
        cases = load_cases(args.cases, set(args.selected) if args.selected else None)
        cases = [case for case in cases if args.mode in case.get("modes", ["scripted", "live"])]
        if not cases:
            raise ValueError(f"no {args.mode} cases selected")
        default_model = args.model or ("ollama" if args.mode == "scripted" and args.config is None else None)
        environment = {**os.environ, **({"DEFAULT_MODEL": default_model} if default_model else {})}
        settings = (default_settings('scripted', environment)
                    if args.mode == 'scripted' and args.config is None and not environment.get('X_CLAW_CONFIG')
                    else Settings.load(args.config, environ=environment))
        if args.repeat < 1:
            raise ValueError("repeat must be a positive integer")
        if args.experiment_dir and args.experiment_dir.exists():
            raise ValueError("experiment directory already exists; choose a new directory")
        def print_case(item):
            print(f"{'PASS' if item['passed'] else 'FAIL'} {item['id']} #{item['repetition']} (chat={item['chat_duration_ms']} ms)", flush=True)
            for check in item['checks']:
                if not check['passed']:
                    print(f"  {check['name']}: {check['detail']}", flush=True)
        with tempfile.TemporaryDirectory(prefix="xclaw-experiment-") as directory:
            prompt_path = Path(directory) / "prompts"
            prompt_info = snapshot_prompts(prompt_path, args.prompt_dir)
            manifest = make_manifest(cases, settings, args.model, args.mode, args.repeat, prompt_info)
            results = asyncio.run(run_suite(cases, mode=args.mode, settings=settings, model=args.model,
                                           repeat=args.repeat, prompt_dir=prompt_path, on_result=print_case))
            report = make_report(results, args.mode, experiment=manifest)
            if policy is not None:
                report["gate"] = evaluate_gates(report, policy)
            if args.experiment_dir:
                args.experiment_dir.mkdir(parents=True)
                snapshot_prompts(args.experiment_dir / "prompts", prompt_path)
                (args.experiment_dir / "dataset.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                write_artifacts(args.experiment_dir, report)
        print(f"{report['passed']}/{report['total']} passed")
        if "gate" in report:
            print(f"gate: {'PASS' if report['gate']['passed'] else 'FAIL'}")
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"report: {args.output}")
        return 0 if report["passed"] == report["total"] and report.get("gate", {"passed": True})["passed"] else 1
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
