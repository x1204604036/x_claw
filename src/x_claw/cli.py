from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from .agents import (
    AgentRegistry,
    AgentSpec,
    AgentTaskResult,
    MultiAgentSupervisor,
)
from .config import AppConfig
from .core.budget import BudgetExceeded, BudgetLimits, BudgetTracker
from .core.context import ContextWindow
from .core.models import Message
from .core.runtime import AgentRuntime
from .memory import (
    ExtractiveSummarizer,
    MemoryExtractor,
    RuleBasedMemoryExtractor,
    build_augmented_system_prompt,
)
from .observability import RunRecorder, write_audit_event, write_system_event
from .providers import create_provider
from .skills import SkillContent, SkillRegistry, SkillSelector
from .storage import (
    AgentTaskStore,
    Database,
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from .tools import (
    ApprovalHandler,
    CalculatorTool,
    ToolContext,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
)
from .tools.builtin import (
    FileInfoTool,
    ListFilesTool,
    ReadFileTool,
    SearchTextTool,
    WriteFileTool,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="x-claw")
    parser.add_argument("--config", type=Path, help="TOML 配置文件路径")
    subparsers = parser.add_subparsers(dest="command", required=True)

    chat = subparsers.add_parser("chat", help="执行单轮或交互式多轮对话")
    chat.add_argument("message", nargs="?", help="消息；省略时进入交互模式")
    chat.add_argument("--session", help="继续指定 Session；不传则自动创建")
    chat.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="发送首条消息后继续交互式聊天",
    )
    chat.add_argument(
        "--provider",
        choices=["qwen", "openai", "ollama"],
        help="覆盖当前 Agent 继承或显式配置的 Provider",
    )
    chat.add_argument("--model", help="覆盖本轮模型；必须出现在 Provider 的 models 中")
    chat.add_argument("--agent", help="使用指定 Agent；默认为 default_agent")

    agent = subparsers.add_parser("agent", help="查看 Agent 定义")
    agent_commands = agent.add_subparsers(dest="agent_command", required=True)
    agent_commands.add_parser("list", help="列出 Agent")
    agent_show = agent_commands.add_parser("show", help="显示 Agent 详情")
    agent_show.add_argument("name")

    multi = subparsers.add_parser("multi-run", help="Supervisor 并行委派 Worker")
    multi.add_argument("message", help="需要协作完成的任务")
    multi.add_argument("--session", help="关联的根 Session")
    multi.add_argument("--supervisor", default="supervisor", help="Supervisor Agent")
    multi.add_argument("--provider", help="覆盖 Supervisor Provider")
    multi.add_argument("--model", help="覆盖 Supervisor 模型")
    multi.add_argument(
        "--worker",
        action="append",
        dest="workers",
        help="Worker Agent，可重复传入",
    )
    session = subparsers.add_parser("session", help="查看持久化会话")
    session_commands = session.add_subparsers(dest="session_command", required=True)
    session_commands.add_parser("list", help="列出会话")
    session_show = session_commands.add_parser("show", help="显示会话消息")
    session_show.add_argument("session_id")

    run = subparsers.add_parser("run", help="查看 Agent 执行轨迹")
    run_commands = run.add_subparsers(dest="run_command", required=True)
    run_list = run_commands.add_parser("list", help="列出最近 Run")
    run_list.add_argument("--limit", type=int, default=20)
    run_list.add_argument(
        "--status",
        choices=[
            "running",
            "completed",
            "failed",
            "cancelled",
            "budget_exceeded",
        ],
    )
    run_list.add_argument("--agent", dest="agent_name")
    run_show = run_commands.add_parser("show", help="显示 Run 及所有事件")
    run_show.add_argument("run_id")

    memory = subparsers.add_parser("memory", help="管理候选记忆和长期记忆")
    memory_commands = memory.add_subparsers(dest="memory_command", required=True)
    memory_commands.add_parser("pending", help="列出待确认候选记忆")
    memory_commands.add_parser("list", help="列出已确认长期记忆")
    memory_approve = memory_commands.add_parser("approve", help="批准候选记忆")
    memory_approve.add_argument("candidate_id")
    memory_reject = memory_commands.add_parser("reject", help="拒绝候选记忆")
    memory_reject.add_argument("candidate_id")
    memory_forget = memory_commands.add_parser("forget", help="软删除长期记忆")
    memory_forget.add_argument("memory_id")
    memory_search = memory_commands.add_parser("search", help="测试长期记忆检索")
    memory_search.add_argument("query")
    memory_search.add_argument(
        "--scope",
        choices=["shared", "session"],
        default="shared",
        help="检索共享或当前 Session 记忆",
    )
    memory_search.add_argument(
        "--session",
        dest="memory_session_id",
        help="scope=session 时必填",
    )

    skill = subparsers.add_parser("skill", help="发现、校验和匹配 Skill")
    skill_commands = skill.add_subparsers(dest="skill_command", required=True)
    skill_commands.add_parser("list", help="列出可用 Skill 元数据")
    skill_show = skill_commands.add_parser("show", help="显示 Skill 完整内容")
    skill_show.add_argument("name")
    skill_commands.add_parser("validate", help="校验所有 Skill")
    skill_match = skill_commands.add_parser("match", help="测试 Query 的 Skill 匹配")
    skill_match.add_argument("query")

    tool = subparsers.add_parser("tool", help="查看 Tool 与权限策略")
    tool_commands = tool.add_subparsers(dest="tool_command", required=True)
    tool_commands.add_parser("list", help="列出已注册 Tool、Policy 与可见性")
    serve = subparsers.add_parser("serve", help="启动 HTTP API 和 Web 对话页面")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: list[str] | None = None, *, provider_factory=create_provider) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        from .api import create_app

        import uvicorn

        uvicorn.run(
            create_app(args.config, provider_factory=provider_factory),
            host=args.host,
            port=args.port,
            log_level="info",
        )
        return
    config = AppConfig.load(args.config)
    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    sessions = SessionStore(database)
    runs = RunStore(database)
    memories = create_memory_store(config, database)
    summaries = SummaryStore(database)
    agent_registry = AgentRegistry(config.agents.values())
    agent_tasks = AgentTaskStore(database)
    if args.command == "chat":
        if args.interactive or args.message is None:
            asyncio.run(
                _interactive_chat(
                    config,
                    sessions,
                    runs,
                    args.provider,
                    args.model,
                    args.session,
                    memories,
                    summaries,
                    agent_registry,
                    args.agent,
                    provider_factory,
                    first_message=args.message,
                )
            )
        else:
            asyncio.run(
                _chat(
                    config,
                    sessions,
                    runs,
                    args.message,
                    args.provider,
                    args.model,
                    args.session,
                    memories,
                    summaries,
                    agent_registry,
                    args.agent,
                    provider_factory,
                )
            )
    elif args.command == "multi-run":
        asyncio.run(
            _multi_run(
                config,
                sessions,
                runs,
                memories,
                summaries,
                agent_tasks,
                agent_registry,
                args.message,
                args.session,
                args.supervisor,
                args.workers,
                provider_factory,
                supervisor_provider=args.provider,
                supervisor_model=args.model,
            )
        )
    elif args.command == "agent":
        _agent_command(agent_registry, args)
    elif args.command == "session" and args.session_command == "list":
        _session_list(sessions)
    elif args.command == "session" and args.session_command == "show":
        _session_show(sessions, args.session_id)
    elif args.command == "run" and args.run_command == "show":
        _run_show(runs, args.run_id)
    elif args.command == "run" and args.run_command == "list":
        _run_list(runs, args.limit, args.status, args.agent_name)
    elif args.command == "memory":
        _memory_command(config, memories, args)
    elif args.command == "skill":
        _skill_command(config, args)
    elif args.command == "tool":
        _tool_command(config, args)


