# Explicit Chat Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Runtime/Container facade with directly imported, named service instances and make the HTTP-to-ReAct conversation path explicit.

**Architecture:** `dependencies.py` initializes one process-wide application graph. Routes explicitly resolve Session and history, ConversationService explicitly resolves intent, Agent, model and memory, and ConversationTurn explicitly instantiates ReActAgent. Request cancellation remains a named RequestTaskService.

**Tech Stack:** Python 3.12, FastAPI, asyncio, SQLite, standard logging, unittest

**Spec:** `docs/superpowers/specs/2026-08-23-explicit-chat-flow-design.md`

## Global Constraints

- One Python process hosts one x_claw application configuration.
- Business modules must not access dependencies through `runtime` or `container` facades.
- Request-local values remain explicit local variables.
- Existing JSONL formats, Beijing timestamps, code locations and thread safety remain compatible.
- Use test-first changes and preserve all supported Web capabilities.

---

### Task 1: Named dependency graph and request task service

**Files:**
- Create: `src/x_claw/dependencies.py`
- Create: `src/x_claw/application/request_tasks.py`
- Modify: `src/x_claw/webapp/app.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Produces: `initialize_dependencies(config_path=None, provider_factory=create_provider)` and named module values `config`, `session_service`, `run_service`, `memory_store`, `summary_service`, `agent_task_store`, `approval_service`, `agent_service`, `model_service`, `tool_service`, `memory_service`, `conversation_service`, `request_task_service`.
- Produces: `RequestTaskService.create(request_id, awaitable) -> asyncio.Task`, `cancel(request_id) -> bool`, `contains(request_id) -> bool`.

- [ ] Add failing tests proving named dependencies exist and RequestTaskService tracks, completes and cancels tasks.
- [ ] Run `python -m unittest tests.test_webapp_architecture -v` and confirm missing imports fail.
- [ ] Implement the dependency initializer and RequestTaskService with explicit fields and no generic container.
- [ ] Update `create_app()` to call `initialize_dependencies()` before router use.
- [ ] Run the focused tests and confirm they pass.

### Task 2: Logger independence from Runtime

**Files:**
- Modify: `src/x_claw/observability/loggers.py`
- Modify: `src/x_claw/observability/recorder.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Produces: `configure_logging(log_dir: Path) -> LoggingManager`.
- `system_logger`, `audit_logger`, and `model_logger` resolve the configured manager directly.

- [ ] Add a failing test that configures logging without initializing Runtime and writes through `system_logger`.
- [ ] Run the focused test and confirm the Runtime lookup failure.
- [ ] Implement a locked default LoggingManager and remove Runtime imports from logger proxies.
- [ ] Run logging, persistence and middleware tests.

### Task 3: Explicit Web chat and cancellation flow

**Files:**
- Modify: `src/x_claw/webapp/routers/chat.py`
- Modify: `src/x_claw/webapp/utils/streaming.py`
- Modify: `src/x_claw/webapp/middleware.py`
- Test: `tests/test_api.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Consumes: named dependency instances and `RequestTaskService`.
- Produces: explicit handler locals `session_id`, `history`, `command`, `task`, `result`.

- [ ] Add failing architecture and API tests for no `runtime.`, new Session response, history forwarding and cancellation.
- [ ] Run focused tests and confirm failures identify the old facade.
- [ ] Rewrite JSON and SSE handlers to import named services at execution time and spell out each step.
- [ ] Replace cancellation and stream relay access with `request_task_service`, `run_service`, `approval_service` and `config`.
- [ ] Run all Web API tests.

### Task 4: Explicit ConversationService orchestration

**Files:**
- Modify: `src/x_claw/application/conversation.py`
- Modify: `src/x_claw/application/context.py`
- Modify: `src/x_claw/application/turn.py`
- Test: `tests/test_webapp_architecture.py`
- Test: `tests/test_multiturn.py`

**Interfaces:**
- `ConversationService.chat(command, history, request_id, ...) -> TurnResult`.
- Produces visible locals `intent`, `agent`, `provider_name`, `model_name`, `provider`, `memory_context`, `conversation`, `result`.
- Produces `ConversationTurn(...).execute() -> TurnResult`.

- [ ] Add failing tests for intent routing, explicit Agent override and history reuse through the new API.
- [ ] Run focused tests and confirm the old `run_chat`/Runtime flow fails expectations.
- [ ] Implement explicit named dependency imports and ConversationTurn construction.
- [ ] Move context loading to use the history already supplied by the route without re-querying SessionStore.
- [ ] Run conversation, context, memory and API tests.

### Task 5: Name and expose the ReAct loop explicitly

**Files:**
- Create: `src/x_claw/core/react.py`
- Modify: `src/x_claw/core/runtime.py`
- Modify: `src/x_claw/application/turn.py`
- Test: `tests/test_agent_loop.py`
- Test: `tests/test_tool_runtime_integration.py`

**Interfaces:**
- Produces: `ReActAgent.run(query, history, observer, system_prompt, stream_handler)`.
- Compatibility: `AgentRuntime = ReActAgent` in `core/runtime.py` only.

- [ ] Change Agent loop tests to import and instantiate `ReActAgent`, and run them to confirm the class is missing.
- [ ] Move the current loop implementation to `core/react.py` without behavioral changes.
- [ ] In ConversationTurn use `react_agent = ReActAgent(...)`; never assign an Agent loop to a variable named runtime.
- [ ] Run Agent, Tool, budget and provider tests.

### Task 6: Replace remaining business facades and simplify CLI

**Files:**
- Modify: `src/x_claw/webapp/routers/catalog.py`
- Modify: `src/x_claw/webapp/routers/records.py`
- Modify: `src/x_claw/application/multi_agent.py`
- Modify: `src/x_claw/cli.py`
- Modify: `src/x_claw/api.py`
- Delete: `src/x_claw/runtime/context.py`
- Delete: `src/x_claw/runtime/providers.py`
- Delete: `src/x_claw/runtime/__init__.py`
- Delete: `src/x_claw/container.py`
- Delete: `src/x_claw/services.py`
- Test: `tests/test_webapp_architecture.py`
- Test: `tests/test_cli_multi_agent.py`

**Interfaces:**
- Catalog and records routes directly import named services.
- Multi-Agent orchestration directly imports named stores and model_service.
- The installed `x-claw` command only starts the Web application.

- [ ] Add a failing repository architecture test that rejects `runtime.` and `runtime.container` outside the compatibility `core/runtime.py` module.
- [ ] Run the architecture test and capture current violations.
- [ ] Replace remaining facade access, simplify CLI, and remove obsolete facade files.
- [ ] Move CLI behavior tests to application entry points where necessary.
- [ ] Run architecture, CLI compatibility and multi-Agent tests.

### Task 7: Documentation and complete verification

**Files:**
- Modify: `README.md`
- Modify: `docs/codebase-guide.md`
- Modify: `docs/getting-started.md`

**Interfaces:**
- Documents the exact Middleware → Route → Session/History → Conversation → Intent/Agent → ReAct flow.

- [ ] Update diagrams, directory tree and code examples to use named dependencies and explicit variables.
- [ ] Run `python -m unittest discover -s tests -v` and require zero failures.
- [ ] Run `python -m compileall -q src tests`.
- [ ] Run `git diff --check`.
- [ ] Search production code for forbidden business-facade access and confirm only the deliberate `core/runtime.py` compatibility alias remains.
