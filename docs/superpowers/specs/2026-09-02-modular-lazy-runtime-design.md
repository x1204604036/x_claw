# Modular Lazy Runtime Design

## 1. Goal

Make the Agent lifecycle easy to read by moving long-lived runtime instances into
the domain modules that own them. Callers import those instances directly instead
of carrying database, memory, agent, model, tool, and application services through
multiple function signatures.

## 2. Primary usage

The public runtime API reads like the application lifecycle:

```python
from x_claw.storage.runtime import database, sessions, runs
from x_claw.memory.runtime import memories
from x_claw.agents.runtime import agents
from x_claw.providers.runtime import models
from x_claw.application.runtime import conversations
```

Importing these names does not initialize the application. The first meaningful
attribute access or method call resolves the corresponding domain runtime and
returns its shared process-level instance.

## 3. Architecture

### 3.1 Runtime lifecycle core

`x_claw.runtime.lifecycle` owns only lifecycle coordination:

- `configure(config_path=None, provider_factory=create_provider)` records startup
  inputs before the first service is resolved.
- `initialize()` resolves the complete runtime in dependency order.
- `is_initialized()` reports whether runtime construction completed.
- `reset()` discards cached runtime objects for development and focused tests.
- Configuration cannot change after initialization without an explicit reset.
- Initialization is protected by a re-entrant lock so concurrent first access
  cannot construct duplicate service graphs.

The lifecycle module does not expose a general-purpose service container to
business code.

### 3.2 Domain runtimes

Each domain owns a focused immutable runtime record and a builder:

- `storage.runtime`: database, sessions, runs, summaries, approvals, agent tasks.
- `memory.runtime`: memory store and memory context loading.
- `retrieval.runtime`: repository, embedder, indexer, and retriever.
- `agents.runtime`: agent registry.
- `providers.runtime`: provider manager.
- `tools.runtime`: tool registry.
- `application.runtime`: routing, request tasks, inbox, turn executor,
  multi-agent executor, and conversation service.

Builders may depend only on runtime domains listed before them in this order:

```text
config
  -> storage
  -> memory / retrieval / agents / providers
  -> tools
  -> application
```

Domain modules contain construction details. The lifecycle core coordinates the
order and caches each completed domain runtime.

### 3.3 Lazy exported instances

Directly imported objects are typed lazy proxies. A proxy stores a resolver, not
the target object. Attribute access delegates to the resolved process-level
instance. `repr()` must identify an unresolved proxy without forcing startup.

The proxy is infrastructure only. Runtime builders receive concrete resolved
objects so proxies do not spread into constructors or core execution code.

### 3.4 Request state boundary

Only long-lived services become module runtime instances. Request-specific and
run-specific data remains explicit and local, including:

- request, session, run, and task identifiers;
- message history and current input;
- model selection and fallback progress;
- approval, streaming, steering, and cancellation callbacks;
- budget trackers and multi-agent lineage.

No request mutation is stored in module globals.

## 4. Entry points

Web and CLI entry points call `configure()` with their config path and provider
factory, then import or resolve the application runtime. Web router factories may
import focused runtime instances directly. They must not receive a complete
service bag.

`create_app()` retains an optional explicit configuration phase but no longer
builds or stores `ApplicationServices`. Runtime ownership is process-level rather
than per-FastAPI-instance.

## 5. Compatibility and removal

- `bootstrap.py`, `ApplicationServices`, and `build_application()` are removed
  after entry points migrate.
- `dependencies.py` is removed or reduced to a short deprecation shim only when
  a remaining external compatibility path requires it.
- Constructors remain usable internally, but the documented application path is
  the domain runtime imports.
- Existing tests whose sole purpose is multiple isolated application graphs may
  be removed because multi-instance isolation is no longer a design goal.

## 6. Errors

- Configuration after initialization raises a clear `RuntimeAlreadyInitialized`
  error.
- Recursive initialization caused by an invalid runtime dependency raises a
  `RuntimeInitializationError` naming the domain being resolved.
- A failed initialization is not cached as successful; a later call may retry
  after the underlying problem is corrected or after `reset()`.

## 7. Verification

The retained verification focuses on readability and lifecycle correctness:

- importing runtime proxies has no configuration or database side effects;
- first use initializes one shared runtime in dependency order;
- repeated imports and accesses resolve to the same concrete service;
- `reset()` permits a fresh configuration in tests and development;
- Web, CLI, single-Agent, and multi-Agent smoke flows use module runtime imports;
- request-scoped state remains outside the runtime modules.

Full historical dependency-injection coverage is not a release requirement for
this refactor. Tests that conflict only with the intentionally process-global
runtime model may be rewritten or removed.

## 8. Migration order

1. Add the lifecycle coordinator and typed lazy proxy.
2. Extract storage runtime construction.
3. Add memory, retrieval, agents, providers, and tools runtimes.
4. Add the application runtime and direct instance exports.
5. Migrate Web and CLI entry points and router construction.
6. Remove the old composition root and obsolete isolation tests.
7. Update the codebase guide to present the Agent lifecycle through direct
   runtime imports.
