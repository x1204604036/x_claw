from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import AppConfig
from .core.context import ContextWindow
from .core.runtime import AgentRuntime
from .memory import (
    ExtractiveSummarizer,
    RuleBasedMemoryExtractor,
    build_augmented_system_prompt,
)
from .observability import RunRecorder, write_audit_event
from .providers import create_provider
from .skills import SkillContent, SkillRegistry, SkillSelector
from .storage import Database, MemoryStore, RunStore, SessionStore, SummaryStore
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
        help="覆盖默认 Provider（默认是 qwen）",
    )
    session = subparsers.add_parser("session", help="查看持久化会话")
    session_commands = session.add_subparsers(dest="session_command", required=True)
    session_commands.add_parser("list", help="列出会话")
    session_show = session_commands.add_parser("show", help="显示会话消息")
    session_show.add_argument("session_id")

    run = subparsers.add_parser("run", help="查看 Agent 执行轨迹")
    run_commands = run.add_subparsers(dest="run_command", required=True)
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
    return parser


def main() -> None:
    args = build_parser().parse_args()
    config = AppConfig.load(args.config)
    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    sessions = SessionStore(database)
    runs = RunStore(database)
    memories = MemoryStore(database)
    summaries = SummaryStore(database)
    if args.command == "chat":
        if args.interactive or args.message is None:
            asyncio.run(
                _interactive_chat(
                    config,
                    sessions,
                    runs,
                    args.provider,
                    args.session,
                    memories,
                    summaries,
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
                    args.session,
                    memories,
                    summaries,
                )
            )
    elif args.command == "session" and args.session_command == "list":
        _session_list(sessions)
    elif args.command == "session" and args.session_command == "show":
        _session_show(sessions, args.session_id)
    elif args.command == "run" and args.run_command == "show":
        _run_show(runs, args.run_id)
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
    session_id: str | None,
    memories: MemoryStore,
    summaries: SummaryStore,
) -> None:
    provider = create_provider(config, provider_name)
    session_id = sessions.ensure(session_id, title=message[:80])
    result = await _execute_turn(
        config,
        sessions,
        runs,
        provider,
        session_id,
        message,
        memory_store=memories,
        summary_store=summaries,
    )
    print(result.answer)
    _print_turn_metadata(result)


@dataclass(frozen=True, slots=True)
class TurnResult:
    answer: str
    session_id: str
    run_id: str
    log_path: Path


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
) -> TurnResult:
    memory_store = memory_store or MemoryStore(sessions.database)
    summary_store = summary_store or SummaryStore(sessions.database)
    run_id = runs.start(session_id, provider.name, provider.model)
    recorder = RunRecorder(
        session_id,
        run_id,
        sessions,
        runs,
        config.workspace / "logs",
    )
    recorder.emit(
        "run.started",
        {"provider": provider.name, "model": provider.model},
    )
    tools = _build_tool_registry()
    policy = ToolPolicy(config.tool_policy)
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
    runtime = AgentRuntime(
        provider,
        tools,
        max_steps=config.max_steps,
        tool_executor=tool_executor,
    )
    selected_skills = _select_skills(
        config,
        tools,
        message,
        recorder,
        available_tools=tool_executor.available_tools,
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

    recorder.emit(
        "memory.search.started",
        {"query": message, "limit": config.memory_search_limit},
    )
    recalled_memories = memory_store.search(
        message,
        limit=config.memory_search_limit,
    )
    recorder.emit(
        "memory.search.completed",
        {
            "count": len(recalled_memories),
            "results": [
                {
                    "memory_id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "score": item.score,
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
            {"memory_ids": [item.id for item in recalled_memories]},
        )
    system_prompt = build_augmented_system_prompt(
        "你是一个可靠的个人 AI 助手。",
        summary=summary["content"] if summary else None,
        memories=recalled_memories,
        skills=selected_skills,
    )
    try:
        answer, _history = await runtime.run(
            message,
            selection.messages,
            observer=recorder,
            system_prompt=system_prompt,
        )
    except Exception as exc:
        recorder.emit(
            "run.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        runs.finish(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    else:
        _extract_memory_candidates(
            memory_store,
            sessions,
            recorder,
            session_id,
            run_id,
            message,
        )
        recorder.emit("run.completed", {"result": answer})
        runs.finish(run_id, status="completed")
        return TurnResult(answer, session_id, run_id, recorder.log_path)


async def _interactive_chat(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    provider_name: str | None,
    session_id: str | None,
    memories: MemoryStore,
    summaries: SummaryStore,
    *,
    first_message: str | None = None,
) -> None:
    provider = create_provider(config, provider_name)
    session_id = sessions.ensure(session_id, title=(first_message or "交互式对话")[:80])
    print(f"进入交互式对话，session={session_id}")
    print("命令：/history 查看历史，/session 查看 ID，/exit 退出")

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
            )
        except Exception as exc:
            print(f"Assistant> [执行失败] {type(exc).__name__}: {exc}")
            continue
        print(f"Assistant> {result.answer}")
        _print_turn_metadata(result)


def _print_turn_metadata(result: TurnResult) -> None:
    print(f"session={result.session_id} run={result.run_id}", file=sys.stderr)
    print(f"日志：{result.log_path}", file=sys.stderr)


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
) -> None:
    recorder.emit("memory.extraction.started", {"source": "user_message"})
    source_message_id = sessions.last_message_id(run_id, role="user")
    extracted = RuleBasedMemoryExtractor().extract(user_text)
    created = 0
    for item in extracted:
        candidate = memories.add_candidate(
            session_id=session_id,
            run_id=run_id,
            source_message_id=source_message_id,
            kind=item.kind,
            content=item.content,
            importance=item.importance,
        )
        if candidate is None:
            continue
        created += 1
        recorder.emit(
            "memory.candidate.created",
            {
                "candidate_id": candidate["id"],
                "kind": candidate["kind"],
                "content": candidate["content"],
                "importance": candidate["importance"],
                "source_message_id": source_message_id,
            },
        )
    recorder.emit(
        "memory.extraction.completed",
        {"extracted_count": len(extracted), "created_count": created},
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
            results = [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "importance": item.importance,
                    "score": item.score,
                    "source_session_id": item.source_session_id,
                    "source_run_id": item.source_run_id,
                }
                for item in memories.search(args.query)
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
    print(json.dumps({"run": run, "events": runs.events(run_id)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
