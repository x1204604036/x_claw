# Remove Lazy Runtime Proxies Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove `LazyProxy` and make configured application startup explicitly construct concrete shared runtime services before consumers use them.

**Architecture:** Keep the domain runtime records and `resolve_domain()` cache, but remove field-level proxy exports. `configure()` records startup settings, `initialize()` constructs the full application graph, and router factories capture concrete fields returned by domain `get_runtime()` functions.

**Tech Stack:** Python 3.12+, dataclasses, FastAPI, unittest

**Spec:** `docs/superpowers/specs/2026-09-06-remove-lazy-proxies-design.md`

## Global Constraints

- Preserve custom `config_path` and `provider_factory` behavior.
- Preserve one shared instance of each domain runtime per configured process lifecycle.
- Importing runtime modules alone must not create a workspace or database.
- Router factories remain zero-argument functions.
- `reset()` supports rebuilding a subsequent runtime but does not mutate objects captured by an existing application.
- Do not change request, streaming, persistence, provider, or Agent behavior.

---

### Task 1: Define the explicit lifecycle contract

**Files:**
- Modify: `tests/test_runtime_lifecycle.py`
- Modify: `tests/test_domain_runtime.py`
- Modify: `tests/test_application_runtime.py`

**Interfaces:**
- Consumes: `configure(config_path=None, *, provider_factory=create_provider)`, `initialize()`, `reset()`, and each domain `get_runtime()`.
- Produces: regression coverage for explicit initialization and concrete shared instances without `.resolve()`.

- [ ] **Step 1: Replace proxy-only lifecycle tests with explicit initialization tests**

```python
def test_initialize_builds_application_runtime() -> None:
    configure(config_path)
    initialize()
    self.assertTrue(is_initialized())
    self.assertIs(get_application_runtime(), get_application_runtime())
```

Retain the existing tests for configuration rejection, failed-domain retry, and
recursive resolution behavior.

- [ ] **Step 2: Rewrite domain tests to require concrete runtime fields**

```python
configure(write_config(Path(temporary)))
initialize()
storage = get_storage_runtime()
self.assertIs(storage.sessions.database, storage.database)
```

Update retrieval/application assertions in the same style and assert that the
runtime fields do not expose a proxy-specific `resolve` method.

- [ ] **Step 3: Run focused tests and verify RED**

Run:

```bash
.venv/bin/python -m unittest tests.test_runtime_lifecycle tests.test_domain_runtime tests.test_application_runtime
```

Expected: FAIL because proxy exports and proxy-oriented test assumptions still
exist and explicit initialization is not yet used by consumers.

- [ ] **Step 4: Commit the failing contract tests**

```bash
git add tests/test_runtime_lifecycle.py tests/test_domain_runtime.py tests/test_application_runtime.py
git commit -m "test: define explicit runtime initialization"
```

### Task 2: Remove LazyProxy and migrate all runtime consumers atomically

**Files:**
- Delete: `src/x_claw/runtime/proxy.py`
- Modify: `src/x_claw/runtime/__init__.py`
- Modify: `src/x_claw/runtime/lifecycle.py`
- Modify: `src/x_claw/runtime/config.py`
- Modify: `src/x_claw/storage/runtime.py`
- Modify: `src/x_claw/memory/runtime.py`
- Modify: `src/x_claw/agents/runtime.py`
- Modify: `src/x_claw/retrieval/runtime.py`
- Modify: `src/x_claw/providers/runtime.py`
- Modify: `src/x_claw/tools/runtime.py`
- Modify: `src/x_claw/application/runtime.py`
- Modify: `src/x_claw/webapp/app.py`
- Modify: `src/x_claw/webapp/routers/chat.py`
- Modify: `src/x_claw/webapp/routers/catalog.py`
- Modify: `src/x_claw/webapp/routers/records.py`
- Modify: `src/x_claw/webapp/routers/knowledge.py`
- Modify: `src/x_claw/api.py`
- Modify: `tests/test_webapp_architecture.py`
- Modify: `tests/test_api.py` only if an obsolete proxy assertion exists.

**Interfaces:**
- Consumes: existing `_build(settings)` functions and `resolve_domain()`.
- Produces: `get_config()` and domain `get_runtime()` functions returning concrete cached objects; no `LazyProxy` public API or field-level proxy exports; unchanged zero-argument router factories whose closures hold concrete services.

