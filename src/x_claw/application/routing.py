"""Layered policy for selecting how and where a request executes."""

from __future__ import annotations

from dataclasses import dataclass

from .intent import Intent, IntentService


@dataclass(frozen=True, slots=True)
class RoutingRequest:
    query: str
    available_agents: tuple[str, ...]
    default_agent: str
    explicit_agent: str | None = None
    available_skills: tuple[str, ...] = ()
    allowed_skills: tuple[str, ...] = ()
    skill_candidates: tuple[str, ...] = ()
    clarify: bool = False


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    intent: Intent
    agents: tuple[str, ...]
    confidence: float
    reason: str
    strategy: str
    execution_mode: str = "single"
    skills: tuple[str, ...] = ()
    clarification: str | None = None

    @property
    def primary_agent(self) -> str:
        return self.agents[0]


@dataclass(frozen=True, slots=True)
class _RouteCandidate:
    agent: str
    strategy: str
    reason: str


class RuleRouter:
    """Map classified intents to deterministic Agent candidates."""

    _intent_agents = {"review": "reviewer", "code_research": "researcher"}

    def select(self, intent: Intent, *, default_agent: str) -> _RouteCandidate:
        agent = self._intent_agents.get(intent.name)
        if agent is None:
            return _RouteCandidate(default_agent, "default", "通用意图使用默认 Agent")
        return _RouteCandidate(agent, "rule", intent.reason)


class RoutePolicy:
    """Validate route candidates and apply explicit fallback policy."""

    def decide(
        self,
        request: RoutingRequest,
        intent: Intent,
        candidate: _RouteCandidate,
    ) -> RoutingDecision:
        available = set(request.available_agents)
        if request.default_agent not in available:
            raise ValueError(f"默认 Agent 不可用: {request.default_agent}")
        if candidate.agent in available:
            return RoutingDecision(
                intent=intent,
                agents=(candidate.agent,),
                confidence=intent.confidence,
                reason=candidate.reason,
                strategy=candidate.strategy,
            )
        if candidate.strategy == "explicit":
            raise ValueError(f"Agent 不可用: {candidate.agent}")
        reason = f"候选 Agent {candidate.agent} 不可用，回退到 {request.default_agent}"
        return RoutingDecision(
            intent=intent,
            agents=(request.default_agent,),
            confidence=intent.confidence,
            reason=reason,
            strategy="fallback",
        )


class RoutingService:
    """Coordinate explicit, classification, rule and policy routing layers."""

    def __init__(
        self,
        intents: IntentService | None = None,
        rules: RuleRouter | None = None,
        policy: RoutePolicy | None = None,
    ) -> None:
        self.intents = intents or IntentService()
        self.rules = rules or RuleRouter()
        self.policy = policy or RoutePolicy()

    def route(self, request: RoutingRequest) -> RoutingDecision:
        if request.clarify and not request.explicit_agent:
            return RoutingDecision(
                Intent("clarify", 1.0, "请求缺少明确目标"), (), 1.0,
                "请求缺少明确目标", "rule", "clarify",
                clarification="你希望我具体帮你完成什么？",
            )
        if request.explicit_agent:
            intent = Intent("explicit", 1.0, "用户明确选择 Agent")
            candidate = _RouteCandidate(
                request.explicit_agent,
                "explicit",
                intent.reason,
            )
        else:
            intent = self.intents.detect(request.query)
            candidate = self.rules.select(intent, default_agent=request.default_agent)
        decision = self.policy.decide(request, intent, candidate)
        available_skills = set(request.available_skills)
        allowed_skills = set(request.allowed_skills)
        skills = tuple(
            name for name in request.skill_candidates
            if name in available_skills and name in allowed_skills
        )
        skills = skills[:3]
        return RoutingDecision(
            decision.intent, decision.agents, decision.confidence,
            decision.reason, decision.strategy,
            "single_with_skills" if skills else "single", skills=skills,
        )
