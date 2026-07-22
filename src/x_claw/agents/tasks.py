from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class AgentTask:
    id: str
    objective: str
    assigned_agent: str
    expected_output: str = "给出简洁结论和证据"
    context: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AgentTaskResult:
    task_id: str
    assigned_agent: str
    status: str
    summary: str
    child_run_id: str | None = None
    evidence: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    error: str | None = None
