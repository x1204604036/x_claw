"""Application assembly and lifecycle."""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
import logging
import time
import uuid

from x_claw.agent.react import Agent
from x_claw.web.routes import router
from x_claw.config.settings import Settings
from x_claw.logging.setup import setup_logging
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools


logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, models: ModelRegistry | None = None) -> FastAPI:
    settings = settings or Settings.load()
    settings.validate()
    setup_logging(settings.log_file)
    registry = models or ModelRegistry(settings)
    tools = FileTools(settings.tool_root)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("startup models=%s", ",".join(item["name"] for item in registry.available()))
        yield
        await registry.aclose()
        logger.info("shutdown")

    app = FastAPI(title="x_claw", lifespan=lifespan)
    app.state.settings = settings
    app.state.models = registry
    app.state.agent = Agent(registry, tools, settings.max_steps, settings.agent_timeout_seconds)

    @app.middleware("http")
    async def log_interaction(request: Request, call_next):
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:12]
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
            raise
        logger.info("request_id=%s method=%s path=%s status=%s elapsed_ms=%.1f", request_id, request.method, request.url.path, response.status_code, (time.monotonic() - started) * 1000)
        response.headers["X-Request-ID"] = request_id
        return response

    app.include_router(router)
    return app


app = create_app()
