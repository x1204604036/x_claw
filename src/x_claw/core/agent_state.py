"""Mutable state scoped to one AgentLoop run."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .budget import BudgetLimits, BudgetTracker
from .events import RuntimeObserver
from .models import Message
from .protocols import LLMProvider


@dataclass(slots=True)
class AgentRunState:
    """Values that evolve during one AgentLoop.run() invocation."""

    messages: list[Message]
    observer: RuntimeObserver
    budget: BudgetTracker
    primary_provider: LLMProvider
    fallback_providers: tuple[LLMProvider, ...]
    turn_started_at: float
    active_provider: LLMProvider
    fallback_index: int = 0
    step: int = 0
    step_started_at: float | None = None
    model_snapshot: Any = None

    @classmethod
    def start(
        cls,
        *,
        user_input: str,
        history: Sequence[Message],
        system_prompt: str,
        observer: RuntimeObserver,
        budget_limits: BudgetLimits,
        primary_provider: LLMProvider,
        fallback_providers: Sequence[LLMProvider] = (),
    ) -> AgentRunState:
        messages = list(history)
        if not messages or messages[0].role != "system":
            messages.insert(0, Message(role="system", content=system_prompt))
        messages.append(Message(role="user", content=user_input))
        return cls(
            messages=messages,
            observer=observer,
            budget=BudgetTracker(budget_limits),
            primary_provider=primary_provider,
            fallback_providers=tuple(fallback_providers),
            turn_started_at=time.monotonic(),
            active_provider=primary_provider,
        )

    def begin_step(self, step: int) -> None:
        self.step = step
        self.step_started_at = time.monotonic()

    def append(self, message: Message) -> None:
        self.messages.append(message)

    def next_fallback(self, *, retryable: bool) -> LLMProvider | None:
        if not retryable or self.fallback_index >= len(self.fallback_providers):
            return None
        provider = self.fallback_providers[self.fallback_index]
        self.fallback_index += 1
        self.active_provider = provider
        return provider