async def _chat(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    message: str,
    provider_name: str | None,
    model_name: str | None,
    session_id: str | None,
    memories: MemoryStore,
    summaries: SummaryStore,
    agent_registry: AgentRegistry,
    agent_name: str | None,
    provider_factory=create_provider,
) -> None:
    agent_spec = agent_registry.get(agent_name or config.default_agent)
    selected_model = model_name or (
        agent_spec.model
        if provider_name is None or provider_name == agent_spec.provider
        else None
    )
    provider = provider_factory(
        config,
        provider_name or agent_spec.provider,
        model=selected_model,
    )
    session_id = sessions.ensure(session_id, title=message[:80])
    write_system_event(
        config.workspace / "logs",
        "interaction.received",
        {
            "command": "chat",
            "mode": "single_agent",
            "interactive": False,
            "message_chars": len(message),
            "agent": agent_spec.name,
        },
        source="cli",
        session_id=session_id,
        provider=provider.name,
        model=provider.model,
    )
    result = await _execute_turn(
        config,
        sessions,
        runs,
        provider,
        session_id,
        message,
        memory_store=memories,
        summary_store=summaries,
        agent_spec=agent_spec,
    )
    write_system_event(
        config.workspace / "logs",
        "response.formatting.started",
        {"format": "terminal_text"},
        source="cli",
        session_id=result.session_id,
        run_id=result.run_id,
        provider=provider.name,
        model=provider.model,
    )
    print(result.answer)
    _print_turn_metadata(result)
    write_system_event(
        config.workspace / "logs",
        "response.returned",
        {"format": "terminal_text", "answer_chars": len(result.answer)},
        source="cli",
        session_id=result.session_id,
        run_id=result.run_id,
        provider=provider.name,
        model=provider.model,
    )


@dataclass(frozen=True, slots=True)
class TurnResult:
    answer: str
    session_id: str
    run_id: str
    log_path: Path
    model_log_path: Path | None = None


