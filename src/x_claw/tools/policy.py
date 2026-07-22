from __future__ import annotations

from typing import Literal

PolicyAction = Literal["allow", "ask", "deny"]


class ToolPolicy:
    def __init__(
        self,
        rules: dict[str, str] | None = None,
        *,
        default: PolicyAction = "deny",
    ) -> None:
        if default not in {"allow", "ask", "deny"}:
            raise ValueError(f"非法默认 Tool Policy: {default}")
        self.default = default
        self.rules: dict[str, PolicyAction] = {}
        for name, action in (rules or {}).items():
            if action not in {"allow", "ask", "deny"}:
                raise ValueError(f"工具 {name} 的 Policy 非法: {action}")
            self.rules[name] = action

    def action_for(self, tool_name: str) -> PolicyAction:
        return self.rules.get(tool_name, self.default)

    def visible_tools(self, registered_tools: set[str]) -> set[str]:
        return {
            name for name in registered_tools if self.action_for(name) != "deny"
        }

