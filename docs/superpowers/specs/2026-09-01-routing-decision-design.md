# RoutingDecision Layered Routing Design

## Goal

Separate user intent classification from execution routing, so future RAG, Web and
multi-Agent routes can be added without putting provider or Agent selection inside
`Intent`.

## Design

The application layer owns five small contracts:

- `Intent(name, confidence, reason)` describes what the user wants.
- `RoutingRequest(query, available_agents, default_agent, explicit_agent)` contains
  only routing inputs.
- `RuleRouter` maps high-confidence deterministic intent rules to candidate Agents.
- `RoutePolicy` validates candidates and applies the safe default fallback.
- `RoutingDecision(intent, agents, confidence, reason, strategy, execution_mode)` is
  the immutable result consumed by `ConversationService`.

`RoutingService.route()` runs the layers in this order:

1. An explicit Agent selection wins, but is still validated by policy.
2. `IntentService` classifies the query without selecting an Agent.
3. `RuleRouter` maps the intent to a candidate Agent.
4. `RoutePolicy` validates availability and falls back to the configured default.

The first implementation intentionally stays deterministic. An LLM classifier can
later be inserted between rule routing and policy without changing the conversation
or turn contracts.

## Compatibility and observability

Turns carry `RoutingDecision`, not the old coupled `Intent`. The existing
`intent.detected` event remains for the Web trace, with routing fields added to its
payload. This avoids a UI protocol break while making the decision explainable.

