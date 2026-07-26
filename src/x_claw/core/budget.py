from __future__ import annotations

import time
from dataclasses import dataclass

from .models import Usage


class BudgetExceeded(RuntimeError):
    def __init__(self, dimension: str, limit: int | float, actual: int | float) -> None:
        self.dimension = dimension
        self.limit = limit
        self.actual = actual
        super().__init__(f"执行预算超限: {dimension}，限制={limit}，当前={actual}")


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    max_duration_seconds: float = 300.0
    max_model_requests: int = 10
    max_tool_calls: int = 20
    max_total_tokens: int = 100_000
    max_estimated_cost_usd: float = 0.0
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0


class BudgetTracker:
    def __init__(self, limits: BudgetLimits) -> None:
        self.limits = limits
        self.started_at = time.monotonic()
        self.model_requests = 0
        self.tool_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.estimated_cost_usd = 0.0

    def before_model(self) -> None:
        self._check_duration()
        self.model_requests += 1
        self._check("model_requests", self.limits.max_model_requests, self.model_requests)

    def after_model(
        self,
        usage: Usage,
        *,
        input_cost_per_million: float | None = None,
        output_cost_per_million: float | None = None,
    ) -> None:
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        total = self.input_tokens + self.output_tokens
        self._check("total_tokens", self.limits.max_total_tokens, total)
        input_rate = (
            self.limits.input_cost_per_million
            if input_cost_per_million is None
            else input_cost_per_million
        )
        output_rate = (
            self.limits.output_cost_per_million
            if output_cost_per_million is None
            else output_cost_per_million
        )
        self.estimated_cost_usd += (
            usage.input_tokens * input_rate
            + usage.output_tokens * output_rate
        ) / 1_000_000
        if self.limits.max_estimated_cost_usd > 0:
            self._check(
                "estimated_cost_usd",
                self.limits.max_estimated_cost_usd,
                self.estimated_cost_usd,
            )

    def before_tool(self) -> None:
        self._check_duration()
        self.tool_calls += 1
        self._check("tool_calls", self.limits.max_tool_calls, self.tool_calls)

    def snapshot(self) -> dict[str, int | float]:
        return {
            "model_requests": self.model_requests,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 8),
            "elapsed_seconds": round(time.monotonic() - self.started_at, 3),
        }

    def remaining(self) -> dict[str, int | float]:
        snapshot = self.snapshot()
        cost_remaining = (
            max(
                0.0,
                self.limits.max_estimated_cost_usd
                - float(snapshot["estimated_cost_usd"]),
            )
            if self.limits.max_estimated_cost_usd > 0
            else 0.0
        )
        return {
            "duration_seconds": max(
                0.0,
                self.limits.max_duration_seconds
                - float(snapshot["elapsed_seconds"]),
            ),
            "model_requests": max(
                0,
                self.limits.max_model_requests
                - int(snapshot["model_requests"]),
            ),
            "tool_calls": max(
                0,
                self.limits.max_tool_calls - int(snapshot["tool_calls"]),
            ),
            "total_tokens": max(
                0,
                self.limits.max_total_tokens - int(snapshot["total_tokens"]),
            ),
            "estimated_cost_usd": cost_remaining,
        }

    def _check_duration(self) -> None:
        self._check(
            "duration_seconds",
            self.limits.max_duration_seconds,
            time.monotonic() - self.started_at,
        )

    @staticmethod
    def _check(dimension: str, limit: int | float, actual: int | float) -> None:
        if limit > 0 and actual > limit:
            raise BudgetExceeded(dimension, limit, actual)
