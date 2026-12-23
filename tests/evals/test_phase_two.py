"""Business checks, flexible trajectories and release gates."""
import asyncio
import copy

from evals.cases import load_cases
from evals.runner import run_case


async def check_phase_two():
    case = {"id": "extract", "target": "memory_extraction", "input": "以后回答都尽量简洁",
            "model_responses": [{"content": '{"memories":[{"category":"preference","key":"回答长度","content":"回答尽量简洁","evidence":"回答都尽量简洁","scope":"global"}]}'}],
            "expect": {"response_json": True, "response_schema": "memory-extraction-v1",
                       "accepted_memories": {"count": 1, "items": [{"category": "preference", "scope": "global"}], "evidence_from_input": True},
                       "rejected_candidates": 0}}
    result = await run_case(case)
    assert result["passed"], result
    assert result["extraction_duration_ms"] >= result["model_duration_ms"]
    bad = copy.deepcopy(case)
    bad["model_responses"][0]["content"] = bad["model_responses"][0]["content"].replace("回答都尽量简洁", "invented evidence")
    result = await run_case(bad)
    assert not result["passed"] and any(c["name"] == "accepted_memories:count" and not c["passed"] for c in result["checks"])
    skipped = await run_case({"id": "temporary", "target": "memory_extraction", "input": "今天回答简洁一点",
                              "expect": {"accepted_memories": {"count": 0}, "skip_reason": "temporary_scope", "max_model_steps": 0}})
    assert skipped["passed"] and skipped["model_steps"] == 0 and skipped["model_duration_ms"] == 0

    trajectory = {"id": "trajectory", "input": "read then write", "files": {"in.txt": "x"},
                  "model_responses": [{"tool_calls": [{"name": "list_files", "arguments": {"path": "."}},
                                                       {"name": "read_file", "arguments": {"path": "in.txt"}},
                                                       {"name": "write_file", "arguments": {"path": "out.txt", "content": "x"}}]},
                                      {"content": "done"}],
                  "expect": {"required_tools": ["read_file", "write_file"], "forbidden_tools": ["delete_file"],
                             "tool_order": [["read_file", "write_file"]], "max_tool_steps": 3}}
    assert (await run_case(trajectory))["passed"]
    trajectory["expect"]["tool_order"] = [["write_file", "read_file"]]
    assert not (await run_case(trajectory))["passed"]

    from evals.gates import evaluate_gates
    from evals.report import make_report
    report = make_report([skipped], "scripted")
    assert evaluate_gates(report, {"min_success_rate": 1, "critical_cases": ["temporary"]})["passed"]
    assert not evaluate_gates(report, {"critical_cases": ["missing"]})["passed"]
    assert not evaluate_gates(report, {"min_schema_valid_rate": 1})["passed"]
    assert not evaluate_gates(report, {"min_attempts_per_case": 2})["passed"]
    failed_report = make_report([{**skipped, "passed": False}], "scripted")
    assert not evaluate_gates(failed_report, {"min_success_rate": 1})["passed"]
    for invalid in ({"min_success_rate": 2}, {"unknown": 1}, {"max_chat_duration_ms": -1}):
        try:
            evaluate_gates(report, invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid gate accepted: {invalid}")
    assert any(c.get("target") == "memory_extraction" for c in load_cases())
    print("evaluation business checks: ok")


if __name__ == "__main__":
    asyncio.run(check_phase_two())
