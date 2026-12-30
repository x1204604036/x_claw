"""Execute each evaluation against an isolated XClaw application."""
import asyncio
import json
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from x_claw.config.settings import Settings
from x_claw.web.app import create_app
from x_claw.prompts.renderer import PromptRenderer
from x_claw.observability.tracing import safe_text

from evals.checks import evaluate
from evals.observation import ObservedRegistry, evaluating
from evals.experiment import snapshot_prompts


def default_settings(mode, environ=None):
    # Scripted tapes must not inherit paid/network services or a machine's
    # deliberately tiny Ollama allocation from the production defaults.
    environment = {**(environ or {}), 'DEFAULT_MODEL': 'ollama'}
    if mode == 'scripted':
        environment.update(SEARCH_ENABLED='false', KNOWLEDGE_ENABLED='false',
                           DEFAULT_EMBEDDING='none', OLLAMA_CONTEXT_WINDOW_TOKENS='8192')
    return Settings.load(environ=environment)


def _scripted_transport(case: dict[str, Any], requests: list[dict[str, Any]]) -> httpx.MockTransport:
    responses = case.get("model_responses", [])

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        index = len(requests) - 1
        if index >= len(responses):
            return httpx.Response(500, json={"error": "evaluation model responses exhausted"})
        item = responses[index]
        if "http_status" in item:
            return httpx.Response(item["http_status"], json={"error": item.get("error", "scripted failure")})
        message: dict[str, Any] = {"role": "assistant", "content": item.get("content")}
        if "tool_calls" in item:
            message["tool_calls"] = [
                {"id": f"eval-{index}-{number}", "type": "function", "function": {
                    "name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                }}
                for number, call in enumerate(item["tool_calls"])
            ]
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.MockTransport(respond)


async def run_case(case: dict[str, Any], *, mode: str = "scripted", settings: Settings | None = None,
                   model: str | None = None, model_client_override: httpx.AsyncClient | None = None,
                   prompt_dir: Path | None = None, accounting=None) -> dict[str, Any]:
    case_started = time.perf_counter()
    if mode not in {"scripted", "live"}:
        raise ValueError(f"unknown evaluation mode: {mode}")
    if mode not in case.get("modes", ["scripted", "live"]):
        raise ValueError(f"case {case['id']} does not support {mode} mode")
    base = settings or default_settings(mode)
    if mode == 'scripted':
        # Existing response tapes describe legacy calls. Task orchestration has
        # dedicated scenario tests with explicit planning/review responses.
        base = replace(base, task=replace(base.task, enabled=False))
    selected_model = model or base.default_model
    if selected_model not in base.models or not base.models[selected_model].api_key:
        raise ValueError(f"model unavailable: {selected_model}")
    target = case.get("target", "agent")
    if target in {'prompt', 'unified_extraction'}:
        from evals.prompt import run_prompt_case
        return await run_prompt_case(case, mode, base, selected_model, prompt_dir, model_client_override, _scripted_transport, accounting=accounting)
    if target == 'persona':
        from evals.persona import run_persona_case
        return await run_persona_case(case, mode, base, selected_model, prompt_dir, model_client_override, _scripted_transport, accounting=accounting)
    if target == "memory_extraction":
        from evals.memory import run_memory_case
        return await run_memory_case(case, mode, base, selected_model, prompt_dir, model_client_override, _scripted_transport, accounting=accounting)
    if target != "agent":
        raise ValueError(f"unknown evaluation target: {target}")
    with tempfile.TemporaryDirectory(prefix="xclaw-eval-") as directory:
        root = Path(directory)
        tool_root = root / "tools"
        tool_root.mkdir()
        for name, content in case.get("files", {}).items():
            path = tool_root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        isolated = replace(base, default_model=selected_model, tool_root=tool_root,
                           skill_learning_enabled=False, persona_learning_enabled=False, memory_learning_enabled=False,
                           database=root / "sessions.db", log_file=root / "app.log",
                           model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        requests: list[dict[str, Any]] = []
        model_client = httpx.AsyncClient(transport=_scripted_transport(case, requests)) if mode == "scripted" else model_client_override
        registry = ObservedRegistry(isolated, model_client)
        snapshot_prompts(root / "prompts", prompt_dir)
        app = create_app(isolated, registry, prompts=PromptRenderer(root / "prompts"), accounting=accounting)
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://eval") as client:
                    session_id = (await client.post("/api/sessions")).json()["session_id"]
                    store = app.state.sessions.store
                    for turn in case.get("history", []):
                        key = str(uuid.uuid4())
                        request = await store.begin_request(session_id, key)
                        await store.complete(session_id, request["id"], key, turn["user"], selected_model,
                                             {"content": turn["assistant"], "steps": 1, "tool_calls": []})
                    for memory in case.get("memories", []):
                        await app.state.memories.upsert("local", memory["category"], memory["key"], memory["content"])
                    chat_started = time.perf_counter()
                    token = evaluating.set(True)
                    try:
                        response = await client.post(f"/api/sessions/{session_id}/chat", json={
                            "client_message_id": str(uuid.uuid4()), "model": selected_model, "content": case["input"], "acceptance": case.get('acceptance', {}),
                        })
                    finally:
                        evaluating.reset(token)
                    chat_duration = round((time.perf_counter() - chat_started) * 1000, 3)
                    body = response.json()
                    runs = (await client.get(f"/api/sessions/{session_id}/runs")).json()["runs"]
                    run = (await client.get(f"/api/sessions/{session_id}/runs/{runs[0]['id']}")).json() if runs else None
                    requests = registry.calls
                    checks = evaluate(case, response.status_code, body, run, tool_root, requests)
                    passed = all(check["passed"] for check in checks)
                    result = {
                        "id": case["id"], "mode": mode, "model": selected_model, "target": target,
                        "passed": passed, "checks": checks,
                        "run_id": run["id"] if run else None,
                        "usage": await registry.accounting.summary(run['id']) if run else None,
                        "failure_trace": run if not passed else None,
                        "chat_duration_ms": chat_duration,
                        "model_duration_ms": round(sum(call["duration_ms"] for call in registry.calls), 3),
                        "model_call_durations_ms": [call["duration_ms"] for call in registry.calls],
                        "model_steps": len([step for step in run["steps"] if step["kind"] == "model"]) if run else 0,
                        "tool_steps": len([step for step in run["steps"] if step["kind"] == "tool"]) if run else 0,
                    }
        finally:
            if mode == "scripted" and model_client is not None:
                await model_client.aclose()
    result["case_duration_ms"] = round((time.perf_counter() - case_started) * 1000, 3)
    result["duration_ms"] = result["case_duration_ms"]
    return result


async def run_suite(cases: list[dict[str, Any]], *, mode: str = "scripted", settings: Settings | None = None,
                    model: str | None = None, repeat: int = 1, prompt_dir: Path | None = None,
                    on_result=None) -> list[dict[str, Any]]:
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise ValueError("repeat must be a positive integer")
    results = []
    with tempfile.TemporaryDirectory(prefix="xclaw-prompts-") as directory:
        from x_claw.memory.store import SessionStore
        from x_claw.models.accounting import Accounting
        shared_store = SessionStore(Path(directory)/'accounting.db')
        await shared_store.initialize()
        shared = Accounting(shared_store, settings or default_settings(mode))
        prompt_path = Path(directory)/'prompts'
        snapshot_prompts(prompt_path, prompt_dir)
        for case in cases:
            for repetition in range(1, repeat + 1):
                started = time.perf_counter()
                try:
                    result = await run_case(case, mode=mode, settings=settings, model=model, prompt_dir=prompt_path, accounting=shared)
                except Exception as exc:
                    result = {"id": case["id"], "mode": mode, "model": model, "passed": False,
                              "checks": [{"name": "execution", "passed": False, "detail": safe_text(f"{type(exc).__name__}: {exc}")}],
                              "run_id": None, "failure_trace": None, "duration_ms": None,
                              "case_duration_ms": round((time.perf_counter() - started) * 1000, 3),
                              "chat_duration_ms": None, "model_duration_ms": None,
                              "model_call_durations_ms": [], "model_steps": 0, "tool_steps": 0}
                result["repetition"] = repetition
                results.append(result)
                if on_result is not None:
                    on_result(result)
    return results
