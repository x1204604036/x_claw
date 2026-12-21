"""Run offline or live evaluations and compare JSON reports."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from evals.cases import DEFAULT_CASES, load_cases
from evals.report import compare_reports, make_report
from evals.runner import run_suite
from x_claw.config.settings import Settings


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
    compare = commands.add_parser("compare", help="compare two saved reports")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "compare":
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
            result = compare_reports(baseline, candidate)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1 if result["regressed"] or result["removed"] else 0
        cases = load_cases(args.cases, set(args.selected) if args.selected else None)
        cases = [case for case in cases if args.mode in case.get("modes", ["scripted", "live"])]
        if not cases:
            raise ValueError(f"no {args.mode} cases selected")
        default_model = args.model or ("ollama" if args.mode == "scripted" and args.config is None else None)
        environment = {**os.environ, **({"DEFAULT_MODEL": default_model} if default_model else {})}
        settings = Settings.load(args.config, environ=environment)
        results = asyncio.run(run_suite(cases, mode=args.mode, settings=settings, model=args.model))
        report = make_report(results, args.mode)
        for item in results:
            print(f"{'PASS' if item['passed'] else 'FAIL'} {item['id']} ({item['duration_ms']} ms)")
            for check in item["checks"]:
                if not check["passed"]:
                    print(f"  {check['name']}: {check['detail']}")
        print(f"{report['passed']}/{report['total']} passed")
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"report: {args.output}")
        return 0 if report["passed"] == report["total"] else 1
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
