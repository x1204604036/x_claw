"""Create the Web app from one explicit application service graph."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from ..bootstrap import ApplicationServices, build_application
from ..providers import create_provider
from .middleware import RequestLoggingMiddleware
from .routers import (
    build_catalog_router,
    build_chat_router,
    build_knowledge_router,
    build_records_router,
)


def create_app(
    config_path: str | Path | None = None,
    *,
    provider_factory=create_provider,
    services: ApplicationServices | None = None,
) -> FastAPI:
    if services is not None and config_path is not None:
        raise ValueError("services 与 config_path 不能同时传入")
    services = services or build_application(
        config_path,
        provider_factory=provider_factory,
    )

    app = FastAPI(
        title="x_claw API",
        description="本地优先的单 Agent / 多 Agent 对话服务",
        version="0.3.0",
    )
    app.state.services = services
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index() -> HTMLResponse:
        page = Path(__file__).parent.parent / "web" / "index.html"
        return HTMLResponse(page.read_text(encoding="utf-8"))

    app.include_router(
        build_catalog_router(
            config=services.config,
            agents=services.agents,
            tools=services.tools,
            request_tasks=services.request_tasks,
        )
    )
    app.include_router(
        build_records_router(
            agent_tasks=services.agent_tasks,
            approvals=services.approvals,
            memories=services.memories,
            request_tasks=services.request_tasks,
            runs=services.runs,
            sessions=services.sessions,
            inbox=services.inbox,
        )
    )
    app.include_router(
        build_knowledge_router(
            repository=services.knowledge_repository,
            indexer=services.knowledge_indexer,
            retriever=services.knowledge_retriever,
        )
    )
    app.include_router(
        build_chat_router(
            config=services.config,
            conversations=services.conversations,
            request_tasks=services.request_tasks,
            sessions=services.sessions,
            inbox=services.inbox,
            approvals=services.approvals,
            runs=services.runs,
        )
    )
    return app
