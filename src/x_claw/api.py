from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agents import AgentRegistry
from .cli import _build_tool_registry, _execute_turn, _multi_run
from .config import AppConfig
from .observability import write_audit_event, write_system_event
from .providers import (
    ConcurrencyLimitedProvider,
    RetryingProvider,
    create_provider,
)
from .storage import (
    AgentTaskStore,
    ApprovalNotPending,
    ApprovalStore,
    Database,
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from .tools import ToolPolicy

_LIVE_EVENT_TYPES = {
    "run.started",
    "model.selected",
    "context.prepared",
    "model.requested",
    "model.stream.started",
    "model.stream.completed",
    "model.stream.failed",
    "model.stream.cancelled",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "tool.cancelled",
    "tool.approval.granted",
    "tool.approval.denied",
    "approval.required",
    "agent.planning.started",
    "agent.planning.completed",
    "agent.task.created",
    "agent.task.started",
    "agent.task.completed",
    "agent.task.failed",
    "agent.worker.cancelled",
    "agent.delegation.completed",
    "agent.synthesis.started",
    "agent.synthesis.stream.started",
    "agent.synthesis.stream.completed",
    "agent.synthesis.stream.cancelled",
    "run.completed",
    "run.cancelled",
    "run.failed",
    "budget.prepared",
    "budget.usage",
    "budget.exceeded",
    "agent.phase.changed",
    "multi_agent.budget.prepared",
    "multi_agent.budget.allocated",
    "multi_agent.budget.usage",
    "multi_agent.budget.exceeded",
}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    agent: str | None = None
    provider: str | None = None
    model: str | None = None


class MultiRunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    supervisor: str = "supervisor"
    workers: list[str] | None = None
    provider: str | None = None
    model: str | None = None


class RuntimeServices:
    def __init__(self, config: AppConfig, provider_factory=create_provider) -> None:
        self.config = config
        self.database = Database(config.workspace / "x_claw.db")
        self.database.initialize()
        self.sessions = SessionStore(self.database)
        self.runs = RunStore(self.database)
        self.memories = create_memory_store(config, self.database)
        self.summaries = SummaryStore(self.database)
        self.tasks = AgentTaskStore(self.database)
        self.approvals = ApprovalStore(self.database)
        self.agents = AgentRegistry(config.agents.values())
        self._provider_factory = provider_factory
        self._provider_gates: dict[str, asyncio.Semaphore] = {}
        self.active_requests: dict[str, asyncio.Task] = {}

    def provider(self, config: AppConfig, name=None, *, model=None):
        provider_name = (name or config.default_provider).lower()
        canonical_name = (
            "openai"
            if provider_name in {"openai-compatible", "remote"}
            else provider_name
        )
        selected_model = config.resolve_model(canonical_name, model)
        provider = self._provider_factory(config, name, model=selected_model)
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
        default_config = config.providers.get(config.default_provider)
        return {
            "status": "ok",
            "default_provider": config.default_provider,
            "default_model": default_config.model if default_config else None,
            "default_agent": config.default_agent,
            "active_requests": len(services.active_requests),
        }

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        default_config = config.providers.get(config.default_provider)
        return {
            "default_provider": config.default_provider,
            "default_model": default_config.model if default_config else None,
            "providers": [
                {
                    "name": name,
                    "default_model": provider.model,
                    "models": list(provider.models),
                }
                for name, provider in config.providers.items()
            ],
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
    async def list_memories(
        scope: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            memories = services.memories.list(
                scope=scope,
                session_id=session_id,
            )
            pending = services.memories.pending(
                scope=scope,
                session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "memories": memories,
            "pending": pending,
            "search_profile": services.memories.search_profile(),
        }

    @app.get("/v1/memories/search")
    async def search_memories(
        q: str,
        limit: int = 5,
        scope: str = "shared",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            results = services.memories.search(
                q,
                limit=max(1, min(limit, 50)),
                scope=scope,
                session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "query": q,
            "scope": scope,
            "session_id": session_id,
            "search_profile": services.memories.search_profile(),
            "results": [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "importance": item.importance,
                    "score": item.score,
                    "keyword_score": item.keyword_score,
                    "vector_score": item.vector_score,
                    "importance_score": item.importance_score,
                    "recency_score": item.recency_score,
                    "source_session_id": item.source_session_id,
                    "source_run_id": item.source_run_id,
                }
                for item in results
            ],
        }

    @app.post("/v1/memories/candidates/{candidate_id}/approve")
    async def approve_memory(candidate_id: str) -> dict[str, Any]:
        try:
            memory = services.memories.approve(candidate_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        write_audit_event(
            config.workspace / "logs",
            "memory.candidate.approved",
            {"candidate_id": candidate_id, "memory_id": memory["id"]},
            session_id=memory["source_session_id"],
            run_id=memory["source_run_id"],
        )
        return {"memory": memory}

    @app.post("/v1/memories/candidates/{candidate_id}/reject")
    async def reject_memory(candidate_id: str) -> dict[str, Any]:
        try:
            candidate = services.memories.reject(candidate_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        write_audit_event(
            config.workspace / "logs",
            "memory.candidate.rejected",
            {"candidate_id": candidate_id},
            session_id=candidate["session_id"],
            run_id=candidate["run_id"],
        )
        return {"candidate": candidate}

    @app.delete("/v1/memories/{memory_id}")
    async def forget_memory(memory_id: str) -> dict[str, Any]:
        try:
            memory = services.memories.forget(memory_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        write_audit_event(
            config.workspace / "logs",
            "memory.forgotten",
            {"memory_id": memory_id},
            session_id=memory["source_session_id"],
            run_id=memory["source_run_id"],
        )
        memory.pop("embedding_json", None)
        return {"memory": memory}

    @app.get("/v1/approvals")
    async def list_approvals(
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return {"approvals": services.approvals.list(status=status, limit=limit)}

    @app.post("/v1/approvals/{approval_id}/approve")
    async def approve_tool(approval_id: str) -> dict[str, Any]:
        try:
            approval = services.approvals.approve(approval_id)
        except KeyError as exc:
            raise HTTPException(404, "审批不存在") from exc
        except ApprovalNotPending as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"approval": approval}

    @app.post("/v1/approvals/{approval_id}/reject")
    async def reject_tool(approval_id: str) -> dict[str, Any]:
        try:
            approval = services.approvals.reject(approval_id)
        except KeyError as exc:
            raise HTTPException(404, "审批不存在") from exc
        except ApprovalNotPending as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"approval": approval}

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
        tasks = services.tasks.list_for_root(root_run_id)
        return {
            "run": run,
            "children": services.runs.children(run_id),
            "tasks": tasks,
            "worker_metrics": [
                {
                    "task_id": task["id"],
                    "assigned_agent": task["assigned_agent"],
                    "status": task["status"],
                    "error": task["error"],
                    "child_run_id": task["child_run_id"],
                    "metrics": (
                        services.runs.metrics(task["child_run_id"])
                        if task["child_run_id"]
                        else None
                    ),
                }
                for task in tasks
            ],
            "metrics": services.runs.metrics(
                run_id,
                include_children=root_run_id == run_id,
            ),
            "events": services.runs.events(run_id),
        }

    @app.get("/v1/requests/{request_id}/events")
    async def request_events(
        request_id: str,
        after_id: int = 0,
    ) -> dict[str, Any]:
        runs = services.runs.runs_for_request(request_id)
        if not runs and request_id not in services.active_requests:
            raise HTTPException(404, "Request 不存在")
        events = services.runs.events_for_request(
            request_id,
            after_id=after_id,
        )
        return {
            "request_id": request_id,
            "events": events,
            "cursor": events[-1]["id"] if events else after_id,
            "running": request_id in services.active_requests,
            "runs": runs,
        }

    async def execute_chat(
        body: ChatRequest,
        request_id: str,
        stream_handler=None,
        event_listener=None,
    ):
        spec = services.agents.get(body.agent or config.default_agent)
        provider_name = body.provider or spec.provider
        provider = services.provider(
            config,
            provider_name,
            model=(
                body.model
                or (spec.model if provider_name == spec.provider else None)
            ),
        )
        session_id = services.sessions.ensure(
            body.session_id,
            title=body.message[:80],
        )
        approval_handler = _web_approval_handler(
            services,
            config,
            request_id,
            event_listener,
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
            event_listener=event_listener,
            approval_handler=approval_handler,
            interaction_source="web",
        )

    @app.post("/v1/chat")
    async def chat(body: ChatRequest) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "endpoint": "/v1/chat",
                "mode": "single_agent",
                "streaming": False,
                "message_chars": len(body.message),
                "agent": body.agent or config.default_agent,
            },
            source="web",
            session_id=body.session_id,
            request_id=request_id,
            provider=body.provider,
            model=body.model,
        )
        task = services.track(request_id, execute_chat(body, request_id))
        try:
            result = await task
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except asyncio.CancelledError:
            raise HTTPException(409, "请求已取消")
        except Exception as exc:
            raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc
        write_system_event(
            config.workspace / "logs",
            "response.formatting.started",
            {"format": "json", "streaming": False},
            source="web",
            session_id=result.session_id,
            run_id=result.run_id,
            request_id=request_id,
        )
        payload = _turn_payload(services, result, request_id)
        write_system_event(
            config.workspace / "logs",
            "response.returned",
            {
                "format": "json",
                "answer_chars": len(result.answer),
                "response_keys": list(payload),
            },
            source="web",
            session_id=result.session_id,
            run_id=result.run_id,
            request_id=request_id,
        )
        return payload

    @app.post("/v1/chat/stream")
    async def chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
        request_id = uuid.uuid4().hex
        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "endpoint": "/v1/chat/stream",
                "mode": "single_agent",
                "streaming": True,
                "message_chars": len(body.message),
                "agent": body.agent or config.default_agent,
            },
            source="web",
            session_id=body.session_id,
            request_id=request_id,
            provider=body.provider,
            model=body.model,
        )

        async def events():
            yield _sse({"type": "request", "request_id": request_id})
            session_id = services.sessions.ensure(
                body.session_id,
                title=body.message[:80],
            )
            yield _sse({"type": "session", "session_id": session_id})
            streamed_body = body.model_copy(update={"session_id": session_id})
            write_system_event(
                config.workspace / "logs",
                "response.streaming.started",
                {"format": "sse"},
                source="web",
                session_id=session_id,
                request_id=request_id,
            )
            channel, handle_delta, event_listener, detach = _stream_channel(
                config.stream_queue_maxsize
            )

            task = services.track(
                request_id,
                execute_chat(
                    streamed_body,
                    request_id,
                    handle_delta,
                    event_listener,
                ),
            )
            async for event in _relay_stream(
                request,
                services,
                request_id,
                task,
                channel,
                detach=detach,
            ):
                yield event
            status = (
                "detached"
                if not task.done()
                else "cancelled"
                if task.cancelled()
                else "failed"
                if task.exception() is not None
                else "completed"
            )
            write_system_event(
                config.workspace / "logs",
                "response.streaming.closed",
                {"format": "sse", "status": status},
                source="web",
                session_id=session_id,
                request_id=request_id,
            )

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/multi-run")
    async def multi_run(body: MultiRunRequest) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "endpoint": "/v1/multi-run",
                "mode": "multi_agent",
                "streaming": False,
                "message_chars": len(body.message),
                "supervisor": body.supervisor,
                "worker_count": len(body.workers or []),
            },
            source="web",
            session_id=body.session_id,
            request_id=request_id,
            provider=body.provider,
            model=body.model,
        )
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
                supervisor_provider=body.provider,
                supervisor_model=body.model,
                interaction_source="web",
                request_id=request_id,
                print_output=False,
                web_approval_handler=_web_approval_handler(
                    services,
                    config,
                    request_id,
                    None,
                ),
            ),
        )
        try:
            result = await task
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except asyncio.CancelledError:
            raise HTTPException(409, "请求已取消")
        except Exception as exc:
            raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc
        write_system_event(
            config.workspace / "logs",
            "response.formatting.started",
            {"format": "json", "streaming": False},
            source="web",
            session_id=result.session_id,
            run_id=result.run_id,
            request_id=request_id,
        )
        payload = _turn_payload(services, result, request_id)
        write_system_event(
            config.workspace / "logs",
            "response.returned",
            {
                "format": "json",
                "answer_chars": len(result.answer),
                "response_keys": list(payload),
            },
            source="web",
            session_id=result.session_id,
            run_id=result.run_id,
            request_id=request_id,
        )
        return payload

    @app.post("/v1/multi-run/stream")
    async def multi_run_stream(
        body: MultiRunRequest,
        request: Request,
    ) -> StreamingResponse:
        request_id = uuid.uuid4().hex
        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "endpoint": "/v1/multi-run/stream",
                "mode": "multi_agent",
                "streaming": True,
                "message_chars": len(body.message),
                "supervisor": body.supervisor,
                "worker_count": len(body.workers or []),
            },
            source="web",
            session_id=body.session_id,
            request_id=request_id,
            provider=body.provider,
            model=body.model,
        )

        async def events():
            yield _sse({"type": "request", "request_id": request_id})
            session_id = services.sessions.ensure(
                body.session_id,
                title=f"multi: {body.message[:72]}",
            )
            yield _sse({"type": "session", "session_id": session_id})
            streamed_body = body.model_copy(update={"session_id": session_id})
            write_system_event(
                config.workspace / "logs",
                "response.streaming.started",
                {"format": "sse"},
                source="web",
                session_id=session_id,
                request_id=request_id,
            )
            channel, handle_delta, event_listener, detach = _stream_channel(
                config.stream_queue_maxsize
            )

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
                    supervisor_provider=streamed_body.provider,
                    supervisor_model=streamed_body.model,
                    interaction_source="web",
                    request_id=request_id,
                    print_output=False,
                    stream_handler=handle_delta,
                    event_listener=event_listener,
                    web_approval_handler=_web_approval_handler(
                        services,
                        config,
                        request_id,
                        event_listener,
                    ),
                ),
            )
            async for event in _relay_stream(
                request,
                services,
                request_id,
                task,
                channel,
                detach=detach,
            ):
                yield event
            status = (
                "detached"
                if not task.done()
                else "cancelled"
                if task.cancelled()
                else "failed"
                if task.exception() is not None
                else "completed"
            )
            write_system_event(
                config.workspace / "logs",
                "response.streaming.closed",
                {"format": "sse", "status": status},
                source="web",
                session_id=session_id,
                request_id=request_id,
            )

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
        "logs": {
            "system": str(result.log_path),
            "model_calls": (
                str(result.model_log_path) if result.model_log_path else None
            ),
        },
        "metrics": services.runs.metrics(result.run_id, include_children=True),
    }


