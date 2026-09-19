"""Entry-point-neutral orchestration for single- and multi-Agent conversations."""

from __future__ import annotations

from dataclasses import dataclass

from ..agents.registry import AgentRegistry
from ..config import AppConfig
from ..providers.manager import ProviderManager
from .inbox import AgentInbox
from .multi_agent import MultiAgentExecutor, MultiAgentHooks, MultiAgentRequest
from .routing import RoutingRequest, RoutingService
from .turn import TurnExecutor
from .turn_models import TurnHooks, TurnRequest


@dataclass(frozen=True, slots=True)
class ChatCommand:
    message: str
    session_id: str | None = None
    agent: str | None = None
    provider: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class MultiAgentCommand:
    message: str
    session_id: str | None = None
    supervisor: str = "supervisor"
    workers: tuple[str, ...] | None = None
    provider: str | None = None
    model: str | None = None


class ConversationService:
    def __init__(
        self,
        config: AppConfig,
        agents: AgentRegistry,
        routing: RoutingService,
        models: ProviderManager,
        inbox: AgentInbox,
        turn_executor: TurnExecutor,
        *,
        multi_executor: MultiAgentExecutor | None = None,
    ) -> None:
        self.config = config
        self.agents = agents
        self.routing = routing
        self.models = models
        self.inbox = inbox
        self.turn_executor = turn_executor
        self.multi_executor = multi_executor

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

        routing = self.routing.route(
            RoutingRequest(
                query=command.message,
                available_agents=tuple(agent.name for agent in self.agents.list()),
                default_agent=self.config.default_agent,
                explicit_agent=command.agent,
            )
        )
        agent = self.agents.get(routing.primary_agent)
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
        )
        hooks = TurnHooks(
            stream_handler=stream_handler,
            event_listener=event_listener,
            approval_handler=approval_handler,
            steer_supplier=lambda: self.inbox.consume_steers(session_id),
            cancel_reason_supplier=lambda: self.inbox.consume_cancel_reason(request_id),
        )
        return await self.turn_executor.execute(request, hooks=hooks)

    async def multi(
        self,
        command: MultiAgentCommand,
        request_id: str,
        *,
        stream_handler=None,
        event_listener=None,
        approval_handler=None,
        interaction_source: str = "application",
    ):
        if self.multi_executor is None:
            raise RuntimeError("ConversationService 未配置多 Agent 执行器")
        return await self.multi_executor.execute(
            MultiAgentRequest(
                message=command.message,
                session_id=command.session_id,
                supervisor=command.supervisor,
                workers=command.workers,
                provider=command.provider,
                model=command.model,
                interaction_source=interaction_source,
                request_id=request_id,
            ),
            hooks=MultiAgentHooks(
                stream_handler=stream_handler,
                event_listener=event_listener,
                approval_handler=approval_handler,
            ),
        )

    run_chat = chat
    run_multi = multi
