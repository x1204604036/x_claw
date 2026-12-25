"""Tool registration, JSON Schema validation and execution."""
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Any

from jsonschema import Draft202012Validator


ToolHandler = Callable[..., Awaitable[Any]]


class ToolRejected(ValueError):
    """Rejected before any side effect was attempted."""


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    read_only: bool = False


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._validators: dict[str, Draft202012Validator] = {}

    def register(self, tool: ToolDefinition) -> None:
        """Register once; the same schema is exposed to models and validates calls."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tool.name):
            raise ValueError("invalid tool name")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        if not callable(tool.handler):
            raise TypeError("tool handler must be callable")
        parameters = deepcopy(tool.parameters)
        if parameters.get("type") != "object":
            raise ValueError("tool parameters must be an object schema")
        parameters.setdefault("additionalProperties", False)
        Draft202012Validator.check_schema(parameters)
        self._tools[tool.name] = ToolDefinition(tool.name, tool.description, parameters, tool.handler, tool.read_only)
        self._validators[tool.name] = Draft202012Validator(parameters)

    @property
    def catalog(self) -> dict[str, dict[str, Any]]:
        return {name: {"parameters": deepcopy(tool.parameters), "description": tool.description,
                       "read_only": tool.read_only} for name, tool in self._tools.items()}

    @property
    def schemas(self) -> list[dict[str, Any]]:
        return [
            {"type": "function", "function": {
                "name": tool.name, "description": tool.description,
                "parameters": deepcopy(tool.parameters),
            }}
            for tool in self._tools.values()
        ]

    async def execute(self, name: str, arguments: str | dict[str, Any], *, detailed: bool = False) -> str:
        """Validate before dispatch and return one JSON result/error contract."""
        tool = self._tools.get(name)
        if tool is None:
            return json.dumps({"error": f"unknown tool: {name}"}, ensure_ascii=False)
        dispatched = False
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
            error = next(self._validators[name].iter_errors(args), None)
            if error is not None:
                path = ".".join(str(part) for part in error.absolute_path) or "arguments"
                raise ValueError(f"invalid arguments at {path}: {error.message}")
            dispatched = True
            result = await tool.handler(**args)
            return json.dumps(result, ensure_ascii=False)
        except Exception as exc:
            error = {"error": str(exc)}
            if detailed:
                error['code'] = 'execution_error' if dispatched and not isinstance(exc, ToolRejected) else 'invalid_arguments'
            return json.dumps(error, ensure_ascii=False)