async def _execute_turn(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    provider,
    session_id: str,
    message: str,
    *,
    memory_store: MemoryStore | None = None,
    summary_store: SummaryStore | None = None,
    approval_handler: ApprovalHandler | None = None,
    agent_spec: AgentSpec | None = None,
    parent_run_id: str | None = None,
    root_run_id: str | None = None,
    task_id: str | None = None,
    request_id: str | None = None,
    stream_handler=None,
    event_listener=None,
    memory_extractor: MemoryExtractor | None = None,
    budget_limits: BudgetLimits | None = None,
    aggregate_budget: BudgetTracker | None = None,
    aggregate_observer=None,
    aggregate_context: dict[str, object] | None = None,
    interaction_source: str = "cli",
) -> TurnResult:
    memory_store = memory_store or create_memory_store(config, sessions.database)
    summary_store = summary_store or SummaryStore(sessions.database)
    run_id = runs.start(
        session_id,
        provider.name,
        provider.model,
        parent_run_id=parent_run_id,
        root_run_id=root_run_id,
        task_id=task_id,
        agent_name=agent_spec.name if agent_spec else None,
        request_id=request_id,
    )
    recorder = RunRecorder(
        session_id,
        run_id,
        sessions,
        runs,
        config.workspace / "logs",
        request_id=request_id,
        provider=provider.name,
        model=provider.model,
        source=interaction_source,
        agent_name=agent_spec.name if agent_spec else None,
        event_listener=event_listener,
    )
    recorder.emit(
        "run.started",
        {
            "provider": provider.name,
            "model": provider.model,
            "agent": agent_spec.name if agent_spec else None,
            "parent_run_id": parent_run_id,
            "root_run_id": root_run_id or run_id,
            "task_id": task_id,
            "request_id": request_id,
        },
    )
    recorder.emit(
        "model.selected",
        {"provider": provider.name, "model": provider.model},
    )
    tools = _build_tool_registry()
    policy_rules = dict(config.tool_policy)
    if agent_spec:
        allowed_tools = set(agent_spec.tools)
        policy_rules.update(agent_spec.tool_policy)
        for tool_name in tools.names() - allowed_tools:
            policy_rules[tool_name] = "deny"
    policy = ToolPolicy(policy_rules)
    tool_executor = ToolExecutor(
        tools,
        policy,
        ToolContext(
            session_id=session_id,
            run_id=run_id,
            workspace=config.tool_workspace,
            artifact_dir=config.workspace / "artifacts",
            timeout_seconds=config.tool_timeout_seconds,
            max_result_chars=config.max_tool_result_chars,
            max_file_read_bytes=config.max_file_read_bytes,
            max_search_results=config.max_search_results,
            approval_handler=approval_handler,
        ),
    )
    provider_config = config.providers.get(provider.name)
    runtime = AgentRuntime(
        provider,
        tools,
        max_steps=agent_spec.max_steps if agent_spec else config.max_steps,
        tool_executor=tool_executor,
        budget_limits=budget_limits
        or BudgetLimits(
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
        aggregate_budget=aggregate_budget,
        aggregate_observer=aggregate_observer,
        aggregate_context=aggregate_context,
        aggregate_input_cost_per_million=(
            provider_config.input_cost_per_million if provider_config else 0
        ),
        aggregate_output_cost_per_million=(
            provider_config.output_cost_per_million if provider_config else 0
        ),
    )
    selected_skills = _select_skills(
        config,
        tools,
        message,
        recorder,
        available_tools=tool_executor.available_tools,
        allowed_skills=set(agent_spec.skills) if agent_spec else None,
    )
    loaded_history = sessions.get_messages(session_id)
    selection = ContextWindow(
        max_messages=config.max_context_messages,
        max_tokens=config.max_context_tokens,
    ).select(loaded_history, current_query=message)
    recorder.emit(
        "context.history.loaded",
        {
            "loaded_messages": selection.loaded_count,
            "selected_messages": selection.selected_count,
            "dropped_messages": selection.dropped_count,
            "estimated_tokens": selection.estimated_tokens,
            "max_context_messages": config.max_context_messages,
            "max_context_tokens": config.max_context_tokens,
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
    summary = _update_summary_if_needed(
        sessions,
        summary_store,
        session_id,
        selection.dropped_count,
        recorder,
        summary_max_chars=config.summary_max_chars,
    )
    if summary:
        recorder.emit(
            "summary.injected",
            {
                "covered_message_id": summary["covered_message_id"],
                "version": summary["version"],
            },
        )

    memory_scope = agent_spec.memory_scope if agent_spec else "shared"
    memory_enabled = memory_scope != "none"
    memory_session_id = session_id if memory_scope == "session" else None
    recalled_memories = []
    recorder.emit(
        "memory.search.started",
        {
            "query": message,
            "limit": config.memory_search_limit,
            "enabled": memory_enabled,
            "scope": memory_scope,
            "session_id": memory_session_id,
            **memory_store.search_profile(),
        },
    )
    if memory_enabled:
        recalled_memories = memory_store.search(
            message,
            limit=config.memory_search_limit,
            scope=memory_scope,
            session_id=memory_session_id,
        )
    recorder.emit(
        "memory.search.completed",
        {
            "count": len(recalled_memories),
            "scope": memory_scope,
            "session_id": memory_session_id,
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
                for item in recalled_memories
            ],
        },
    )
    for recalled in recalled_memories:
        memory_store.record_usage(recalled, run_id, message)
    if recalled_memories:
        recorder.emit(
            "memory.injected",
            {
                "memory_ids": [item.id for item in recalled_memories],
                "scope": memory_scope,
            },
        )
    system_prompt = build_augmented_system_prompt(
        agent_spec.system_prompt if agent_spec else "你是一个可靠的个人 AI 助手。",
        summary=summary["content"] if summary else None,
        memories=recalled_memories,
        skills=selected_skills,
    )
    try:
        async with asyncio.timeout(config.run_timeout_seconds):
            answer, _history = await runtime.run(
                message,
                selection.messages,
                observer=recorder,
                system_prompt=system_prompt,
                stream_handler=stream_handler,
            )
    except TimeoutError as exc:
        recorder.emit(
            "budget.exceeded",
            {
                "dimension": "duration_seconds",
                "limit": config.run_timeout_seconds,
                "actual": config.run_timeout_seconds,
                **supervisor.budget.snapshot(),
            },
        )
        recorder.emit(
            "run.failed",
            {"error": "BudgetExceeded", "message": "Run 超过最大执行时间"},
        )
        runs.finish(run_id, status="failed", error="BudgetExceeded: duration_seconds")
        raise RuntimeError("Run 超过最大执行时间") from exc
    except asyncio.CancelledError:
        recorder.emit(
            "run.cancelled",
            {"reason": "parent_cancelled", "cancelled_at": "agent_runtime"},
        )
        runs.finish(run_id, status="cancelled", error="parent_cancelled")
        raise
    except Exception as exc:
        recorder.emit(
            "run.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        runs.finish(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    else:
        if memory_enabled:
            _extract_memory_candidates(
                memory_store,
                sessions,
                recorder,
                session_id,
                run_id,
                message,
                scope=memory_scope,
                extractor=memory_extractor,
            )
        recorder.emit("run.completed", {"result": answer})
        runs.finish(run_id, status="completed")
        return TurnResult(
            answer,
            session_id,
            run_id,
            recorder.system_log_path,
            recorder.model_log_path,
        )


async def _interactive_chat(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    provider_name: str | None,
    model_name: str | None,
    session_id: str | None,
    memories: MemoryStore,
    summaries: SummaryStore,
    agent_registry: AgentRegistry,
    agent_name: str | None,
    provider_factory=create_provider,
    *,
    first_message: str | None = None,
) -> None:
    agent_spec = agent_registry.get(agent_name or config.default_agent)
    selected_model = model_name or (
        agent_spec.model
        if provider_name is None or provider_name == agent_spec.provider
        else None
    )
    provider = provider_factory(
        config,
        provider_name or agent_spec.provider,
        model=selected_model,
    )
    session_id = sessions.ensure(session_id, title=(first_message or "交互式对话")[:80])
    print(f"进入交互式对话，session={session_id}")
    print("命令：/model 查看模型，/model <provider> <model> 切换，/history 查看历史，/session 查看 ID，/exit 退出")

    pending = first_message
    while True:
        try:
            message = pending if pending is not None else input("You> ").strip()
            pending = None
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return

        if not message:
            continue
        command = message.lower()
        if command in {"/exit", "/quit"}:
            print("已退出。")
            return
        if command == "/session":
            print(session_id)
            continue
        if command == "/history":
            _session_show(sessions, session_id)
            continue
        if command == "/model":
            print(f"当前模型：{provider.name}/{provider.model}")
            continue
        if command.startswith("/model "):
            parts = message.split(maxsplit=2)
            if len(parts) != 3:
                print("用法：/model <provider> <model>")
                continue
            try:
                provider = provider_factory(config, parts[1], model=parts[2])
            except ValueError as exc:
                print(f"模型切换失败：{exc}")
                continue
            print(f"已切换到：{provider.name}/{provider.model}")
            continue

        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "command": "chat",
                "mode": "single_agent",
                "interactive": True,
                "message_chars": len(message),
                "agent": agent_spec.name,
            },
            source="cli",
            session_id=session_id,
            provider=provider.name,
            model=provider.model,
        )
        try:
            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                message,
                memory_store=memories,
                summary_store=summaries,
                approval_handler=_terminal_approval,
                agent_spec=agent_spec,
            )
        except Exception as exc:
            print(f"Assistant> [执行失败] {type(exc).__name__}: {exc}")
            continue
        write_system_event(
            config.workspace / "logs",
            "response.formatting.started",
            {"format": "terminal_text"},
            source="cli",
            session_id=result.session_id,
            run_id=result.run_id,
            provider=provider.name,
            model=provider.model,
        )
        print(f"Assistant> {result.answer}")
        _print_turn_metadata(result)
        write_system_event(
            config.workspace / "logs",
            "response.returned",
            {"format": "terminal_text", "answer_chars": len(result.answer)},
            source="cli",
            session_id=result.session_id,
            run_id=result.run_id,
            provider=provider.name,
            model=provider.model,
        )


