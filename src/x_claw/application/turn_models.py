"""Typed inputs for one single-Agent turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from ..agents.spec import AgentSpec
from ..core.budget import BudgetLimits, BudgetTracker
from ..core.events import RuntimeObserver
from ..core.models import Message
from ..core.protocols import LLMProvider
from ..core.streaming import StreamHandler
from ..providers.manager import ModelSelection
from ..tools import ApprovalHandler
from .intent import Intent

EventListener = Callable[[str, dict, int | None, str], None]
SteerSupplier = Callable[[], Sequence[str]]
CancelReasonSupplier = Callable[[], str | None]


@dataclass(frozen=True, slots=True)
class TurnRequest:
    """Resolved business input for one Agent run."""

    session_id: str
    request_id: str | None
    query: str
    history: tuple[Message, ...] | None
    agent_spec: AgentSpec | None
    provider: LLMProvider
    fallback_providers: tuple[LLMProvider, ...] = ()
    model_selection: ModelSelection | None = None
    followups: tuple[str, ...] = ()
    interaction_source: str = "application"
    intent: Intent | None = None


@dataclass(frozen=True, slots=True)
class TurnHooks:
    """Transport and inbox callbacks used while a turn is running."""

    stream_handler: StreamHandler | None = None
    event_listener: EventListener | None = None
    approval_handler: ApprovalHandler | None = None
    steer_supplier: SteerSupplier | None = None
    cancel_reason_supplier: CancelReasonSupplier | None = None


@dataclass(frozen=True, slots=True)
class RunLineage:
    """Optional parent/child identity for a multi-Agent worker run."""

    parent_run_id: str | None = None
    root_run_id: str | None = None
    task_id: str | None = None


@dataclass(frozen=True, slots=True)
class BudgetScope:
    """Local and aggregate budgets attached to one run."""

    limits: BudgetLimits | None = None
    aggregate_budget: BudgetTracker | None = None
    aggregate_observer: RuntimeObserver | None = None
    aggregate_context: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TurnOptions:
    """Execution options that are not part of the user's conversation input."""

    lineage: RunLineage = field(default_factory=RunLineage)
    budget: BudgetScope = field(default_factory=BudgetScope)