- [ ] **Step 1: Remove field-level proxy declarations**

For every domain runtime module, remove the `LazyProxy` import and declarations
such as:

```python
sessions = LazyProxy("sessions", lambda: get_runtime().sessions)
```

Keep the runtime dataclass, `_build()`, and `get_runtime()` unchanged unless an
import must be adjusted.

- [ ] **Step 2: Remove proxy lifecycle integration**

Delete `runtime/proxy.py`, remove `LazyProxy` from `runtime/__init__.py`, and
reduce `reset()` to clearing `_domains`, `_resolving`, and restoring default
`RuntimeSettings`.

- [ ] **Step 3: Make application startup explicit**

Change `create_app()` to:

```python
configure(config_path, provider_factory=provider_factory)
initialize()
config = get_config()
```

Construct routers only after these calls.

- [ ] **Step 4: Resolve concrete dependencies inside each router factory**

Use this pattern before defining routes:

```python
application = get_application_runtime()
storage = get_storage_runtime()
config = get_config()
conversations = application.conversations
sessions = storage.sessions
```

Catalog additionally reads agent/tool runtimes; records reads memory/application/
storage runtimes; knowledge reads retrieval runtime. Keep request-specific values
and current route helper signatures unchanged.

- [ ] **Step 5: Update the compatibility adapter**

When `_services` is absent, obtain `runs` using:

```python
from .storage.runtime import get_runtime as get_storage_runtime
runs = get_storage_runtime().runs
```

- [ ] **Step 6: Run runtime and Web/API regression tests**

Run:

```bash
.venv/bin/python -m unittest tests.test_runtime_lifecycle tests.test_domain_runtime tests.test_application_runtime tests.test_webapp_architecture tests.test_api
```

Expected: PASS with concrete runtime instances and unchanged routes, response
payloads, streaming, cancellation, approval, and custom-provider behavior.

- [ ] **Step 7: Commit the atomic runtime and consumer migration**

```bash
git add -A src/x_claw/runtime src/x_claw/storage/runtime.py src/x_claw/memory/runtime.py src/x_claw/agents/runtime.py src/x_claw/retrieval/runtime.py src/x_claw/providers/runtime.py src/x_claw/tools/runtime.py src/x_claw/application/runtime.py src/x_claw/webapp src/x_claw/api.py tests
git commit -m "refactor: replace lazy proxies with explicit runtime initialization"
```

### Task 3: Remove remaining proxy references and update documentation

**Files:**
- Modify: `README.md` if it documents direct proxy imports.
- Modify: `docs/codebase-guide.md`
- Modify: any retained current documentation that instructs users to import proxy fields.

**Interfaces:**
- Produces: documentation showing `configure()` → `initialize()` → `get_runtime()` and a source tree with no `LazyProxy` usage.

- [ ] **Step 1: Search current source, tests, and current documentation**

Run:

```bash
rg -n "LazyProxy|runtime\.proxy|\.resolve\(\)|from .*\.runtime import (config|database|sessions|runs|memories|agents|models|tools|conversations|inbox|request_tasks|approvals|knowledge_)" src tests README.md docs/codebase-guide.md docs/getting-started.md
```

Expected: only references being intentionally rewritten; historical specs/plans
remain historical records and are not altered.

- [ ] **Step 2: Rewrite current lifecycle documentation**

Use an explicit example:

```python
from x_claw.runtime import configure, initialize
from x_claw.application.runtime import get_runtime

configure("config.toml")
initialize()
conversations = get_runtime().conversations
```

State that module import is side-effect-free and startup initialization is eager.

- [ ] **Step 3: Run complete verification**

Run:

```bash
git diff --check
.venv/bin/python -m unittest discover -s tests
```

Expected: all retained tests pass with no unexpected warnings or failures.

- [ ] **Step 4: Verify import side effects in an empty temporary directory**

Run a subprocess with the repository `src` on `PYTHONPATH` that imports
`x_claw.storage.runtime` and `x_claw.application.runtime`, then assert the empty
working directory remains empty. This proves importing runtime definitions alone
does not create the default workspace or database.

- [ ] **Step 5: Commit documentation and final cleanup**

```bash
git add -A README.md docs/codebase-guide.md docs/getting-started.md src tests
git commit -m "docs: explain explicit runtime initialization"
```
