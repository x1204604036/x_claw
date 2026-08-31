# RoutingDecision Implementation Plan

**Goal:** Introduce an explicit layered routing boundary and remove Agent selection
from the intent classifier.

**Spec:** `docs/superpowers/specs/2026-09-01-routing-decision-design.md`

### Task 1: Lock down the routing contract

- [x] Add failing tests for explicit, rule, fallback and unavailable-Agent routes.
- [x] Define `Intent`, `RoutingRequest` and `RoutingDecision`.

### Task 2: Implement layers and integrate

- [x] Implement `IntentService`, `RuleRouter`, `RoutePolicy` and `RoutingService`.
- [x] Inject `RoutingService` from bootstrap and consume it in ConversationService.
- [x] Carry `RoutingDecision` into TurnRequest and observability events.

### Task 3: Document and verify

- [x] Update code guide and architecture implementation status.
- [x] Run focused tests, full tests, compileall and diff checks.
- [x] Commit and merge to main.
