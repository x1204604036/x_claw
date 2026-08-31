# MultiAgentExecutor Design

## Goal

Replace the 20-parameter multi-Agent function with a symmetric application service: stable dependencies in `MultiAgentDependencies`, per-run data in `MultiAgentRequest`, and callbacks in `MultiAgentHooks`.

## Types

```python
@dataclass(frozen=True, slots=True)
class MultiAgentDependencies:
    config: AppConfig
    sessions: SessionStore
    runs: RunStore
    tasks: AgentTaskStore
    agents: AgentRegistry
    models: ProviderManager
    turns: TurnExecutor

@dataclass(frozen=True, slots=True)
class MultiAgentRequest:
    message: str
    session_id: str | None
    supervisor: str
    workers: tuple[str, ...] | None = None
    provider: str | None = None
    model: str | None = None
    interaction_source: str = "application"
    request_id: str | None = None

@dataclass(frozen=True, slots=True)
class MultiAgentHooks:
    stream_handler: object | None = None
    event_listener: object | None = None
    approval_handler: ApprovalHandler | None = None
```

`MultiAgentExecutor.execute(request, hooks=None)` owns the existing supervisor/worker orchestration. It resolves providers through the injected `ProviderManager` and workers through the injected `TurnExecutor`.

## Boundaries

- `ConversationService` translates `MultiAgentCommand` into request and hooks objects.
- `bootstrap.py` builds one `MultiAgentExecutor` and injects it into `ConversationService`.
- The long `execute_multi_run()` compatibility function is removed because no production caller remains.
- Supervisor execution semantics, budgets, persistence, parallel workers, events and errors do not change.

## Success criteria

- The public multi-Agent execution path has one request object and one optional hooks object.
- Stable stores, registries and managers are never passed per request.
- Web and bootstrap do not know the internal supervisor argument list.
- Existing multi-Agent API and budget tests remain green.
