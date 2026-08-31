# MultiAgentExecutor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the long multi-Agent function interface with `MultiAgentExecutor.execute(MultiAgentRequest, MultiAgentHooks)`.

**Architecture:** Stable services live in `MultiAgentDependencies`; request and callback lifecycles are separate immutable dataclasses. Bootstrap constructs one executor and ConversationService only translates commands.

**Tech Stack:** Python 3.12+、dataclasses、asyncio、unittest

**Spec:** `docs/superpowers/specs/2026-09-01-multi-agent-executor-design.md`

## Global Constraints

- Preserve Supervisor/Worker behavior, budgets, events, persistence and API payloads.
- Do not hide dependencies in dictionaries or module globals.
- Follow RED → GREEN → refactor and run the full suite before integration.

---

### Task 1: Typed request and ConversationService contract

- [ ] Add a failing test that injects a capturing executor and asserts the translated `MultiAgentRequest` and `MultiAgentHooks`.
- [ ] Introduce the three dataclasses and change ConversationService to call `executor.execute()`.
- [ ] Run focused conversation tests.

### Task 2: Move orchestration into MultiAgentExecutor

- [ ] Convert the long function into `MultiAgentExecutor.execute(request, hooks=None)` using injected dependencies.
- [ ] Replace provider factory calls with `ProviderManager.get()` and worker calls with injected `TurnExecutor`.
- [ ] Build and expose the executor from `bootstrap.py`; remove `execute_multi_run()` compatibility exports.
- [ ] Run Supervisor, multi-Agent end-to-end and Web API tests.

### Task 3: Documentation and verification

- [ ] Update the code guide and architecture implementation status.
- [ ] Run the full tests, `compileall`, `git diff --check` and status checks.
- [ ] Commit, merge to main and continue to RoutingDecision.
