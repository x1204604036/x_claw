"""Prompt experiments must measure real outputs and retain every attempt."""
import asyncio
import json
import tempfile
from pathlib import Path

import httpx

from evals.runner import run_case, run_suite
from evals.report import make_report, compare_reports


async def check_phase_one() -> None:
    schema = {"type": "object", "required": ["count"], "properties": {"count": {"type": "integer"}},
              "additionalProperties": False}
    case = {"id": "json", "input": "Return JSON", "model_responses": [{"content": '{"count": 2}'}],
            "expect": {"response_json": True, "response_schema": schema}}
    good = await run_case(case)
    assert good["passed"], good
    for text in ('```json\n{"count":2}\n```', '{"count":"two"}', '{"count":NaN}', '{"count":1,"count":2}'):
        bad = await run_case({**case, "model_responses": [{"content": text}]})
        assert not bad["passed"], text
    results = await run_suite([case], repeat=3)
    assert len(results) == 3 and [item["repetition"] for item in results] == [1, 2, 3]
    assert len({item["run_id"] for item in results}) == 3
    assert all(item["case_duration_ms"] >= item["chat_duration_ms"] >= 0 for item in results)
    assert all(len(item["model_call_durations_ms"]) == 1 and item["model_duration_ms"] >= 0 for item in results)
    report = make_report(results, "scripted")
    assert report["summary"]["json_valid_rate"] == 1
    assert report["case_summary"]["json"]["attempts"] == 3
    candidate = make_report([results[0], {**results[1], "passed": False}, results[2]], "scripted")
    comparison = compare_reports(report, candidate)
    assert comparison["regressed"] == ["json"]
    assert comparison["metrics"]["json"]["success_rate_delta"] < 0
    try:
        await run_suite([case], repeat=0)
    except ValueError:
        pass
    else:
        raise AssertionError("zero repetitions accepted")

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "system.jinja2").write_text("CUSTOM PROMPT MARKER", encoding="utf-8")
        seen = []
        async def respond(request):
            seen.append(json.loads(request.content))
            await asyncio.sleep(0.02)
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"count":2}'}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            from tests.config.loader import load_test_settings
            live = await run_case(case, mode="live", settings=load_test_settings({}), prompt_dir=root, model_client_override=client)
        assert live["passed"] and live["model_duration_ms"] >= 15
        assert "CUSTOM PROMPT MARKER" in json.dumps(seen)

    print("evaluation experiments: ok")


if __name__ == "__main__":
    asyncio.run(check_phase_one())
