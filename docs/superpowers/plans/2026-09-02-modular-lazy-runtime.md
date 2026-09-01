# Modular Lazy Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the central `ApplicationServices` composition root with directly importable, lazily resolved runtime instances grouped by domain.

**Architecture:** A small thread-safe lifecycle registry stores startup configuration and caches focused domain runtime records. Each domain exports typed lazy proxies while its builder receives concrete upstream dependencies; request-specific state remains explicit and local.

**Tech Stack:** Python 3.12+, dataclasses, threading, FastAPI, unittest

**Spec:** `docs/superpowers/specs/2026-09-02-modular-lazy-runtime-design.md`

## Global Constraints

- Importing runtime instance modules must not read configuration or connect to the database.
- Long-lived services may be process-global; request and run state must remain local.
- Runtime initialization order is config → storage → memory/retrieval/agents/providers → tools → application.
- Business code may import focused domain instances but must not receive a complete service container.
- Historical multiple-application isolation tests may be rewritten or removed.

---

### Task 1: Runtime lifecycle and lazy proxy

**Files:**
- Create: `src/x_claw/runtime/__init__.py`
- Create: `src/x_claw/runtime/lifecycle.py`
- Create: `src/x_claw/runtime/proxy.py`
- Create: `tests/test_runtime_lifecycle.py`

**Interfaces:**
- Produces: `configure(config_path=None, *, provider_factory=create_provider) -> None`
- Produces: `initialize() -> None`, `is_initialized() -> bool`, `reset() -> None`
- Produces: `resolve_domain(name: str, builder: Callable[[RuntimeSettings], T]) -> T`
- Produces: `LazyProxy[T](name: str, resolver: Callable[[], T])`

- [ ] **Step 1: Add lifecycle tests**

```python
def test_lazy_proxy_does_not_resolve_during_import_or_repr(): ...
def test_first_attribute_access_resolves_once(): ...
def test_configure_after_resolution_requires_reset(): ...
def test_failed_resolution_is_not_cached(): ...
```

- [ ] **Step 2: Run the focused tests and confirm missing-module failure**

Run: `python -m unittest tests.test_runtime_lifecycle -v`
Expected: FAIL because `x_claw.runtime` does not exist.

- [ ] **Step 3: Implement the lifecycle coordinator and generic proxy**

Use a re-entrant lock, cache by domain name, track the active resolution stack,
and delegate `__getattr__` from `LazyProxy` to its resolved target. `repr()` must
remain side-effect-free.

- [ ] **Step 4: Run focused tests**

Run: `python -m unittest tests.test_runtime_lifecycle -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/x_claw/runtime tests/test_runtime_lifecycle.py
git commit -m "feat: add lazy runtime lifecycle"
```

### Task 2: Domain storage, memory, retrieval, agent, model and tool runtimes

**Files:**
- Create: `src/x_claw/storage/runtime.py`
- Create: `src/x_claw/memory/runtime.py`
- Create: `src/x_claw/retrieval/runtime.py`
- Create: `src/x_claw/agents/runtime.py`
- Create: `src/x_claw/providers/runtime.py`
- Create: `src/x_claw/tools/runtime.py`
- Modify: each corresponding package `__init__.py`
- Create: `tests/test_domain_runtime.py`

**Interfaces:**
- Produces: immutable `StorageRuntime`, `MemoryRuntime`, `RetrievalRuntime`, `AgentRuntime`, `ProviderRuntime`, and `ToolRuntime` records.
- Produces direct imports: `database`, `sessions`, `runs`, `summaries`, `approvals`, `agent_tasks`, `memories`, `memory_context`, `knowledge_repository`, `knowledge_indexer`, `knowledge_retriever`, `agents`, `models`, and `tools`.

- [ ] **Step 1: Write domain runtime tests**

```python
def test_importing_domain_instances_does_not_create_workspace(): ...
def test_storage_instances_share_one_database(): ...
def test_retrieval_and_tools_share_one_retriever(): ...
def test_reset_rebuilds_instances_for_new_config(): ...
```

- [ ] **Step 2: Run focused tests and confirm missing runtime modules**

Run: `python -m unittest tests.test_domain_runtime -v`
Expected: FAIL on the first missing domain runtime import.

- [ ] **Step 3: Implement builders and lazy exports in dependency order**

Each runtime file defines its frozen record, `_build(settings)` function,
`get_runtime()` resolver, and focused `LazyProxy` exports. Builders resolve
upstream runtimes to concrete objects before constructing downstream services.

- [ ] **Step 4: Run domain and existing storage/provider tests**

Run: `python -m unittest tests.test_domain_runtime tests.test_memory tests.test_retrieval tests.test_providers -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/x_claw/storage src/x_claw/memory src/x_claw/retrieval src/x_claw/agents src/x_claw/providers src/x_claw/tools tests/test_domain_runtime.py
git commit -m "refactor: expose lazy domain runtime instances"
```

### Task 3: Application runtime and direct Router imports

