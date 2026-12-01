"""Entry-point-neutral orchestration for conversations."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace

from ..agents.registry import AgentRegistry
from ..config import AppConfig
from ..providers.manager import ProviderManager
from .inbox import AgentInbox
from .turn import TurnExecutor
from .routing import RoutingRequest, RoutingService
from .turn_models import TurnHooks, TurnRequest
from ..skills import SkillRegistry
from ..skills import SkillSelector
from ..tools import ToolPolicy
from ..tools import ToolRegistry


@dataclass(frozen=True, slots=True)
class ChatCommand:
    message: str
    session_id: str | None = None
    provider: str | None = None
    model: str | None = None


class ConversationService:
    def __init__(
        self,
        config: AppConfig,
        agents: AgentRegistry,
        models: ProviderManager,
        inbox: AgentInbox,
        turn_executor: TurnExecutor,
        *,
        skills: SkillRegistry | None = None,
        tools: ToolRegistry | None = None,
        routing: RoutingService | None = None,
    ) -> None:
        self.config = config
        self.agents = agents
        self.models = models
        self.inbox = inbox
        self.turn_executor = turn_executor
        self.skills = skills or SkillRegistry()
        self.tools = tools
        self.routing = routing or RoutingService()
        if not self.skills.list():
            self.skills.discover(config.skill_directories)

    async def chat(
        self,
        command: ChatCommand,
        history,
        request_id: str,
        *,
        stream_handler=None,
        event_listener=None,
        approval_handler=None,
        interaction_source: str = "application",
    ):
        session_id = command.session_id
        if session_id is None:
            raise ValueError("ConversationService.chat 需要明确的 session_id")

        available_agents = tuple(agent.name for agent in self.agents.list())
        routing = self.routing.route(RoutingRequest(
            query=command.message,
            available_agents=available_agents,
            default_agent=self.config.default_agent,
            clarify=_needs_clarification(command.message),
        ))
        if routing.execution_mode == "clarify":
            from .turn_models import ClarificationResult
            return ClarificationResult(routing.clarification or "请补充你希望完成的目标。", session_id)
        agent = self.agents.get(routing.primary_agent)
        tool_rules = dict(self.config.tool_policy)
        tool_rules.update(agent.tool_policy)
        for tool_name in (self.tools.names() if self.tools else set(agent.tools)):
            if tool_name not in agent.tools:
                tool_rules[tool_name] = "deny"
        usable_tools = ToolPolicy(tool_rules).visible_tools(self.tools.names() if self.tools else set(agent.tools))
        selection = SkillSelector().select(
            self.skills, query=command.message, available_tools=usable_tools,
            allowed_skills=set(agent.skills),
            limit=self.config.max_selected_skills,
        )
        selected = tuple(match.descriptor.metadata.name for match in selection.matches)
        routing = replace(
            routing,
            skills=selected,
            execution_mode="single_with_skills" if selected else "single",
        )
        provider_name = command.provider or agent.provider
        model_name = command.model or (
            agent.model if provider_name == agent.provider else None
        )
        selection_source = (
            "request_override"
            if command.provider is not None or command.model is not None
            else "agent_default"
        )
        model_selection = self.models.select(
            provider_name,
            model=model_name,
            source=selection_source,
        )
        provider = self.models.get(
            model_selection.provider,
            model=model_selection.model,
        )
        fallback_providers = self.models.fallback_chain(model_selection)
        followups = self.inbox.consume_followups(session_id)

        request = TurnRequest(
            session_id=session_id,
            request_id=request_id,
            query=command.message,
            history=tuple(history),
            agent_spec=agent,
            provider=provider,
            fallback_providers=fallback_providers,
            model_selection=model_selection,
            followups=followups,
            interaction_source=interaction_source,
            routing=routing,
            selected_skills=selected,
        )
        hooks = TurnHooks(
            stream_handler=stream_handler,
            event_listener=event_listener,
            approval_handler=approval_handler,
            steer_supplier=lambda: self.inbox.consume_steers(session_id),
            cancel_reason_supplier=lambda: self.inbox.consume_cancel_reason(request_id),
        )
        return await self.turn_executor.execute(request, hooks=hooks)

    run_chat = chat


def _needs_clarification(query: str) -> bool:
    normalized = query.strip().lower()
    return normalized in {"", "帮我", "帮我看看", "处理一下", "搞一下", "看一下", "继续"}
