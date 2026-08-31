from __future__ import annotations

from dataclasses import dataclass, field

from ..prompts import ASSISTANT_SYSTEM_PROMPT


@dataclass(frozen=True, slots=True)
class AgentSpec:
    name: str
    description: str
    provider: str = "qwen"
    model: str | None = None
    system_prompt: str = ASSISTANT_SYSTEM_PROMPT
    tools: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    max_steps: int = 10
    memory_scope: str = "shared"
    tool_policy: dict[str, str] = field(default_factory=dict)
    inherits_from: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"非法 Agent 名称: {self.name!r}")
        if self.max_steps < 1:
            raise ValueError("Agent max_steps 必须大于 0")
        if self.memory_scope not in {"shared", "session", "none"}:
            raise ValueError("memory_scope 必须是 shared、session 或 none")
        if any(action not in {"allow", "ask", "deny"} for action in self.tool_policy.values()):
            raise ValueError("Agent tool_policy 只支持 allow、ask、deny")

    def resolution_snapshot(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "provider": self.provider,
            "model": self.model,
            "system_prompt": self.system_prompt,
            "tools": list(self.tools),
            "skills": list(self.skills),
            "max_steps": self.max_steps,
            "memory_scope": self.memory_scope,
            "tool_policy": dict(self.tool_policy),
            "inherits_from": list(self.inherits_from),
        }
