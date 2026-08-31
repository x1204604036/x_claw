# Explicit Composition Root Design

## 1. Goal

Replace import-time global dependency initialization with one explicit application composition root while preserving the current named services, Router split, Web API, CLI compatibility and runtime behavior.

## 2. Historical constraint

The repository previously used `api.py::RuntimeServices`. That object mixed dependency assembly, provider creation, concurrency gates and request-task tracking, and every endpoint reached through the same service bag. This design must not recreate that service locator.

## 3. Architecture

`bootstrap.py` owns `ApplicationServices` and `build_application()`. The services object is a startup result used only by entry points and tests. Application and core modules never import it.

`create_app()` either receives an already-built `ApplicationServices` or builds one. It stores the object on `app.state.services` for lifecycle ownership and test inspection, then unpacks focused dependencies into Router factories.

Router factories accept explicit keyword-only services. They do not import `dependencies.py` and do not receive the complete services object. Streaming helpers accept the exact configuration or Store needed by an operation.

## 4. Dependency flow

```text
bootstrap.build_application()
  -> Config / Database / Stores / Registries
  -> TurnExecutor / ConversationService

webapp.create_app(services)
  -> build_catalog_router(config, agents, tools, request_tasks)
  -> build_records_router(sessions, runs, memories, ...)
  -> build_chat_router(config, conversations, sessions, ...)

webapp -> application -> core
bootstrap may import every layer; lower layers never import bootstrap.
```

## 5. Compatibility

`dependencies.py` becomes a side-effect-free compatibility module exporting `ApplicationServices`, `build_application()` and an explicitly invoked `initialize_dependencies()` that returns a services object. It no longer publishes mutable module globals.

The unused global helpers `run_turn()` and `run_multi_agent()` are removed from public application exports. Callers use `TurnExecutor`, `ConversationService`, or `execute_multi_run()` with explicit dependencies.

## 6. Success criteria

- Importing `x_claw.dependencies` without a config file succeeds and performs no initialization.
- `application/` and `webapp/` contain no import of `dependencies`.
- Every `create_app()` owns exactly one `ApplicationServices` object available at `app.state.services`.
- Router signatures reveal their direct dependencies.
- Existing API, single-Agent, multi-Agent, streaming, approvals, persistence and logging behavior remains covered by the full test suite.
