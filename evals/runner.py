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
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app

from evals.checks import evaluate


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
                   model: str | None = None, model_client_override: httpx.AsyncClient | None = None) -> dict[str, Any]:
    if mode not in {"scripted", "live"}:
        raise ValueError(f"unknown evaluation mode: {mode}")
    if mode not in case.get("modes", ["scripted", "live"]):
        raise ValueError(f"case {case['id']} does not support {mode} mode")
    base = settings or Settings.load(environ={"DEFAULT_MODEL": "ollama"})
    selected_model = model or base.default_model
    if selected_model not in base.models or not base.models[selected_model].api_key:
        raise ValueError(f"model unavailable: {selected_model}")
    with tempfile.TemporaryDirectory(prefix="xclaw-eval-") as directory:
        root = Path(directory)
        tool_root = root / "tools"
        tool_root.mkdir()
        for name, content in case.get("files", {}).items():
            path = tool_root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        isolated = replace(base, default_model=selected_model, tool_root=tool_root,
                           database=root / "sessions.db", log_file=root / "app.log",
                           model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        requests: list[dict[str, Any]] = []
        model_client = httpx.AsyncClient(transport=_scripted_transport(case, requests)) if mode == "scripted" else model_client_override
        registry = ModelRegistry(isolated, model_client)
        app = create_app(isolated, registry)
        started = time.perf_counter()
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
                    response = await client.post(f"/api/sessions/{session_id}/chat", json={
                        "client_message_id": str(uuid.uuid4()), "model": selected_model, "content": case["input"],
                    })
                    body = response.json()
                    runs = (await client.get(f"/api/sessions/{session_id}/runs")).json()["runs"]
                    run = (await client.get(f"/api/sessions/{session_id}/runs/{runs[0]['id']}")).json() if runs else None
                    if mode == "live" and run:
                        requests = [{"messages": step["input"].get("messages", [])} for step in run["steps"]
                                    if step["kind"] == "model" and isinstance(step.get("input"), dict)]
                    checks = evaluate(case, response.status_code, body, run, tool_root, requests)
                    passed = all(check["passed"] for check in checks)
                    return {
                        "id": case["id"], "mode": mode, "model": selected_model,
                        "passed": passed, "checks": checks,
                        "run_id": run["id"] if run else None,
                        "failure_trace": run if not passed else None,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "model_steps": len([step for step in run["steps"] if step["kind"] == "model"]) if run else 0,
                        "tool_steps": len([step for step in run["steps"] if step["kind"] == "tool"]) if run else 0,
                    }
        finally:
            if mode == "scripted" and model_client is not None:
                await model_client.aclose()


async def run_suite(cases: list[dict[str, Any]], *, mode: str = "scripted", settings: Settings | None = None,
                    model: str | None = None) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        try:
            results.append(await run_case(case, mode=mode, settings=settings, model=model))
        except Exception as exc:
            results.append({"id": case["id"], "mode": mode, "model": model, "passed": False,
                            "checks": [{"name": "execution", "passed": False, "detail": f"{type(exc).__name__}: {exc}"}],
                            "run_id": None, "failure_trace": None, "duration_ms": None, "model_steps": 0, "tool_steps": 0})
    return results