**Files:**
- Create: `src/x_claw/application/runtime.py`
- Modify: `src/x_claw/application/__init__.py`
- Modify: `src/x_claw/webapp/routers/catalog.py`
- Modify: `src/x_claw/webapp/routers/records.py`
- Modify: `src/x_claw/webapp/routers/knowledge.py`
- Modify: `src/x_claw/webapp/routers/chat.py`
- Modify: `src/x_claw/webapp/routers/__init__.py`
- Create: `tests/test_application_runtime.py`

**Interfaces:**
- Produces direct imports: `routing`, `request_tasks`, `inbox`, `turn_executor`, `multi_agent_executor`, and `conversations`.
- Router factories become `build_catalog_router()`, `build_records_router()`, `build_knowledge_router()`, and `build_chat_router()` with no long-lived service parameters.

- [ ] **Step 1: Test the complete lazy Agent lifecycle**

```python
def test_conversations_resolves_complete_runtime_once(): ...
def test_router_factories_need_no_service_arguments(): ...
```

- [ ] **Step 2: Run the tests and confirm failure**

Run: `python -m unittest tests.test_application_runtime -v`
Expected: FAIL because the application runtime and zero-argument Router factories do not exist.

- [ ] **Step 3: Build application services from concrete domain runtimes**

Move the `RoutingService`, `RequestTaskService`, `AgentInbox`, `TurnExecutor`,
`MultiAgentExecutor`, and `ConversationService` assembly from `bootstrap.py` into
`application/runtime.py`, then change Routers to import only their focused runtime
instances.

- [ ] **Step 4: Run application and Router tests**

Run: `python -m unittest tests.test_application_runtime tests.test_webapp_architecture -v`
Expected: PASS after updating architecture assertions to the new import boundary.

- [ ] **Step 5: Commit**

```bash
git add src/x_claw/application src/x_claw/webapp/routers tests/test_application_runtime.py tests/test_webapp_architecture.py
git commit -m "refactor: use domain runtimes in application flow"
```

### Task 4: Migrate Web and CLI entry points

**Files:**
- Modify: `src/x_claw/webapp/app.py`
- Modify: `src/x_claw/api.py`
- Modify: `src/x_claw/cli.py`
- Modify: `tests/test_api.py`
- Modify: `tests/test_cli_multi_agent.py`

**Interfaces:**
- `create_app(config_path=None, *, provider_factory=create_provider) -> FastAPI` configures the runtime and creates zero-argument Routers.
- Tests inspect focused runtime imports rather than `app.state.services`.

- [ ] **Step 1: Rewrite entry-point expectations for process runtime ownership**

Replace `app.state.services.runs` and similar access with focused imports such as
`from x_claw.storage.runtime import runs`; reset and configure the runtime in test
setup/teardown when configurations differ.

- [ ] **Step 2: Run API and CLI tests to expose old composition-root usage**

Run: `python -m unittest tests.test_api tests.test_cli_multi_agent -v`
Expected: FAIL until entry points stop calling `build_application()`.

- [ ] **Step 3: Migrate entry points**

Call `configure()` before Router construction, resolve the application runtime
through direct imports, and remove `app.state.services` as a service locator.

- [ ] **Step 4: Run API and CLI suites**

Run: `python -m unittest tests.test_api tests.test_cli_multi_agent -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/x_claw/webapp/app.py src/x_claw/api.py src/x_claw/cli.py tests/test_api.py tests/test_cli_multi_agent.py
git commit -m "refactor: start app through lazy domain runtimes"
```

### Task 5: Remove composition root and document the readable lifecycle

**Files:**
- Delete: `src/x_claw/bootstrap.py`
- Delete or reduce: `src/x_claw/dependencies.py`
- Replace: `tests/test_bootstrap.py`
- Modify: `docs/codebase-guide.md`
- Modify: `README.md`

**Interfaces:**
- Public documentation demonstrates domain instance imports and `configure()`.
- No production source imports `bootstrap`, `ApplicationServices`, or `build_application`.

- [ ] **Step 1: Search and eliminate remaining old composition-root references**

Run: `rg -n "bootstrap|ApplicationServices|build_application|app\\.state\\.services" src tests docs README.md`
Expected: only historical design/plan documents may remain.

- [ ] **Step 2: Remove obsolete code and rewrite lifecycle documentation**

Document the visible order `configure → database/memory/model/agent/tool → conversations`
and show that imports are lazy while first use initializes shared process services.

- [ ] **Step 3: Run the full suite**

Run: `python -m unittest discover -s tests -v`
Expected: PASS for retained tests. Remove only tests whose assertion is explicitly
the abandoned multiple-application isolation behavior; fix functional regressions.

- [ ] **Step 4: Verify source imports are side-effect-free**

Run: `python -c "import x_claw.storage.runtime, x_claw.application.runtime; print('imported')"`
Expected: `imported` without requiring `X_CLAW_CONFIG` or creating a workspace.

- [ ] **Step 5: Commit**

```bash
git add -A src/x_claw tests docs/codebase-guide.md README.md
git commit -m "docs: present modular Agent runtime lifecycle"
```
