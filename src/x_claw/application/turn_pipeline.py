"""Single-Agent conversation use case shared by every entry point."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..agents.loop import AgentLoop
from ..config import AppConfig
from ..core.budget import BudgetLimits
from ..core.context import CompactionResult, ContextCompactor, ContextSelection
from ..core.tokens import TokenCounter
from ..core.models import Message
from ..memory import ExtractiveSummarizer, MemoryExtractor
from ..observability import RunRecorder
from ..prompts import ASSISTANT_SYSTEM_PROMPT, assemble_system_prompt
from ..storage import (
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
)
from ..tools import (
    ToolContext,
    ToolPipeline,
    ToolPolicy,
    ToolRegistry,
)
from ..skills import SkillRegistry
from .context import extract_memory_candidates, select_skills, update_summary
from .turn_models import TurnHooks, TurnOptions, TurnRequest, TurnResult, TurnState


class TurnExecutor:
    """Stable public entry point for one resolved turn."""

    def __init__(
        self,
        config: AppConfig,
        sessions: SessionStore,
        runs: RunStore,
        memories: MemoryStore,
        summaries: SummaryStore,
        tools: ToolRegistry,
        *,
        memory_extractor: MemoryExtractor | None = None,
        skills: SkillRegistry | None = None,
    ) -> None:
        self.pipeline = TurnPipeline(
            config,
            sessions,
            runs,
            memories,
            summaries,
            tools,
            memory_extractor=memory_extractor,
            skills=skills,
        )

    async def execute(
        self,
        request: TurnRequest,
        *,
        hooks: TurnHooks | None = None,
        options: TurnOptions | None = None,
    ) -> TurnResult:
        return await self.pipeline.execute(
            request,
            hooks or TurnHooks(),
            options or TurnOptions(),
        )


@dataclass(frozen=True, slots=True)
class _TurnCapabilities:
    tool_pipeline: ToolPipeline
    context_compactor: ContextCompactor
    agent_loop: AgentLoop
    provider_context_window: int
    reserved_output_tokens: int
    effective_context_tokens: int


@dataclass(frozen=True, slots=True)
class _PreparedTurnContext:
    selection: ContextSelection
    memory_scope: str
    memory_enabled: bool
    system_prompt: str


class _TurnTimeout(Exception):
    def __init__(self, agent_loop: AgentLoop) -> None:
        self.agent_loop = agent_loop


class TurnPipeline:
    """Advance one turn through explicit preparation and execution stages."""

    def __init__(
        self,
        config: AppConfig,
        sessions: SessionStore,
        runs: RunStore,
        memories: MemoryStore,
        summaries: SummaryStore,
        tools: ToolRegistry,
        *,
        memory_extractor: MemoryExtractor | None = None,
        skills: SkillRegistry | None = None,
    ) -> None:
        self.config = config
        self.sessions = sessions
        self.runs = runs
        self.memories = memories
        self.summaries = summaries
        self.tools = tools
        self.memory_extractor = memory_extractor
        self.skills = skills or SkillRegistry()
        if not self.skills.list():
            self.skills.discover(config.skill_directories)

    async def execute(
        self,
        request: TurnRequest,
        hooks: TurnHooks,
        options: TurnOptions,
    ) -> TurnResult:
        state = self.begin(request, hooks, options)
        try:
            capabilities = self.resolve_capabilities(state)
            context = self.build_context(state, capabilities)
            answer = await self.run_agent(state, capabilities, context)
            self.persist_memory(state, context)
        except _TurnTimeout as exc:
            self.fail_timeout(state, exc.agent_loop)
            raise RuntimeError("Run 超过最大执行时间") from exc
        except asyncio.CancelledError:
            self.cancel(state)
            raise
        except Exception as exc:
            self.fail(state, exc)
            raise
        return self.complete(state, answer)

    def begin(
        self,
        request: TurnRequest,
        hooks: TurnHooks,
        options: TurnOptions,
    ) -> TurnState:
        provider = request.provider
        agent = request.agent_spec
        lineage = options.lineage
        run_id = self.runs.start(
            request.session_id,
            provider.name,
            provider.model,
            parent_run_id=lineage.parent_run_id,
            root_run_id=lineage.root_run_id,
            task_id=lineage.task_id,
            agent_name=agent.name if agent else None,
            request_id=request.request_id,
        )
        self._guard_abandoned_run(run_id)
        recorder = RunRecorder(
            request.session_id,
            run_id,
            self.sessions,
            self.runs,
            self.config.workspace / "logs",
            request_id=request.request_id,
            provider=provider.name,
            model=provider.model,
            source=request.interaction_source,
            agent_name=agent.name if agent else None,
            event_listener=hooks.event_listener,
        )
        state = TurnState(request, hooks, options, run_id, recorder)
        recorder.emit(
            "run.started",
            {
                "provider": provider.name,
                "model": provider.model,
                "agent": agent.name if agent else None,
                "parent_run_id": lineage.parent_run_id,
                "root_run_id": lineage.root_run_id or run_id,
                "task_id": lineage.task_id,
                "request_id": request.request_id,
            },
        )
        recorder.emit(
            "model.selected",
            {
                "provider": provider.name,
                "model": provider.model,
                "source": request.model_selection.source if request.model_selection else "direct",
            },
        )
        if agent:
            recorder.emit("agent.resolved", agent.resolution_snapshot())
        if request.routing:
            decision = request.routing
            recorder.emit(
                "routing.decided",
                {
                    "name": decision.intent.name,
                    "recommended_agent": decision.primary_agent,
                    "confidence": decision.confidence,
                    "reason": decision.reason,
                    "strategy": decision.strategy,
                    "execution_mode": decision.execution_mode,
                    "skills": list(decision.skills),
                },
            )
        return state

    def resolve_capabilities(self, state: TurnState) -> _TurnCapabilities:
        request, hooks, options = state.request, state.hooks, state.options
        config, provider, agent = self.config, request.provider, request.agent_spec
        rules = dict(config.tool_policy)
        if agent:
            rules.update(agent.tool_policy)
            for name in self.tools.names() - set(agent.tools):
                rules[name] = "deny"
        tool_pipeline = ToolPipeline(
            self.tools,
            ToolPolicy(rules),
            ToolContext(
                session_id=request.session_id,
                run_id=state.run_id,
                workspace=config.tool_workspace,
                artifact_dir=config.workspace / "artifacts",
                timeout_seconds=config.tool_timeout_seconds,
                max_result_chars=config.max_tool_result_chars,
                max_file_read_bytes=config.max_file_read_bytes,
                max_search_results=config.max_search_results,
                approval_handler=hooks.approval_handler,
            ),
        )
        provider_config = config.providers.get(provider.name)
        context_window = (
            provider_config.context_window
            if provider_config
            else config.max_context_tokens
        )
        output_reserve = provider_config.max_output_tokens if provider_config else 1024
        effective_tokens = (
            min(config.max_context_tokens, max(1, context_window - output_reserve - 64))
            if provider_config else config.max_context_tokens
        )
        compactor = ContextCompactor(
            max_messages=config.max_context_messages,
            max_tokens=effective_tokens,
            max_tool_result_chars=min(config.max_tool_result_chars, 4000),
            token_counter=TokenCounter(provider.model),
        )
        budget = options.budget
        agent_loop = AgentLoop(
            provider,
            self.tools,
            max_steps=agent.max_steps if agent else config.max_steps,
            tool_executor=tool_pipeline,
            budget_limits=budget.limits or BudgetLimits(
                max_duration_seconds=config.run_timeout_seconds,
                max_model_requests=config.max_model_requests_per_run,
                max_tool_calls=config.max_tool_calls_per_run,
                max_total_tokens=config.max_total_tokens_per_run,
                max_estimated_cost_usd=config.max_estimated_cost_usd,
                input_cost_per_million=(
                    provider_config.input_cost_per_million if provider_config else 0
                ),
                output_cost_per_million=(
                    provider_config.output_cost_per_million if provider_config else 0
                ),
            ),
            aggregate_budget=budget.aggregate_budget,
            aggregate_observer=budget.aggregate_observer,
            aggregate_context=dict(budget.aggregate_context),
            aggregate_input_cost_per_million=(
                provider_config.input_cost_per_million if provider_config else 0
            ),
            aggregate_output_cost_per_million=(
                provider_config.output_cost_per_million if provider_config else 0
            ),
            context_compactor=compactor,
            fallback_providers=request.fallback_providers,
            steer_supplier=hooks.steer_supplier,
        )
        return _TurnCapabilities(
            tool_pipeline,
            compactor,
            agent_loop,
            context_window,
            output_reserve,
            effective_tokens,
        )

    def build_context(
        self,
        state: TurnState,
        capabilities: _TurnCapabilities,
    ) -> _PreparedTurnContext:
        request, recorder, config = state.request, state.recorder, self.config
        followups = []
        for content in request.followups:
            message = Message(role="user", content=f"[followup] {content}")
            followups.append(message)
            recorder.record_message(message)
            recorder.emit("inbox.followup.consumed", {"message": content})
        skills = select_skills(
            config,
            self.tools,
            recorder,
            available_tools=capabilities.tool_pipeline.available_tools,
            allowed_skills=set(request.agent_spec.skills) if request.agent_spec else None,
            selected_skills=request.selected_skills,
            registry=self.skills,
        )
        history = (
            [*request.history, *followups]
            if request.history is not None
            else [*self.sessions.get_history(request.session_id, limit=config.max_context_messages), *followups]
        )
        selection = capabilities.context_compactor.compact(
            history,
            current_query=request.query,
            reason="threshold",
        )
        self._emit_context_events(state, capabilities, selection)
        summary = update_summary(
            self.sessions,
            self.summaries,
            request.session_id,
            selection.dropped_count,
            recorder,
            summary_max_chars=config.summary_max_chars,
            retained_count=max(0, selection.selected_count - len(followups)),
        )
        memory_scope = request.agent_spec.memory_scope if request.agent_spec else "shared"
        memory_enabled = memory_scope != "none"
        memory_session_id = request.session_id if memory_scope == "session" else None
        recalled = self._recall_memories(state, memory_scope, memory_session_id, memory_enabled)
        base = request.agent_spec.system_prompt if request.agent_spec else ASSISTANT_SYSTEM_PROMPT
        summary_content = summary['content'] if summary else None
        summary_disabled = False
        tools = self.tools.schemas(capabilities.tool_pipeline.available_tools)
        while True:
            prompt = assemble_system_prompt(base, summary=summary_content, memories=recalled, skills=skills)
            try:
                planned = capabilities.context_compactor.plan([
                    Message(role='system', content=prompt.render()),
                    *selection.messages, Message(role='user', content=request.query),
                ], tools=tools)
                if planned.dropped_count:
                    updated = update_summary(
                        self.sessions, self.summaries, request.session_id, 0, recorder,
                        summary_max_chars=config.summary_max_chars,
                        retained_count=max(0, len(planned.messages) - 2 - sum(any(m is f for m in planned.messages) for f in followups)),
                    )
                    if updated and (not summary or updated['covered_message_id'] > summary['covered_message_id']):
                        summary = updated
                        if not summary_disabled:
                            summary_content = updated['content']
                            continue
                break
            except ValueError:
                if skills:
                    skills = skills[:-1]
                elif recalled:
                    recalled = recalled[:-1]
                elif summary_content:
                    summary_disabled = True
                    if len(summary_content) > 300:
                        summary_content = ExtractiveSummarizer(
                            max_chars=max(200, len(summary_content) // 2),
                        ).summarize([], previous_summary=summary_content)
                    else:
                        summary_content = None
                else:
                    raise
                recorder.emit('context.optional_section.dropped', {'reason': 'input_budget'})
        selection = CompactionResult(planned.messages[1:-1], selection.loaded_count, len(planned.messages) - 2,
            selection.loaded_count - len(planned.messages) + 2, planned.estimated_tokens,
            planned.trimmed_tool_results, planned.reason)
        recorder.emit('context.request.planned', {'input_tokens': planned.estimated_tokens, 'token_count_method': capabilities.context_compactor.token_counter.method, 'input_budget': capabilities.effective_context_tokens})
        sections = prompt.snapshot()
        for item in recalled:
            self.memories.record_usage(item, state.run_id, request.query)
        if recalled:
            recorder.emit('memory.injected', {'memory_ids': [item.id for item in recalled], 'scope': memory_scope})
        if summary_content and summary:
            recorder.emit('summary.injected', {'covered_message_id': summary['covered_message_id'], 'version': summary['version']})
        recorder.set_prompt_sections(sections)
        recorder.emit(
            "prompt.resolved",
            {"sections": sections, "total_chars": len(prompt.render())},
        )
        return _PreparedTurnContext(selection, memory_scope, memory_enabled, prompt.render())

    async def run_agent(
        self,
        state: TurnState,
        capabilities: _TurnCapabilities,
        context: _PreparedTurnContext,
    ) -> str:
        try:
            async with asyncio.timeout(self.config.run_timeout_seconds):
                answer, _ = await capabilities.agent_loop.run(
                    state.request.query,
                    context.selection.messages,
                    observer=state.recorder,
                    system_prompt=context.system_prompt,
                    stream_handler=state.hooks.stream_handler,
                )
                return answer
        except TimeoutError as exc:
            raise _TurnTimeout(capabilities.agent_loop) from exc

    def persist_memory(self, state: TurnState, context: _PreparedTurnContext) -> None:
        if context.memory_enabled:
            extract_memory_candidates(
                self.memories,
                self.sessions,
                state.recorder,
                state.request.session_id,
                state.run_id,
                state.request.query,
                scope=context.memory_scope,
                extractor=self.memory_extractor,
            )

    def complete(self, state: TurnState, answer: str) -> TurnResult:
        state.recorder.emit("run.completed", {"result": answer})
        self.runs.finish(state.run_id, status="completed")
        return TurnResult(
            answer,
            state.request.session_id,
            state.run_id,
            state.recorder.system_log_path,
            state.recorder.model_log_path,
        )

    def fail_timeout(self, state: TurnState, agent_loop: AgentLoop) -> None:
        state.recorder.emit(
            "budget.exceeded",
            {
                "dimension": "duration_seconds",
                "limit": self.config.run_timeout_seconds,
                "actual": self.config.run_timeout_seconds,
                **agent_loop.budget.snapshot(),
            },
        )
        state.recorder.emit(
            "run.failed",
            {"error": "BudgetExceeded", "message": "Run 超过最大执行时间"},
        )
        self.runs.finish(state.run_id, status="failed", error="BudgetExceeded: duration_seconds")

    def cancel(self, state: TurnState) -> None:
        supplier = state.hooks.cancel_reason_supplier
        reason = (supplier() if supplier else None) or "parent_cancelled"
        state.recorder.emit("run.cancelled", {"reason": reason, "cancelled_at": "agent_runtime"})
        self.runs.finish(state.run_id, status="cancelled", error=reason)

    def fail(self, state: TurnState, error: Exception) -> None:
        state.recorder.emit("run.failed", {"error": type(error).__name__, "message": str(error)})
        self.runs.finish(state.run_id, status="failed", error=f"{type(error).__name__}: {error}")

    def _guard_abandoned_run(self, run_id: str) -> None:
        owner_task = asyncio.current_task()
        if owner_task is None:
            return

        def finish(completed: asyncio.Task) -> None:
            if completed.cancelled():
                status, error = "cancelled", "task_cancelled_before_run_cleanup"
            else:
                task_error = completed.exception()
                status = "failed"
                error = (
                    f"{type(task_error).__name__}: {task_error}"
                    if task_error
                    else "execution_ended_without_terminal_status"
                )
            try:
                self.runs.finish_if_running(run_id, status=status, error=error)
            except Exception:
                return

        owner_task.add_done_callback(finish)

    def _emit_context_events(
        self,
        state: TurnState,
        capabilities: _TurnCapabilities,
        selection: ContextSelection,
    ) -> None:
        recorder, config = state.recorder, self.config
        recorder.emit(
            "context.history.loaded",
            {
                "loaded_messages": selection.loaded_count,
                "selected_messages": selection.selected_count,
                "dropped_messages": selection.dropped_count,
                "estimated_tokens": selection.estimated_tokens,
                "max_context_messages": config.max_context_messages,
                "max_context_tokens": config.max_context_tokens,
                "provider_context_window": capabilities.provider_context_window,
                "reserved_output_tokens": capabilities.reserved_output_tokens,
                "effective_context_tokens": capabilities.effective_context_tokens,
                "trimmed_tool_results": selection.trimmed_tool_results,
            },
        )
        if selection.trimmed_tool_results:
            recorder.emit(
                "context.tool_results.compacted",
                {
                    "trimmed_tool_results": selection.trimmed_tool_results,
                    "reason": selection.reason,
                },
            )
        if selection.dropped_count:
            recorder.emit(
                "context.history.trimmed",
                {
                    "dropped_messages": selection.dropped_count,
                    "reason": "context_budget",
                },
            )

    def _recall_memories(
        self,
        state: TurnState,
        scope: str,
        session_id: str | None,
        enabled: bool,
    ):
        recorder, query = state.recorder, state.request.query
        recorder.emit(
            "memory.search.started",
            {
                "query": query,
                "limit": self.config.memory_search_limit,
                "enabled": enabled,
                "scope": scope,
                "session_id": session_id,
                "preloaded": False,
                **self.memories.search_profile(),
            },
        )
        recalled = (
            self.memories.search(
                query,
                limit=self.config.memory_search_limit,
                scope=scope,
                session_id=session_id,
            )
            if enabled
            else []
        )
        recorder.emit(
            "memory.search.completed",
            {
                "count": len(recalled),
                "scope": scope,
                "session_id": session_id,
                "preloaded": False,
                "results": [
                    {
                        "memory_id": item.id,
                        "kind": item.kind,
                        "content": item.content,
                        "score": item.score,
                        "keyword_score": item.keyword_score,
                        "vector_score": item.vector_score,
                        "importance_score": item.importance_score,
                        "recency_score": item.recency_score,
                        "source_session_id": item.source_session_id,
                        "source_run_id": item.source_run_id,
                    }
                    for item in recalled
                ],
            },
        )
        return recalled
