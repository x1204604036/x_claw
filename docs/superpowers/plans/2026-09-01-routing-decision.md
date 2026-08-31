# RoutingDecision Implementation Plan

**Goal:** Introduce an explicit layered routing boundary and remove Agent selection
from the intent classifier.

**Spec:** `docs/superpowers/specs/2026-09-01-routing-decision-design.md`

### Task 1: Lock down the routing contract

- [ ] Add failing tests for explicit, rule, fallback and unavailable-Agent routes.
- [ ] Define `Intent`, `RoutingRequest` and `RoutingDecision`.

### Task 2: Implement layers and integrate

- [ ] Implement `IntentService`, `RuleRouter`, `RoutePolicy` and `RoutingService`.
- [ ] Inject `RoutingService` from bootstrap and consume it in ConversationService.
- [ ] Carry `RoutingDecision` into TurnRequest and observability events.

### Task 3: Document and verify

- [ ] Update code guide and architecture implementation status.
- [ ] Run focused tests, full tests, compileall and diff checks.
- [ ] Commit and merge to main.