async def _multi_run(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    memories: MemoryStore,
    summaries: SummaryStore,
    task_store: AgentTaskStore,
    agent_registry: AgentRegistry,
    message: str,
    session_id: str | None,
    supervisor_name: str,
    worker_names: list[str] | None,
    provider_factory=create_provider,
    *,
    supervisor_provider: str | None = None,
    supervisor_model: str | None = None,
    interaction_source: str = "cli",
    request_id: str | None = None,
    print_output: bool = True,
    stream_handler=None,
    event_listener=None,
    web_approval_handler: ApprovalHandler | None = None,
) -> TurnResult:
    supervisor_spec = agent_registry.get(supervisor_name)
    workers = worker_names or [
        name
        for name in agent_registry.worker_names()
        if name not in {config.default_agent, supervisor_name}
    ]
    if not workers:
        raise SystemExit("没有可用 Worker，请在 config.toml 中定义或传入 --worker")
    for name in workers:
        agent_registry.get(name)

    session_id = sessions.ensure(session_id, title=f"multi: {message[:72]}")
    provider = provider_factory(
        config,
        supervisor_provider or supervisor_spec.provider,
        model=(
            supervisor_model
            or (
                supervisor_spec.model
                if supervisor_provider in {None, supervisor_spec.provider}
                else None
            )
        ),
    )
    if print_output:
        write_system_event(
            config.workspace / "logs",
            "interaction.received",
            {
                "command": "multi-run",
                "mode": "multi_agent",
                "message_chars": len(message),
                "supervisor": supervisor_spec.name,
                "worker_count": len(workers),
            },
            source="cli",
            session_id=session_id,
            provider=provider.name,
            model=provider.model,
        )
    root_run_id = runs.start(
        session_id,
        provider.name,
        provider.model,
        agent_name=supervisor_spec.name,
        request_id=request_id,
    )
    recorder = RunRecorder(
        session_id,
        root_run_id,
        sessions,
        runs,
        config.workspace / "logs",
        request_id=request_id,
        provider=provider.name,
        model=provider.model,
        source=interaction_source,
        agent_name=supervisor_spec.name,
        event_listener=event_listener,
    )
    recorder.emit(
        "run.started",
        {
            "provider": provider.name,
            "model": provider.model,
            "agent": supervisor_spec.name,
            "root_run_id": root_run_id,
            "mode": "multi_agent",
            "request_id": request_id,
        },
    )
    recorder.emit(
        "model.selected",
        {"provider": provider.name, "model": provider.model},
    )
    recorder.record_message(Message(role="user", content=message))

    async def run_worker(
        task,
        worker_limits: BudgetLimits,
        aggregate_budget: BudgetTracker,
    ) -> AgentTaskResult:
        worker_spec = agent_registry.get(task.assigned_agent)
        worker_provider = provider_factory(
            config,
            worker_spec.provider,
            model=worker_spec.model,
        )
        worker_session = sessions.ensure(
            f"{session_id}:task:{task.id}",
            title=f"{worker_spec.name}: {task.objective[:64]}",
        )
        worker_provider_config = config.providers.get(worker_provider.name)
        effective_limits = replace(
            worker_limits,
            input_cost_per_million=(
                worker_provider_config.input_cost_per_million
                if worker_provider_config
                else 0
            ),
            output_cost_per_million=(
                worker_provider_config.output_cost_per_million
                if worker_provider_config
                else 0
            ),
        )
        turn = await _execute_turn(
            config,
            sessions,
            runs,
            worker_provider,
            worker_session,
            task.objective,
            memory_store=memories,
            summary_store=summaries,
            agent_spec=worker_spec,
            parent_run_id=root_run_id,
            root_run_id=root_run_id,
            task_id=task.id,
            request_id=request_id,
            event_listener=event_listener,
            approval_handler=web_approval_handler,
            budget_limits=effective_limits,
            aggregate_budget=aggregate_budget,
            aggregate_observer=recorder,
            aggregate_context={
                "stage": "worker",
                "task_id": task.id,
                "assigned_agent": task.assigned_agent,
            },
            interaction_source="multi_agent_worker",
        )
        return AgentTaskResult(
            task_id=task.id,
            assigned_agent=task.assigned_agent,
            status="completed",
            summary=turn.answer,
            child_run_id=turn.run_id,
        )

    supervisor_provider_config = config.providers.get(provider.name)
    supervisor = MultiAgentSupervisor(
        provider,
        agent_registry,
        task_store,
        recorder,
        root_run_id=root_run_id,
        worker_names=workers,
        worker_runner=run_worker,
        max_tasks=config.max_worker_tasks,
        max_concurrency=config.max_worker_concurrency,
        worker_timeout_seconds=config.worker_timeout_seconds,
        stream_handler=stream_handler,
        budget_limits=BudgetLimits(
            max_duration_seconds=config.run_timeout_seconds,
            max_model_requests=config.max_model_requests_per_run,
            max_tool_calls=config.max_tool_calls_per_run,
            max_total_tokens=config.max_total_tokens_per_run,
            max_estimated_cost_usd=config.max_estimated_cost_usd,
            input_cost_per_million=(
                supervisor_provider_config.input_cost_per_million
                if supervisor_provider_config
                else 0
            ),
            output_cost_per_million=(
                supervisor_provider_config.output_cost_per_million
                if supervisor_provider_config
                else 0
            ),
        ),
    )
    try:
        async with asyncio.timeout(config.run_timeout_seconds):
            result = await supervisor.run(message)
    except TimeoutError as exc:
        recorder.emit(
            "multi_agent.budget.exceeded",
            {
                "stage": "root",
                "dimension": "duration_seconds",
                "limit": config.run_timeout_seconds,
                "actual": config.run_timeout_seconds,
            },
        )
        recorder.emit(
            "run.failed",
            {"error": "BudgetExceeded", "message": "多 Agent 根任务执行超时"},
        )
        runs.finish(
            root_run_id,
            status="budget_exceeded",
            error="BudgetExceeded: duration_seconds",
        )
        raise RuntimeError("多 Agent 根任务执行超时") from exc
    except asyncio.CancelledError:
        recorder.emit(
            "run.cancelled",
            {"reason": "user_cancelled", "cancelled_at": "multi_agent_runtime"},
        )
        runs.finish(root_run_id, status="cancelled", error="user_cancelled")
        raise
    except BudgetExceeded as exc:
        recorder.emit(
            "run.failed",
            {
                "error": type(exc).__name__,
                "message": str(exc),
                "dimension": exc.dimension,
            },
        )
        runs.finish(
            root_run_id,
            status="budget_exceeded",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    except Exception as exc:
        recorder.emit(
            "run.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        runs.finish(
            root_run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    recorder.emit("run.completed", {"result": result.answer})
    recorder.record_message(Message(role="assistant", content=result.answer))
    runs.finish(root_run_id, status="completed")
    turn = TurnResult(
        result.answer,
        session_id,
        root_run_id,
        recorder.system_log_path,
        recorder.model_log_path,
    )
    if print_output:
        write_system_event(
            config.workspace / "logs",
            "response.formatting.started",
            {"format": "terminal_text"},
            source="cli",
            session_id=session_id,
            run_id=root_run_id,
            provider=provider.name,
            model=provider.model,
        )
        print(result.answer)
        _print_turn_metadata(turn)
        write_system_event(
            config.workspace / "logs",
            "response.returned",
            {"format": "terminal_text", "answer_chars": len(result.answer)},
            source="cli",
            session_id=session_id,
            run_id=root_run_id,
            provider=provider.name,
            model=provider.model,
        )
    return turn


def _print_turn_metadata(result: TurnResult) -> None:
    print(f"session={result.session_id} run={result.run_id}", file=sys.stderr)
    print(f"系统日志：{result.log_path}", file=sys.stderr)
    if result.model_log_path is not None:
        print(f"模型日志：{result.model_log_path}", file=sys.stderr)


async def _terminal_approval(
    tool_name: str,
    arguments: dict,
    context: ToolContext,
) -> bool:
    print(f"\nTool 请求审批：{tool_name}")
    print(json.dumps(arguments, ensure_ascii=False, indent=2, default=str))
    try:
        answer = input("允许执行？[y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in {"y", "yes"}


def _update_summary_if_needed(
    sessions: SessionStore,
    summaries: SummaryStore,
    session_id: str,
    dropped_count: int,
    recorder: RunRecorder,
    *,
    summary_max_chars: int,
):
    current = summaries.get(session_id)
    if dropped_count <= 0:
        return current
    rows = sessions.message_rows(session_id)[:dropped_count]
    covered_id = int(current["covered_message_id"]) if current else 0
    fresh_rows = [row for row in rows if int(row["id"]) > covered_id]
    if not fresh_rows:
        return current
    recorder.emit(
        "summary.started",
        {
            "new_message_count": len(fresh_rows),
            "previous_covered_message_id": covered_id,
            "method": "extractive-v1",
        },
    )
    summarizer = ExtractiveSummarizer(max_chars=summary_max_chars)
    try:
        content = summarizer.summarize(
            fresh_rows,
            previous_summary=current["content"] if current else None,
        )
        new_covered_id = int(fresh_rows[-1]["id"])
        summaries.upsert(
            session_id,
            content,
            new_covered_id,
            method=summarizer.method,
        )
    except Exception as exc:
        recorder.emit(
            "summary.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        return current
    updated = summaries.get(session_id)
    recorder.emit(
        "summary.completed",
        {
            "covered_message_id": new_covered_id,
            "summary_chars": len(content),
            "version": updated["version"] if updated else None,
            "method": summarizer.method,
        },
    )
    return updated


def _extract_memory_candidates(
    memories: MemoryStore,
    sessions: SessionStore,
    recorder: RunRecorder,
    session_id: str,
    run_id: str,
    user_text: str,
    *,
    scope: str,
    extractor: MemoryExtractor | None = None,
) -> None:
    recorder.emit(
        "memory.extraction.started",
        {"source": "user_message", "scope": scope},
    )
    source_message_id = sessions.last_message_id(run_id, role="user")
    report = (extractor or RuleBasedMemoryExtractor()).extract_report(user_text)
    for skipped in report.skipped:
        recorder.emit(
            "memory.candidate.skipped",
            {"scope": scope, **skipped},
        )
    created = 0
    filtered = 0
    for item in report.memories:
        if item.kind not in {"identity", "preference", "habit", "fact"}:
            filtered += 1
            recorder.emit(
                "memory.candidate.skipped",
                {"scope": scope, "reason": "unsupported_kind", "kind": item.kind},
            )
            continue
        content = item.content.strip()
        if not content or len(content) > 500:
            filtered += 1
            recorder.emit(
                "memory.candidate.skipped",
                {
                    "scope": scope,
                    "reason": "invalid_length",
                    "content_chars": len(content),
                },
            )
            continue
        candidate = memories.add_candidate(
            session_id=session_id,
            run_id=run_id,
            source_message_id=source_message_id,
            kind=item.kind,
            content=content,
            importance=item.importance,
            scope=scope,
        )
        if candidate is None:
            filtered += 1
            recorder.emit(
                "memory.candidate.skipped",
                {
                    "scope": scope,
                    "reason": "duplicate_candidate",
                    "kind": item.kind,
                    "content": content,
                },
            )
            continue
        created += 1
        recorder.emit(
            "memory.candidate.created",
            {
                "candidate_id": candidate["id"],
                "kind": candidate["kind"],
                "content": candidate["content"],
                "importance": candidate["importance"],
                "scope": candidate["scope"],
                "source_message_id": source_message_id,
            },
        )
    recorder.emit(
        "memory.extraction.completed",
        {
            "extracted_count": len(report.memories),
            "created_count": created,
            "filtered_count": filtered + len(report.skipped),
            "scope": scope,
        },
    )


def _memory_command(config: AppConfig, memories: MemoryStore, args) -> None:
    try:
        if args.memory_command == "pending":
            _print_json_rows(memories.pending())
            return
        if args.memory_command == "list":
            _print_json_rows(memories.list())
            return
        if args.memory_command == "search":
            if args.scope == "session" and not args.memory_session_id:
                raise SystemExit("memory search --scope session 必须提供 --session")
            results = [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "importance": item.importance,
                    "score": item.score,
                    "keyword_score": item.keyword_score,
                    "vector_score": item.vector_score,
                    "importance_score": item.importance_score,
                    "recency_score": item.recency_score,
                    "source_session_id": item.source_session_id,
                    "source_run_id": item.source_run_id,
                }
                for item in memories.search(
                    args.query,
                    scope=args.scope,
                    session_id=args.memory_session_id,
                )
            ]
            _print_json_rows(results)
            return
        if args.memory_command == "approve":
            result = memories.approve(args.candidate_id)
            write_audit_event(
                config.workspace / "logs",
                "memory.candidate.approved",
                {"candidate_id": args.candidate_id, "memory_id": result["id"]},
                session_id=result["source_session_id"],
                run_id=result["source_run_id"],
            )
        elif args.memory_command == "reject":
            result = memories.reject(args.candidate_id)
            write_audit_event(
                config.workspace / "logs",
                "memory.candidate.rejected",
                {"candidate_id": args.candidate_id},
                session_id=result["session_id"],
                run_id=result["run_id"],
            )
        elif args.memory_command == "forget":
            result = memories.forget(args.memory_id)
            write_audit_event(
                config.workspace / "logs",
                "memory.forgotten",
                {"memory_id": args.memory_id},
                session_id=result["source_session_id"],
                run_id=result["source_run_id"],
            )
        else:
            raise SystemExit(f"未知 Memory 命令: {args.memory_command}")
    except (KeyError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _select_skills(
    config: AppConfig,
    tools: ToolRegistry,
    query: str,
    recorder: RunRecorder,
    *,
    available_tools: set[str] | None = None,
    allowed_skills: set[str] | None = None,
) -> list[SkillContent]:
    effective_tools = tools.names() if available_tools is None else available_tools
    recorder.emit(
        "skill.discovery.started",
        {"directories": [str(path) for path in config.skill_directories]},
    )
    registry = SkillRegistry()
    registry.discover(config.skill_directories)
    recorder.emit(
        "skill.discovery.completed",
        {
            "skill_count": len(registry.list()),
            "skills": [item.metadata.name for item in registry.list()],
            "issue_count": len(registry.issues),
        },
    )
    for issue in registry.issues:
        recorder.emit(
            "skill.validation.failed",
            {"path": str(issue.path), "message": issue.message},
        )

    recorder.emit(
        "skill.selection.started",
        {
            "query": query,
            "available_tools": sorted(effective_tools),
            "limit": config.max_selected_skills,
        },
    )
    selection = SkillSelector().select(
        query,
        registry,
        available_tools=effective_tools,
        allowed_skills=allowed_skills,
        limit=config.max_selected_skills,
    )
    recorder.emit(
        "skill.selection.completed",
        {
            "matches": [
                {"name": match.descriptor.metadata.name, "score": match.score}
                for match in selection.matches
            ],
            "skipped_count": len(selection.skipped),
        },
    )
    for skipped in selection.skipped:
        recorder.emit("skill.skipped", dict(skipped))

    loaded: list[SkillContent] = []
    for match in selection.matches:
        name = match.descriptor.metadata.name
        try:
            content = registry.load(name)
        except Exception as exc:
            recorder.emit(
                "skill.validation.failed",
                {
                    "name": name,
                    "path": str(match.descriptor.path),
                    "message": str(exc),
                },
            )
            continue
        loaded.append(content)
        recorder.emit(
            "skill.loaded",
            {
                "name": name,
                "version": content.descriptor.metadata.version,
                "score": match.score,
                "content_hash": content.content_hash,
                "path": str(content.descriptor.path),
            },
        )
    if loaded:
        recorder.emit(
            "skill.injected",
            {"skills": [item.descriptor.metadata.name for item in loaded]},
        )
    return loaded


def _skill_command(config: AppConfig, args) -> None:
    registry = SkillRegistry()
    registry.discover(config.skill_directories)
    if args.skill_command == "validate":
        validation_issues = [
            (str(issue.path), issue.message) for issue in registry.issues
        ]
        for descriptor in registry.list():
            try:
                registry.load(descriptor.metadata.name)
            except Exception as exc:
                validation_issues.append((str(descriptor.path), str(exc)))
        if not validation_issues:
            print(f"校验通过：{len(registry.list())} 个 Skill。")
            return
        for path, message in validation_issues:
            print(f"INVALID {path}: {message}")
        raise SystemExit(1)
    if args.skill_command == "list":
        _print_json_rows(
            [
                {
                    "name": item.metadata.name,
                    "description": item.metadata.description,
                    "version": item.metadata.version,
                    "required_tools": item.metadata.required_tools,
                    "keywords": item.metadata.keywords,
                    "path": str(item.path),
                }
                for item in registry.list()
            ]
        )
        return
    if args.skill_command == "show":
        try:
            content = registry.load(args.name)
        except (KeyError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
        print(
            json.dumps(
                {
                    "name": content.descriptor.metadata.name,
                    "version": content.descriptor.metadata.version,
                    "content_hash": content.content_hash,
                    "path": str(content.descriptor.path),
                    "instructions": content.instructions,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if args.skill_command == "match":
        tools = _build_tool_registry()
        policy = ToolPolicy(config.tool_policy)
        selection = SkillSelector().select(
            args.query,
            registry,
            available_tools=policy.visible_tools(tools.names()),
            limit=config.max_selected_skills,
        )
        print(
            json.dumps(
                {
                    "matches": [
                        {
                            "name": item.descriptor.metadata.name,
                            "score": item.score,
                            "version": item.descriptor.metadata.version,
                        }
                        for item in selection.matches
                    ],
                    "skipped": selection.skipped,
                },
                ensure_ascii=False,
                default=str,
                indent=2,
            )
        )
        return
    raise SystemExit(f"未知 Skill 命令: {args.skill_command}")


def _tool_command(config: AppConfig, args) -> None:
    if args.tool_command != "list":
        raise SystemExit(f"未知 Tool 命令: {args.tool_command}")
    tools = _build_tool_registry()
    policy = ToolPolicy(config.tool_policy)
    rows = []
    for schema in tools.schemas():
        action = policy.action_for(schema["name"])
        rows.append(
            {
                "name": schema["name"],
                "policy": action,
                "visible_to_model": action != "deny",
                "description": schema["description"],
            }
        )
    _print_json_rows(rows)


def _agent_command(registry: AgentRegistry, args) -> None:
    if args.agent_command == "list":
        _print_json_rows(
            [
                {
                    "name": item.name,
                    "description": item.description,
                    "provider": item.provider,
                    "model": item.model,
                    "tools": item.tools,
                    "skills": item.skills,
                    "memory_scope": item.memory_scope,
                }
                for item in registry.list()
            ]
        )
        return
    if args.agent_command == "show":
        item = registry.get(args.name)
        print(
            json.dumps(
                {
                    "name": item.name,
                    "description": item.description,
                    "provider": item.provider,
                    "model": item.model,
                    "system_prompt": item.system_prompt,
                    "tools": item.tools,
                    "skills": item.skills,
                    "max_steps": item.max_steps,
                    "memory_scope": item.memory_scope,
                    "tool_policy": item.tool_policy,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    raise SystemExit(f"未知 Agent 命令: {args.agent_command}")


def _build_tool_registry() -> ToolRegistry:
    tools = ToolRegistry()
    tools.register(CalculatorTool())
    tools.register(ListFilesTool())
    tools.register(ReadFileTool())
    tools.register(FileInfoTool())
    tools.register(SearchTextTool())
    tools.register(WriteFileTool())
    return tools


def _print_json_rows(rows) -> None:
    if not rows:
        print("暂无记录。")
        return
    for row in rows:
        print(json.dumps(row, ensure_ascii=False, default=str))


def _session_list(sessions: SessionStore) -> None:
    for row in sessions.list():
        print(
            f"{row['id']}  messages={row['message_count']}  "
            f"updated={row['updated_at']}  title={row['title'] or ''}"
        )


def _session_show(sessions: SessionStore, session_id: str) -> None:
    rows = sessions.message_rows(session_id)
    if not rows:
        raise SystemExit(f"Session 不存在或没有消息: {session_id}")
    for row in rows:
        print(
            json.dumps(
                {
                    "timestamp": row["created_at"],
                    "run_id": row["run_id"],
                    "step": row["step"],
                    "role": row["role"],
                    "name": row["name"],
                    "content": row["content"],
                    "tool_calls": json.loads(row["tool_calls_json"]),
                },
                ensure_ascii=False,
            )
        )


def _run_show(runs: RunStore, run_id: str) -> None:
    run = runs.get(run_id)
    if not run:
        raise SystemExit(f"Run 不存在: {run_id}")
    root_run_id = run.get("root_run_id") or run_id
    is_root = root_run_id == run_id
    tasks = AgentTaskStore(runs.database).list_for_root(root_run_id)
    print(
        json.dumps(
            {
                "run": run,
                "children": runs.children(run_id),
                "tasks": tasks,
                "metrics": runs.metrics(run_id, include_children=is_root),
                "events": runs.events(run_id),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _run_list(
    runs: RunStore,
    limit: int,
    status: str | None,
    agent_name: str | None,
) -> None:
    rows = runs.list(limit=limit, status=status, agent_name=agent_name)
    for row in rows:
        metrics = runs.metrics(
            row["id"],
            include_children=row.get("root_run_id") == row["id"],
        )
        print(
            json.dumps(
                {
                    "id": row["id"],
                    "status": row["status"],
                    "agent": row["agent_name"],
                    "provider": row["provider"],
                    "model": row["model"],
                    "session_id": row["session_id"],
                    "parent_run_id": row["parent_run_id"],
                    "started_at": row["started_at"],
                    "ended_at": row["ended_at"],
                    "metrics": metrics,
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
