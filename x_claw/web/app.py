"""Application assembly and lifecycle."""
from contextlib import AsyncExitStack, asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import asyncio
import logging
import time
import uuid

from x_claw.agent.react import Agent
from x_claw.web.routes import router, STATIC_DIR
from x_claw.web.sessions import router as session_router
from x_claw.web.memories import router as memory_router
from x_claw.web.file_skills import router as skill_router
from x_claw.skills.filesystem import FileSkills, register_clock
from x_claw.skills.learning_store import LearningStore
from x_claw.skills.learner import SkillLearner
from x_claw.skills.worker import SkillWorker
from x_claw.skills.jobs import SkillJobStore
from x_claw.persona.store import PersonaStore
from x_claw.persona.extractor import PersonaExtractor
from x_claw.persona.worker import PersonaWorker
from x_claw.persona.jobs import PersonaJobs
from x_claw.web.persona import router as persona_router
from x_claw.config.settings import Settings
from x_claw.logging.setup import setup_logging, setup_request_flow_logging
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import register_file_tools
from x_claw.tools.registry import ToolRegistry
from x_claw.tools.search import TavilyTools, register_search_tools
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.service import SessionService
from x_claw.memory.embedding import EmbeddingClient
from x_claw.memory.semantic import SemanticMemory
from x_claw.memory.unified import UnifiedExtractor
from x_claw.memory.worker import MemoryWorker
from x_claw.prompts.renderer import PromptRenderer
from x_claw.observability.tracing import http_request_id
from x_claw.models.accounting import Accounting
from x_claw.operations import StateOwnership, Admission
from x_claw.scheduling import ScheduleStore, ScheduleWorker
from x_claw.web.schedules import router as schedule_router
from x_claw.web.knowledge import router as knowledge_router
from x_claw.knowledge.store import KnowledgeStore
from x_claw.knowledge.service import KnowledgeService
from x_claw.knowledge.tools import register_knowledge_tools


logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, models: ModelRegistry | None = None,
               *, prompts: PromptRenderer | None = None, accounting=None) -> FastAPI:
    settings = settings or Settings.load()
    settings.validate()
    app_logger = setup_logging(settings.log_file)
    flow_logger = setup_request_flow_logging(settings.request_flow_log_file)
    log_handlers = [(owner, handler) for owner in (app_logger, flow_logger) for handler in owner.handlers]
    registry = models or ModelRegistry(settings)
    tools = ToolRegistry()
    register_file_tools(tools, settings.tool_root, protected_paths=[settings.persona_root])
    search = TavilyTools(settings.search, settings.max_tool_result_bytes) if settings.search.enabled else None
    if search:
        register_search_tools(tools, search)
    store = SessionStore(settings.database)
    registry.accounting = accounting or Accounting(store, settings)
    memories = LongTermMemoryStore(settings.database)
    embedder = EmbeddingClient(settings.embedding) if settings.embedding else None
    semantic = SemanticMemory(memories, embedder, min_similarity=settings.embedding.min_similarity,
                              query_timeout_seconds=settings.embedding.query_timeout_seconds) if embedder else None
    knowledge = KnowledgeService(KnowledgeStore(store, settings.knowledge), settings.knowledge, embedder)
    if settings.knowledge.enabled:
        register_knowledge_tools(tools, knowledge)
    prompts = prompts or PromptRenderer()
    context = ContextBuilder(settings, prompts)
    def profile_fits(text):
        # Match ContextBuilder.fit: each model measures the profile in its own
        # token units, against its own allocation, including message overhead.
        return all(context.estimate([{'role': 'system', 'content': text}], [], config)
                   <= int(context.input_budget(config) * settings.persona_budget_ratio)
                   for config in settings.models.values())
    persona = PersonaStore(settings.persona_root, store, prompts=prompts, prompt_fits=profile_fits)
    agent = Agent(registry, tools, settings.max_steps, settings.agent_timeout_seconds, prompts,
                  reflection=settings.reflection, task=settings.task)
    skills = FileSkills(settings.tool_root)
    register_clock(tools)
    if settings.skills_enabled:
        skills.register_tools(tools)
    sessions = SessionService(store, context, agent, registry, settings,
                              memories=memories, semantic=semantic,
                              skill_retriever=skills if settings.skills_enabled else None,
                              persona=persona if settings.persona_enabled else None)
    persona_worker = PersonaWorker(persona, PersonaExtractor(registry, settings, prompts), settings) if settings.persona_enabled and settings.persona_learning_enabled else None
    sessions.persona_worker = persona_worker
    # One inference owns both new outbox branches. PersonaWorker only drains legacy tasks.
    sessions.extractor = UnifiedExtractor(registry, settings, prompts)
    sessions.memory_worker = MemoryWorker(memories, sessions.extractor, settings,
                                         persona=persona if persona_worker else None)
    learning_store = LearningStore(store, skills)
    skill_worker = None
    if settings.skills_enabled and settings.skill_learning_enabled:
        skill_worker = SkillWorker(learning_store,
                                   SkillLearner(learning_store, tools, registry, settings, prompts), settings)
    sessions.skill_worker = skill_worker

    def close_logs():
        try:
            logger.info("shutdown")
        finally:
            for owner, handler in log_handlers:
                owner.removeHandler(handler)
                handler.close()

    async def stop_background(tasks):
        app.state.ready = False
        for worker in (persona_worker, skill_worker, sessions.memory_worker, semantic):
            if worker:
                worker.stop()
        # Cancel all workers together. SQLite calls drain their threads before
        # propagating cancellation, so ownership remains held until writes settle.
        for task in tasks:
            task.cancel()
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                    logger.error('background worker failed', exc_info=(type(result), result, result.__traceback__))

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as resources:
            resources.callback(close_logs)
            resources.push_async_callback(registry.aclose)
            if search:
                resources.push_async_callback(search.aclose)
            if embedder:
                resources.push_async_callback(embedder.aclose)
            resources.enter_context(StateOwnership(settings))
            tasks = []
            app.state.background_tasks = tasks
            resources.push_async_callback(stop_background, tasks)
            await store.initialize()
            from x_claw.agent.runtime import recover_runs
            await recover_runs(store)
            await memories.initialize()
            if settings.knowledge.enabled:
                await knowledge.store.initialize()
                tasks.append(asyncio.create_task(knowledge.run()))
            if settings.persona_enabled:
                await persona.initialize()
            await store.cleanup(settings.retention_days)
            async def cleanup_loop():
                while True:
                    await asyncio.sleep(3600)
                    await store.cleanup(settings.retention_days)
            tasks.append(asyncio.create_task(cleanup_loop()))
            sessions.memory_worker.start()
            tasks.append(asyncio.create_task(sessions.memory_worker.run()))
            if skill_worker:
                tasks.append(asyncio.create_task(skill_worker.run()))
            if persona_worker:
                tasks.append(asyncio.create_task(persona_worker.run()))
            if semantic:
                tasks.append(asyncio.create_task(semantic.run()))
            app.state.ready = True
            logger.info("startup models=%s", ",".join(item["name"] for item in registry.available()))
            yield

    @asynccontextmanager
    async def scheduled_lifespan(app):
        async with lifespan(app):
            await app.state.schedules.initialize()
            await app.state.schedules.recover()
            schedule_tasks = [asyncio.create_task(app.state.schedule_worker.dispatch_loop()),
                              asyncio.create_task(app.state.schedule_worker.run())]
            app.state.background_tasks.extend(schedule_tasks)
            try:
                yield
            finally:
                for task in schedule_tasks:
                    task.cancel()
                await asyncio.gather(*schedule_tasks, return_exceptions=True)

    app = FastAPI(title="x_claw", lifespan=scheduled_lifespan)
    app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
    app.state.ready = False
    app.state.background_tasks = []
    app.state.admission = Admission(settings.max_concurrent_requests)
    app.state.schedules = ScheduleStore(store)
    app.state.schedule_worker = ScheduleWorker(app.state.schedules, sessions, skills, settings, app.state.admission)
    app.state.settings = settings
    app.state.knowledge = knowledge
    app.state.models = registry
    app.state.agent = agent
    app.state.sessions = sessions
    app.state.memories = memories
    app.state.skills = skills
    app.state.skill_jobs = SkillJobStore(learning_store)
    app.state.persona = persona
    app.state.persona_jobs = PersonaJobs(persona)

    @app.middleware("http")
    async def log_interaction(request: Request, call_next):
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:12]
        context_token = http_request_id.set(request_id)
        limited = request.method == 'POST' and (request.url.path == '/api/chat' or request.url.path.endswith(('/chat', '/resume')))
        admitted = False
        try:
            if limited:
                admitted = app.state.admission.enter()
                if not admitted:
                    return JSONResponse(status_code=503, content={'detail': 'Server busy; retry later'}, headers={'Retry-After': '1'})
            response = await call_next(request)
        except Exception:
            logger.exception("request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
            raise
        finally:
            if admitted:
                app.state.admission.leave()
            http_request_id.reset(context_token)
        logger.info("request_id=%s method=%s path=%s status=%s elapsed_ms=%.1f", request_id, request.method, request.url.path, response.status_code, (time.monotonic() - started) * 1000)
        response.headers["X-Request-ID"] = request_id
        return response

    app.include_router(router)
    app.include_router(persona_router)
    app.include_router(session_router)
    app.include_router(memory_router)
    app.include_router(skill_router)
    app.include_router(schedule_router)
    app.include_router(knowledge_router)
    return app
