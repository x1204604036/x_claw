# Explicit Composition Root Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove import-time dependency initialization and reverse imports by introducing a startup-only composition root with explicit Router dependencies.

**Architecture:** `bootstrap.py` builds `ApplicationServices`; `create_app()` owns and unpacks it. Routers and streaming helpers receive exact services, while application modules remain independent from bootstrap and Web.

**Tech Stack:** Python 3.12+、FastAPI、dataclasses、SQLite、unittest

**Spec:** `docs/superpowers/specs/2026-09-01-explicit-composition-root-design.md`

## Global Constraints

- Do not recreate the former `RuntimeServices` service locator.
- Do not pass `ApplicationServices` into Router handlers or application use cases.
- Preserve HTTP paths, payloads, SSE events, persistence and logs.
- Follow failing test → minimal implementation → regression verification.

---

### Task 1: Side-effect-free bootstrap

**Files:**
- Create: `src/x_claw/bootstrap.py`
- Modify: `src/x_claw/dependencies.py`
- Create: `tests/test_bootstrap.py`

**Interfaces:**
- Produces: `ApplicationServices`
- Produces: `build_application(config_path, provider_factory=...) -> ApplicationServices`
- Preserves explicitly-called: `initialize_dependencies(...) -> ApplicationServices`

- [x] Add a subprocess test that imports `x_claw.dependencies` in a directory without `config.toml` and expects exit code 0.
- [x] Run it and verify the current module raises `ValueError` during import.
- [x] Move assembly into `bootstrap.py`; make `dependencies.py` a side-effect-free compatibility export.
- [x] Test that two calls build isolated databases, stores and request-task services.
- [x] Run bootstrap tests and commit.

### Task 2: Explicit Web and Router dependencies

**Files:**
- Modify: `src/x_claw/webapp/app.py`
- Modify: `src/x_claw/webapp/routers/chat.py`
- Modify: `src/x_claw/webapp/routers/catalog.py`
- Modify: `src/x_claw/webapp/routers/records.py`
- Modify: `src/x_claw/webapp/utils/streaming.py`
- Modify: `src/x_claw/api.py`
- Modify: `tests/test_api.py`

**Interfaces:**
- Produces: `create_app(..., services: ApplicationServices | None = None)`
- Router factories consume keyword-only named services, not the services container.
- Streaming helpers consume explicit `run_service`, queue size and approval configuration.

- [ ] Add a test asserting `app.state.services` is the graph used by API side effects.
- [ ] Run it and verify the current app does not expose services.
- [ ] Inject named dependencies into all Router factories and streaming helpers.
- [ ] Update compatibility stream adapter and API tests to inspect `app.state.services`.
- [ ] Run API and Web architecture tests and commit.

### Task 3: Remove Application reverse imports and lock architecture

**Files:**
- Modify: `src/x_claw/application/turn.py`
- Modify: `src/x_claw/application/multi_agent.py`
- Modify: `src/x_claw/application/__init__.py`
- Modify: `tests/test_cli_multi_agent.py`
- Modify: `tests/test_webapp_architecture.py`

**Interfaces:**
- Application exports explicit executors and request functions only.
- No module under `application/` or `webapp/` imports `dependencies`.

- [ ] Add an AST architecture test rejecting imports of `dependencies` from `application/` and `webapp/`.
- [ ] Run it and verify current reverse imports fail the test.
- [ ] Remove global `run_turn()` / `run_multi_agent()` wrappers and migrate tests to built services.
- [ ] Run multi-Agent, architecture and API tests and commit.

### Task 4: Documentation and final verification

**Files:**
- Modify: `docs/codebase-guide.md`
- Modify: `docs/architecture-review-2026-08-31.md`

- [ ] Document the composition root boundary and historical difference from `RuntimeServices`.
- [ ] Run the full test suite with no `X_CLAW_CONFIG` requirement for import collection.
- [ ] Run `compileall`, `git diff --check`, architecture scan and status checks.
- [ ] Commit documentation and present the key code diff.
