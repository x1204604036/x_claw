"""Compatibility exports for application routing services."""

from ...application.intent import Intent, IntentService
from ...application.routing import (
    RoutePolicy,
    RoutingDecision,
    RoutingRequest,
    RoutingService,
    RuleRouter,
)

__all__ = [
    "Intent",
    "IntentService",
    "RoutePolicy",
    "RoutingDecision",
    "RoutingRequest",
    "RoutingService",
    "RuleRouter",
]
