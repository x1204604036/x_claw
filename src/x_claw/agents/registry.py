from __future__ import annotations

from collections.abc import Iterable

from .spec import AgentSpec


class AgentRegistry:
    def __init__(self, specs: Iterable[AgentSpec] = ()) -> None:
        self._specs: dict[str, AgentSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: AgentSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"Agent 已注册: {spec.name}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> AgentSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise KeyError(f"Agent 不存在: {name}") from exc

    def list(self) -> list[AgentSpec]:
        return list(self._specs.values())

    def worker_names(self, *, exclude: set[str] | None = None) -> list[str]:
        excluded = exclude or set()
        return [name for name in self._specs if name not in excluded]
