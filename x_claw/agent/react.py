"""Bounded ReAct loop using model tool calls."""
from typing import Any
import asyncio

from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools


class AgentError(Exception):
    pass


class Agent:
    def __init__(self, models: ModelRegistry, tools: FileTools, max_steps: int, timeout_seconds: float):
        self.models = models
        self.tools = tools
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds

    async def run(self, model: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        conversation = [{"role": "system", "content": "You are a helpful assistant. Use file tools when needed. File paths are relative to the configured workspace."}, *messages]
        tool_events: list[dict[str, str]] = []
        try:
            async with asyncio.timeout(self.timeout_seconds):
                for step in range(1, self.max_steps + 1):
                    answer = await self.models.chat(model, conversation, self.tools.schemas)
                    calls = answer.get("tool_calls") or []
                    if not calls:
                        return {"content": answer.get("content") or "", "steps": step, "tool_calls": tool_events}
                    conversation.append({"role": "assistant", "content": answer.get("content"), "tool_calls": calls})
                    for call in calls:
                        function = call.get("function") or {}
                        name = function.get("name", "")
                        result = await self.tools.execute(name, function.get("arguments", "{}"))
                        conversation.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": result})
                        tool_events.append({"name": name, "result": result})
                raise AgentError(f"Maximum model steps reached ({self.max_steps})")
        except TimeoutError as exc:
            raise AgentError(f"Agent timed out after {self.timeout_seconds:g} seconds") from exc
