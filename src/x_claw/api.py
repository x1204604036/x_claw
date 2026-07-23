from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agents import AgentRegistry
from .cli import _build_tool_registry, _execute_turn, _multi_run
from .config import AppConfig
from .providers import (
    ConcurrencyLimitedProvider,
    RetryingProvider,
    create_provider,
)
from .storage import (
    AgentTaskStore,
    Database,
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
)
from .tools import ToolPolicy


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    agent: str | None = None
    provider: str | None = None


class MultiRunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    supervisor: str = "supervisor"
    workers: list[str] | None = None


class RuntimeServices:
    def __init__(self, config: AppConfig, provider_factory=create_provider) -> None:
        self.config = config
        self.database = Database(config.workspace / "x_claw.db")
        self.database.initialize()
        self.sessions = SessionStore(self.database)
        self.runs = RunStore(self.database)
        self.memories = MemoryStore(self.database)
        self.summaries = SummaryStore(self.database)
        self.tasks = AgentTaskStore(self.database)
        self.agents = AgentRegistry(config.agents.values())
        self._provider_factory = provider_factory
        self._provider_gates: dict[str, asyncio.Semaphore] = {}
        self.active_requests: dict[str, asyncio.Task] = {}

    def provider(self, config: AppConfig, name=None, *, model=None):
        provider = self._provider_factory(config, name, model=model)
        gate = self._provider_gates.setdefault(
            provider.name,
            asyncio.Semaphore(max(1, config.provider_max_concurrency)),
        )
        if isinstance(provider, RetryingProvider):
            return RetryingProvider(
                ConcurrencyLimitedProvider(provider.provider, gate),
                max_retries=provider.max_retries,
                base_delay_seconds=provider.base_delay_seconds,
                max_delay_seconds=provider.max_delay_seconds,
            )
        return ConcurrencyLimitedProvider(provider, gate)

    def track(self, request_id: str, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine, name=f"http-request:{request_id}")
        self.active_requests[request_id] = task
        task.add_done_callback(lambda _task: self.active_requests.pop(request_id, None))
        return task

    def cancel(self, request_id: str) -> bool:
        task = self.active_requests.get(request_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True


def create_app(
    config_path: str | Path | None = None,
    *,
    provider_factory=create_provider,
) -> FastAPI:
    config = AppConfig.load(config_path)
    services = RuntimeServices(config, provider_factory)
    app = FastAPI(
        title="x_claw API",
        description="本地优先的单 Agent / 多 Agent Runtime",
        version="0.2.0",
    )
    app.state.services = services

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        page = Path(__file__).with_name("web") / "index.html"
        return HTMLResponse(page.read_text(encoding="utf-8"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "default_provider": config.default_provider,
            "default_agent": config.default_agent,
            "active_requests": len(services.active_requests),
        }

    @app.get("/v1/agents")
    async def list_agents() -> dict[str, Any]:
        return {
            "default": config.default_agent,
            "agents": [
                {
                    "name": item.name,
                    "description": item.description,
                    "provider": item.provider,
                    "model": item.model,
                    "memory_scope": item.memory_scope,
                    "tools": item.tools,
                    "skills": item.skills,
                }
                for item in services.agents.list()
            ],
        }

    @app.get("/v1/tools")
    async def list_tools() -> dict[str, Any]:
        tools = _build_tool_registry()
        policy = ToolPolicy(config.tool_policy)
        return {
            "tools": [
                {
                    "name": schema["name"],
                    "description": schema["description"],
                    "policy": policy.action_for(schema["name"]),
                }
                for schema in tools.schemas()
            ]
        }

    @app.get("/v1/memories")
    async def list_memories() -> dict[str, Any]:
        return {
            "memories": services.memories.list(),
            "pending": services.memories.pending(),
        }

    @app.get("/v1/sessions")
    async def list_sessions(limit: int = 30) -> dict[str, Any]:
        rows = [
            row for row in services.sessions.list() if ":task:" not in row["id"]
        ][: max(1, min(limit, 100))]
        return {"sessions": rows}

    @app.post("/v1/sessions")
    async def create_session() -> dict[str, str]:
        session_id = services.sessions.ensure(title="Web 新对话")
        return {"session_id": session_id}

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        rows = services.sessions.message_rows(session_id)
        if not rows and not any(
            row["id"] == session_id for row in services.sessions.list()
        ):
            raise HTTPException(404, "Session 不存在")
        return {
            "session_id": session_id,
            "messages": [
                {
                    "role": row["role"],
                    "content": row["content"] or "",
                    "created_at": row["created_at"],
                    "run_id": row["run_id"],
                }
                for row in rows
                if row["role"] in {"user", "assistant"}
            ],
        }

    @app.get("/v1/runs")
    async def list_runs(
        limit: int = 20,
        status: str | None = None,
        agent: str | None = None,
    ) -> dict[str, Any]:
        rows = services.runs.list(limit=limit, status=status, agent_name=agent)
        return {
            "runs": [
                {
                    **row,
                    "metrics": services.runs.metrics(
                        row["id"],
                        include_children=row.get("root_run_id") == row["id"],
                    ),
                }
                for row in rows
            ]
        }

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str) -> dict[str, Any]:
        run = services.runs.get(run_id)
        if not run:
            raise HTTPException(404, "Run 不存在")
        root_run_id = run.get("root_run_id") or run_id
        return {
            "run": run,
            "children": services.runs.children(run_id),
            "tasks": services.tasks.list_for_root(root_run_id),
            "metrics": services.runs.metrics(
                run_id,
                include_children=root_run_id == run_id,
            ),
            "events": services.runs.events(run_id),
        }

    async def execute_chat(
        body: ChatRequest,
        request_id: str,
        stream_handler=None,
    ):
        spec = services.agents.get(body.agent or config.default_agent)
        provider_name = body.provider or spec.provider
        provider = services.provider(
            config,
            provider_name,
            model=spec.model if provider_name == spec.provider else None,
        )
        session_id = services.sessions.ensure(
            body.session_id,
            title=body.message[:80],
        )
        return await _execute_turn(
            config,
            services.sessions,
            services.runs,
            provider,
            session_id,
            body.message,
            memory_store=services.memories,
            summary_store=services.summaries,
            agent_spec=spec,
            request_id=request_id,
            stream_handler=stream_handler,
        )

    @app.post("/v1/chat")
    async def chat(body: ChatRequest) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        task = services.track(request_id, execute_chat(body, request_id))
        try:
            result = await task
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except asyncio.CancelledError:
            raise HTTPException(409, "请求已取消")
        except Exception as exc:
            raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc
        return _turn_payload(services, result, request_id)

    @app.post("/v1/chat/stream")
    async def chat_stream(body: ChatRequest) -> StreamingResponse:
        request_id = uuid.uuid4().hex

        async def events():
            yield _sse({"type": "request", "request_id": request_id})
            session_id = services.sessions.ensure(
                body.session_id,
                title=body.message[:80],
            )
            yield _sse({"type": "session", "session_id": session_id})
            streamed_body = body.model_copy(update={"session_id": session_id})
            chunks: asyncio.Queue[str] = asyncio.Queue()

            async def handle_delta(delta: str) -> None:
                await chunks.put(delta)

            task = services.track(
                request_id,
                execute_chat(streamed_body, request_id, handle_delta),
            )
            try:
                while not task.done() or not chunks.empty():
                    try:
                        chunk = await asyncio.wait_for(chunks.get(), timeout=0.1)
                    except TimeoutError:
                        continue
                    yield _sse({"type": "chunk", "content": chunk})
                result = await task
            except asyncio.CancelledError:
                yield _sse({"type": "cancelled", "request_id": request_id})
                return
            except Exception as exc:
                yield _sse(
                    {
                        "type": "error",
                        "request_id": request_id,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                )
                return
            payload = _turn_payload(services, result, request_id)
            yield _sse({"type": "done", **payload})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/multi-run")
    async def multi_run(body: MultiRunRequest) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        task = services.track(
            request_id,
            _multi_run(
                config,
                services.sessions,
                services.runs,
                services.memories,
                services.summaries,
                services.tasks,
                services.agents,
                body.message,
                body.session_id,
                body.supervisor,
                body.workers,
                services.provider,
                request_id=request_id,
                print_output=False,
            ),
        )
        try:
            result = await task
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except asyncio.CancelledError:
            raise HTTPException(409, "请求已取消")
        except Exception as exc:
            raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc
        return _turn_payload(services, result, request_id)

    @app.post("/v1/multi-run/stream")
    async def multi_run_stream(body: MultiRunRequest) -> StreamingResponse:
        request_id = uuid.uuid4().hex

        async def events():
            yield _sse({"type": "request", "request_id": request_id})
            session_id = services.sessions.ensure(
                body.session_id,
                title=f"multi: {body.message[:72]}",
            )
            yield _sse({"type": "session", "session_id": session_id})
            streamed_body = body.model_copy(update={"session_id": session_id})
            chunks: asyncio.Queue[str] = asyncio.Queue()

            async def handle_delta(delta: str) -> None:
                await chunks.put(delta)

            task = services.track(
                request_id,
                _multi_run(
                    config,
                    services.sessions,
                    services.runs,
                    services.memories,
                    services.summaries,
                    services.tasks,
                    services.agents,
                    streamed_body.message,
                    streamed_body.session_id,
                    streamed_body.supervisor,
                    streamed_body.workers,
                    services.provider,
                    request_id=request_id,
                    print_output=False,
                    stream_handler=handle_delta,
                ),
            )
            try:
                while not task.done() or not chunks.empty():
                    try:
                        chunk = await asyncio.wait_for(chunks.get(), timeout=0.1)
                    except TimeoutError:
                        continue
                    yield _sse({"type": "chunk", "content": chunk})
                result = await task
            except asyncio.CancelledError:
                yield _sse({"type": "cancelled", "request_id": request_id})
                return
            except Exception as exc:
                yield _sse(
                    {
                        "type": "error",
                        "request_id": request_id,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                )
                return
            payload = _turn_payload(services, result, request_id)
            yield _sse({"type": "done", **payload})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.delete("/v1/requests/{request_id}")
    async def cancel_request(request_id: str) -> dict[str, Any]:
        if not services.cancel(request_id):
            raise HTTPException(404, "运行中的请求不存在")
        return {"request_id": request_id, "status": "cancelling"}

    return app


def _turn_payload(services: RuntimeServices, result, request_id: str) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "session_id": result.session_id,
        "run_id": result.run_id,
        "answer": result.answer,
        "metrics": services.runs.metrics(result.run_id, include_children=True),
    }


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def run() -> None:
    parser = argparse.ArgumentParser(description="启动 x_claw Web 服务")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    import uvicorn

    uvicorn.run(
        create_app(args.config),
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    run()
