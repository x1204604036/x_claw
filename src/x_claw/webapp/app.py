"""Create the Web app from one explicit application service graph."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from ..providers import create_provider
from ..runtime import configure, initialize
from ..runtime.config import get_config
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
) -> FastAPI:
    configure(config_path, provider_factory=provider_factory)
    initialize()

    app = FastAPI(
        title="x_claw API",
        description="本地优先的单 Agent / 多 Agent 对话服务",
        version="0.3.0",
    )
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index() -> HTMLResponse:
        page = Path(__file__).parent.parent / "web" / "index.html"
        return HTMLResponse(page.read_text(encoding="utf-8"))

    app.include_router(build_catalog_router())
    app.include_router(build_records_router())
    app.include_router(build_knowledge_router())
    app.include_router(build_chat_router())
    return app