def _stream_channel(maxsize: int):
    channel: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
    state = {"detached": False}

    async def handle_delta(delta: str) -> None:
        # Awaiting a bounded queue applies backpressure to the provider stream.
        if not state["detached"]:
            await channel.put({"type": "chunk", "content": delta})

    def event_listener(
        event_type: str,
        payload: dict[str, Any],
        step: int | None,
        run_id: str,
    ) -> None:
        if event_type not in _LIVE_EVENT_TYPES:
            return
        if state["detached"]:
            return
        try:
            channel.put_nowait(
                {
                    "type": "run_event",
                    "event": event_type,
                    "payload": payload,
                    "step": step,
                    "run_id": run_id,
                }
            )
        except asyncio.QueueFull:
            # Text chunks are lossless; transient UI status events may be dropped.
            pass

    def detach() -> None:
        state["detached"] = True

    return channel, handle_delta, event_listener, detach


def _web_approval_handler(
    services: RuntimeServices,
    config: AppConfig,
    request_id: str,
    event_listener,
):
    async def handle(tool_name, arguments, context) -> bool:
        approval = services.approvals.create(
            request_id=request_id,
            session_id=context.session_id,
            run_id=context.run_id,
            tool_call_id=context.tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=config.approval_timeout_seconds,
        )
        if event_listener is not None:
            event_listener(
                "approval.required",
                {
                    "approval_id": approval["id"],
                    "tool_call_id": context.tool_call_id,
                    "tool_name": tool_name,
                    "arguments": arguments,
                    "expires_at": approval["expires_at"],
                },
                None,
                context.run_id,
            )
        return await services.approvals.wait(
            approval["id"],
            config.approval_timeout_seconds,
        )

    return handle


async def _relay_stream(
    request: Request,
    services: RuntimeServices,
    request_id: str,
    task: asyncio.Task,
    channel: asyncio.Queue[dict[str, Any]],
    *,
    detach=None,
):
    partial_output = False
    try:
        while not task.done() or not channel.empty():
            if await request.is_disconnected():
                if detach is not None:
                    detach()
                return
            try:
                item = await asyncio.wait_for(channel.get(), timeout=0.1)
            except TimeoutError:
                continue
            partial_output = partial_output or item.get("type") == "chunk"
            yield _sse(item)
        result = await task
    except asyncio.CancelledError:
        if task.cancelled():
            yield _sse({"type": "cancelled", "request_id": request_id})
            return
        raise
    except Exception as exc:
        yield _sse(
            {
                "type": "error",
                "request_id": request_id,
                "error": type(exc).__name__,
                "message": str(exc),
                "partial": partial_output,
            }
        )
        return
    finally:
        if not task.done() and detach is None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
    payload = _turn_payload(services, result, request_id)
    yield _sse({"type": "done", **payload})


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
