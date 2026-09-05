# Remove Lazy Runtime Proxies Design

## Goal

Remove every `LazyProxy` from the project and make application entry points
initialize the runtime explicitly before consumers obtain concrete service
instances. Preserve custom configuration, shared singleton instances, runtime
reset behavior used by tests, and current Web/API behavior.

## Current Problem

Domain runtime modules export `LazyProxy` objects such as `config`, `sessions`,
`models`, and `conversations`. Attribute access implicitly resolves and caches a
domain runtime. This hides initialization boundaries, makes imported values look
like their target types when they are not, and requires proxy-specific reset and
test behavior.

Simply replacing each proxy with `get_runtime().field` at module import time is
not acceptable. Router modules are imported before `create_app()` calls
`configure(config_path)`, so eager import-time construction would initialize the
application with default settings and make an explicitly supplied configuration
path ineffective.

## Architecture

Initialization remains explicit and process-scoped:

1. An entry point calls `configure(config_path, provider_factory=...)`.
2. It calls `initialize()`, which builds the complete `ApplicationRuntime` and
   its dependent domains.
3. Consumers call a domain's `get_runtime()` and retain concrete objects from
   that runtime. No proxy participates in attribute access.

`resolve_domain()` remains the internal domain cache and recursive-dependency
guard. The change removes lazy *object proxies*, not the domain builders or their
shared-instance cache. Domain creation happens at the explicit `initialize()`
boundary rather than on the first arbitrary service attribute access.

## Web Composition

`create_app()` will configure and initialize the runtime before constructing
routers. Each router factory will obtain the concrete runtime aggregates it
needs and capture their fields in route closures. For example, the chat router
will obtain `ApplicationRuntime`, `StorageRuntime`, and `AppConfig`, then use the
real `ConversationService`, `RequestTaskService`, stores, and configuration.

Router factory signatures remain argument-free. This preserves the project's
decision not to pass long dependency lists through route helper functions while
making initialization explicit at the factory boundary.

The compatibility stream adapter in `api.py` will retrieve `runs` from
`storage.runtime.get_runtime()` when no legacy services object is supplied.

## Domain Runtime Modules

The following modules keep their runtime dataclasses, builders, and
`get_runtime()` functions, but stop exporting field-level proxy objects:

- `runtime/config.py`
- `storage/runtime.py`
- `memory/runtime.py`
- `agents/runtime.py`
- `retrieval/runtime.py`
- `providers/runtime.py`
- `tools/runtime.py`
- `application/runtime.py`

Callers will access concrete fields from `get_runtime()`. `runtime/proxy.py` and
the public `LazyProxy` export will be deleted.

## Lifecycle and Reset

`configure()` continues rejecting configuration changes after any domain has
been resolved. `initialize()` continues resolving the top-level application
runtime. `reset()` clears cached domains and restores default startup settings,
but no longer resets proxy targets because proxies no longer exist.

References retained by an already-created application remain tied to that
application. `reset()` is intended for tests and for constructing a subsequent
application after the prior one is no longer in use; it does not mutate an
existing application's captured services.

## CLI and Non-Web Consumers

Code that currently imports proxy objects will instead call `get_runtime()`
after configuration. Entry points are responsible for calling `configure()` and
`initialize()` before serving requests or executing commands. Internal builders
may continue calling dependent domain getters because initialization is already
underway and `resolve_domain()` preserves ordering and cycle detection.

## Error Handling

Existing lifecycle errors remain:

- A configuration change after initialization raises
  `RuntimeAlreadyInitialized`.
- Recursive domain construction raises `RuntimeInitializationError`.
- A failed builder is not cached and can be retried.

Initialization failures surface from `initialize()` or router construction,
making startup fail early rather than deferring the error until the first
request.

## Testing

Tests will verify that:

- No `LazyProxy` implementation or imports remain.
- Explicit initialization constructs the complete runtime.
- Runtime fields are concrete shared instances across domains.
- A custom configuration path is honored before initialization.
- `reset()` allows a subsequent runtime to be built from another configuration.
- Importing runtime modules alone does not initialize a database; explicit
  `initialize()` is the side-effect boundary.
- Web/API, CLI, storage, retrieval, tool, and full regression suites retain
  their current behavior.

Tests dedicated only to proxy representation and first-access behavior will be
removed because that behavior no longer exists.

## Non-Goals

- Replacing the existing domain runtime dataclasses with a new dependency
  injection framework.
- Passing every service as an argument through route and helper functions.
- Supporting reconfiguration of an application that is still serving requests.
- Changing request handling, streaming, persistence, provider selection, or
  Agent behavior.
