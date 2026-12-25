"""Evaluate the production extractor without background queue timing."""
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from evals.checks import evaluate
from evals.experiment import snapshot_prompts
from evals.observation import ObservedRegistry, evaluating
from x_claw.context.builder import ContextBuilder
from x_claw.memory.extractor import MemoryExtractor
from x_claw.observability.tracing import safe_data
from x_claw.prompts.renderer import PromptRenderer


async def run_memory_case(case, mode, base, model, prompt_dir, client_override, transport_factory, accounting=None):
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="xclaw-memory-eval-") as directory:
        root = Path(directory)
        settings = replace(base, model_io_log_file=root / "model.log")
        snapshot_prompts(root / "prompts", prompt_dir)
        prompts = PromptRenderer(root / "prompts")
        client = httpx.AsyncClient(transport=transport_factory(case, [])) if mode == "scripted" else client_override
        registry = ObservedRegistry(settings, client)
        registry.accounting = accounting
        extractor = MemoryExtractor(registry, ContextBuilder(settings, prompts), prompts, settings.memory_extract_timeout_seconds)
        diagnostics, accepted, error = {}, [], None
        token = evaluating.set(True)
        extraction_started = time.perf_counter()
        try:
            accepted = await extractor.extract(model, settings.models[model], case["input"], case.get("existing_memories", []), diagnostics=diagnostics)
        except Exception as exc:
            error = type(exc).__name__
        finally:
            duration = round((time.perf_counter() - extraction_started) * 1000, 3)
            evaluating.reset(token)
            try:
                await registry.aclose()
            finally:
                if mode == "scripted":
                    await client.aclose()
        raw = (registry.calls[-1].get("answer") or {}).get("content", "") if registry.calls else ""
        steps = [{"kind": "model", "name": model, "status": "failed" if call["error"] else "succeeded"}
                 for call in registry.calls]
        # This is an evaluation-local trace, not a persisted application Run.
        trace = {"id": uuid.uuid4().hex, "status": "failed" if error else "succeeded", "steps": steps}
        checks = evaluate(case, 500 if error else 200, {"content": raw}, trace, root, registry.calls)

        def check(name, passed, detail="business expectation did not match"):
            checks.append({"name": name, "passed": bool(passed), "detail": "" if passed else detail})
        expected = case["expect"]
        check("extraction_error", error == expected.get("extraction_error"), f"got {error}")
        if "skip_reason" in expected:
            check("skip_reason", diagnostics.get("skip_reason") == expected["skip_reason"])
        if "rejected_candidates" in expected:
            check("rejected_candidates", diagnostics.get("rejected_candidates", 0) == expected["rejected_candidates"])
        rule = expected.get("accepted_memories", {})
        if "count" in rule:
            check("accepted_memories:count", len(accepted) == rule["count"], f"got {len(accepted)}")
        remaining = list(accepted)
        for index, wanted in enumerate(rule.get("items", [])):
            match = next((item for item in remaining if all(item.get(key) == value for key, value in wanted.items())), None)
            check(f"accepted_memories:item:{index}", match is not None)
            if match is not None:
                remaining.remove(match)
        if rule.get("evidence_from_input"):
            check("accepted_memories:evidence", all(item["evidence"] and item["evidence"] in case["input"] for item in accepted))
        passed = all(c["passed"] for c in checks)
        result = {"id": case["id"], "target": "memory_extraction", "mode": mode, "model": model,
                  "passed": passed, "checks": checks, "run_id": None,
                  "failure_trace": safe_data({"evaluation_trace": trace, "diagnostics": diagnostics, "accepted": accepted}) if not passed else None,
                  "extraction_duration_ms": duration, "chat_duration_ms": None,
                  "model_steps": len(steps), "tool_steps": 0,
                  "model_duration_ms": round(sum(call["duration_ms"] for call in registry.calls), 3),
                  "model_call_durations_ms": [call["duration_ms"] for call in registry.calls],
                  "diagnostics": safe_data(diagnostics)}
    result["case_duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    result["duration_ms"] = result["case_duration_ms"]
    return result
