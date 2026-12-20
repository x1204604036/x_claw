"""Bounded ReAct loop using model tool calls."""
from typing import Any
import asyncio
import time
from collections.abc import Awaitable, Callable

from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools
from x_claw.context.builder import ContextBuilder
from x_claw.config.settings import ModelConfig
from x_claw.prompts.renderer import DEFAULT_RENDERER, PromptRenderer


class AgentError(Exception):
    pass


class Agent:
    def __init__(self, models: ModelRegistry, tools: FileTools, max_steps: int, timeout_seconds: float, prompts: PromptRenderer | None = None):
        self.models = models
        self.tools = tools
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds
        self.prompts = prompts or DEFAULT_RENDERER

    async def run(self, model: str, messages: list[dict[str, Any]], *, context: ContextBuilder | None = None,
                  model_config: ModelConfig | None = None, history_groups: list[list[dict[str, Any]]] | None = None,
                  memories: list[dict[str, Any]] | None = None,
                  trace: Callable[[int, str, Any], Awaitable[None]] | None = None,
                  before_tool: Callable[[], Awaitable[None]] | None = None) -> dict[str, Any]:
        conversation = messages[:]
        groups = history_groups or []
        tool_events: list[dict[str, str]] = []
        try:
            async with asyncio.timeout(self.timeout_seconds):
                for step in range(1, self.max_steps + 1):
                    if context and model_config:
                        model_messages, groups = context.fit(groups, conversation, self.tools.schemas, model_config, memories=memories)
                    else:
                        model_messages = [{"role": "system", "content": self.prompts.render("system")}, *conversation]
                    if trace:
                        await trace(step, "model_request", model_messages)
                    model_started = time.monotonic()
                    answer = await self.models.chat(model, model_messages, self.tools.schemas)
                    if trace:
                        await trace(step, "model_response", {"message": answer, "elapsed_ms": round((time.monotonic() - model_started) * 1000, 1)})
                    calls = answer.get("tool_calls") or []
                    if not calls:
                        return {"content": answer.get("content") or "", "steps": step, "tool_calls": tool_events}
                    conversation.append({"role": "assistant", "content": answer.get("content"), "tool_calls": calls})
                    for call in calls:
                        if before_tool:
                            await before_tool()
                        function = call.get("function") or {}
                        name = function.get("name", "")
                        tool_started = time.monotonic()
                        result = await self.tools.execute(name, function.get("arguments", "{}"))
                        if trace:
                            await trace(step, "tool_result", {"name": name, "arguments": function.get("arguments", "{}"), "result": result, "elapsed_ms": round((time.monotonic() - tool_started) * 1000, 1)})
                        conversation.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": context.clip_tool_result(result) if context else result})
                        tool_events.append({"name": name, "result": result})
                raise AgentError(f"Maximum model steps reached ({self.max_steps})")
        except TimeoutError as exc:
            raise AgentError(f"Agent timed out after {self.timeout_seconds:g} seconds") from exc
