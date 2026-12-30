"""Bounded ReAct loop using model tool calls."""
from typing import Any
import asyncio
import json
import time
from collections.abc import Awaitable, Callable

from x_claw.models.client import ModelRegistry
from x_claw.tools.registry import ToolRegistry
from x_claw.context.builder import ContextBuilder
from x_claw.config.settings import ModelConfig, ReflectionConfig, TaskConfig
from x_claw.agent.reflection import ReflectionGate
from x_claw.prompts.renderer import DEFAULT_RENDERER, PromptRenderer
from x_claw.observability.tracing import RunTracer, model_scope, safe_arguments


class AgentError(Exception):
    pass


class Agent:
    def __init__(self, models: ModelRegistry, tools: ToolRegistry, max_steps: int, timeout_seconds: float,
                 prompts: PromptRenderer | None = None, reflection: ReflectionConfig | None = None, task: TaskConfig | None = None):
        self.task = task
        self.models = models
        self.tools = tools
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds
        self.prompts = prompts or DEFAULT_RENDERER
        self.reflection = reflection or ReflectionConfig()
        self.gate = ReflectionGate(self.reflection)

    async def run(self, model: str, messages: list[dict[str, Any]], *, context: ContextBuilder | None = None,
                  model_config: ModelConfig | None = None, history_groups: list[list[dict[str, Any]]] | None = None,
                  memories: list[dict[str, Any]] | None = None,
                  skills: list[dict[str, Any]] | None = None,
                  persona: dict[str, Any] | None = None,
                  trace: Callable[[int, str, Any], Awaitable[None]] | None = None,
                  before_tool: Callable[[], Awaitable[None]] | None = None,
                  tracer: RunTracer | None = None, runtime=None, acceptance=None) -> dict[str, Any]:
        if self.task is not None and self.task.enabled:
            from x_claw.agent.orchestrated import run_task
            return await run_task(self, model, messages, context=context, model_config=model_config,
                history_groups=history_groups, memories=memories, skills=skills, persona=persona,
                trace=trace, before_tool=before_tool, tracer=tracer, runtime=runtime, acceptance=acceptance)
        if runtime is not None:
            from x_claw.agent.durable import run_durable
            return await run_durable(self, runtime, model, messages, context=context, model_config=model_config,
                history_groups=history_groups, memories=memories, skills=skills, persona=persona, trace=trace, tracer=tracer, acceptance=acceptance)
        conversation = messages[:]
        groups = history_groups or []
        tool_events: list[dict[str, Any]] = []
        recalled_skills = {}
        reflection_state = ReflectionGate.blank_state()
        try:
            async with asyncio.timeout(self.timeout_seconds):
                for step in range(1, self.max_steps + 1):
                    if context and model_config:
                        memory_diagnostics = {}
                        skill_diagnostics = {}
                        budget_diagnostics = {}
                        model_messages, groups = context.fit(groups, conversation, self.tools.schemas, model_config, memories=memories, memory_diagnostics=memory_diagnostics, skills=skills, skill_diagnostics=skill_diagnostics, persona=persona, budget_diagnostics=budget_diagnostics)
                        if trace:
                            await trace(step, "context_budget", budget_diagnostics)
                            await trace(step, "memory_selection", memory_diagnostics)
                            await trace(step, "skill_selection", skill_diagnostics)
                    else:
                        model_messages = [{"role": "system", "content": self.prompts.render("system", search_enabled="web_search" in self.tools.catalog, knowledge_enabled="knowledge_search" in self.tools.catalog)}, *conversation]
                    if trace:
                        await trace(step, "model_request", model_messages)
                    model_started = time.monotonic()
                    model_step_id = await tracer.start("model", model, {"messages": model_messages, "message_count": len(model_messages), "input_chars": len(str(model_messages)), "tool_count": len(self.tools.schemas)}) if tracer else None
                    try:
                        if tracer and model_step_id:
                            with model_scope(tracer.run_id, model_step_id):
                                answer = await self.models.chat(model, model_messages, self.tools.schemas)
                        else:
                            answer = await self.models.chat(model, model_messages, self.tools.schemas)
                    except BaseException as exc:
                        if tracer and model_step_id:
                            await tracer.finish(model_step_id, "failed", error=exc)
                        raise
                    if tracer and model_step_id:
                        await tracer.finish(model_step_id, "succeeded", {"message": answer, "output_chars": len(str(answer)), "tool_call_count": len(answer.get("tool_calls") or [])})
                    if trace:
                        await trace(step, "model_response", {"message": answer, "elapsed_ms": round((time.monotonic() - model_started) * 1000, 1)})
                    calls = answer.get("tool_calls") or []
                    if not calls:
                        if not isinstance(answer.get('content'), str) or not answer['content'].strip():
                            if trace:
                                await trace(step, 'model_retry', {'reason': 'empty_response'})
                            continue
                        return {"content": answer.get("content") or "", "steps": step, "tool_calls": tool_events,
                                "recalled_skills": list(recalled_skills.values())}
                    conversation.append({"role": "assistant", "content": answer.get("content"), "tool_calls": calls})
                    step_events: list[dict[str, Any]] = []
                    for call in calls:
                        function = call.get("function") or {}
                        name = function.get("name", "")
                        arguments = function.get("arguments", "{}")
                        tool_step_id = await tracer.start("tool", name, {"call_id": call.get("id"), "arguments": safe_arguments(arguments)}) if tracer else None
                        tool_started = time.monotonic()
                        try:
                            if before_tool:
                                await before_tool()
                            result = await self.tools.execute(name, arguments)
                        except BaseException as exc:
                            if tracer and tool_step_id:
                                await tracer.finish(tool_step_id, "failed", error=exc)
                            raise
                        try:
                            parsed_result = json.loads(result)
                            tool_failed = isinstance(parsed_result, dict) and "error" in parsed_result
                        except (ValueError, TypeError):
                            tool_failed = False
                        if name == "load_skill" and not tool_failed and isinstance(parsed_result, dict):
                            recalled_skills[parsed_result["id"]] = {key: parsed_result[key] for key in ("id", "name", "version")}
                        if tracer and tool_step_id:
                            await tracer.finish(tool_step_id, "failed" if tool_failed else "succeeded", {"result": result})
                        if trace:
                            await trace(step, "tool_result", {"name": name, "arguments": safe_arguments(arguments), "result": result, "elapsed_ms": round((time.monotonic() - tool_started) * 1000, 1)})
                        conversation.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": result})
                        tool_events.append({"name": name, "arguments": safe_arguments(arguments), "result": result,
                                            "status": "failed" if tool_failed else "succeeded"})
                        try:
                            step_args = json.loads(arguments) if isinstance(arguments, str) else arguments
                        except (ValueError, TypeError):
                            step_args = {}
                        step_events.append({"name": name, "arguments": step_args if isinstance(step_args, dict) else {}, "result": result})
                    hint = self.gate.step(reflection_state, step_events)
                    if hint:
                        conversation.append({"role": "user", "content": hint})
                        if trace:
                            await trace(step, "reflection", {"hint": hint, "state": dict(reflection_state)})
                raise AgentError(f"Maximum model steps reached ({self.max_steps})")
        except TimeoutError as exc:
            raise AgentError(f"Agent timed out after {self.timeout_seconds:g} seconds") from exc
