"""Evaluation cases must be isolated, deterministic, and explain failures."""
import json
import tempfile
from pathlib import Path

import httpx

from evals.cases import load_cases
from evals.report import compare_reports, make_report
from evals.runner import run_case, run_suite


async def check_evals() -> None:
    cases = load_cases()
    assert len(cases) == 10
    results = await run_suite(cases)
    report = make_report(results, "scripted")
    assert report["passed"] == report["total"] == 10, results
    assert all(item["failure_trace"] is None for item in results)
    assert all(item["duration_ms"] >= 0 for item in results)
    assert all(item['run_id'] for item, case in zip(results, cases) if case.get('target', 'agent') == 'agent')

    mismatch = {"id": "wrong-file", "input": "写文件", "model_responses": [
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "out.txt", "content": "actual"}}]},
        {"content": "done"}], "expect": {"files": {"out.txt": {"equals": "expected"}}}}
    failed = await run_case(mismatch)
    assert not failed["passed"] and failed["failure_trace"] is not None
    assert failed["failure_trace"]["steps"][-1]["kind"] == "model"
    assert any(check["name"] == "file_equals:out.txt" and not check["passed"] for check in failed["checks"])
    isolated = {"id": "isolated", "input": "检查文件", "model_responses": [{"content": "没有文件"}],
                "expect": {"files": {"out.txt": {"absent": True}}, "tool_names": []}}
    assert (await run_case(isolated))["passed"]

    live_case = {"id": "live-path", "input": "问好", "model_responses": [{"content": "scripted"}],
                 "expect": {"response_contains": ["live reply"], "tool_names": []}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "live reply"}}]}))) as live_client:
        from tests.config.loader import load_test_settings
        live = await run_case(live_case, mode="live", settings=load_test_settings({}), model_client_override=live_client)
    assert live["passed"] and live["mode"] == "live"

    baseline = make_report([{"id": "a", "passed": True, "model_steps": 1, "tool_steps": 0, "duration_ms": 10.0}], "scripted")
    candidate = make_report([{"id": "a", "passed": False, "model_steps": 2, "tool_steps": 1, "duration_ms": 12.0}], "scripted")
    comparison = compare_reports(baseline, candidate)
    assert comparison["regressed"] == ["a"] and comparison["metrics"]["a"]["model_steps_delta"] == 1
    try:
        compare_reports(baseline, make_report([], "live"))
    except ValueError as exc:
        assert "different modes" in str(exc)
    else:
        raise AssertionError("different evaluation modes compared")

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "one.json").write_text(json.dumps({"id": "unsafe", "input": "x", "files": {"../escape": "bad"}, "expect": {"tool_names": []}}))
        try:
            load_cases(root)
        except ValueError as exc:
            assert "safe relative paths" in str(exc)
        else:
            raise AssertionError("unsafe fixture path accepted")

    print("evaluations: ok")


if __name__ == "__main__":
    import asyncio
    asyncio.run(check_evals())
