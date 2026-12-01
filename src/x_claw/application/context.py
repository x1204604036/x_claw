"""Context preparation helpers for one conversation turn."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..agents import AgentSpec
from ..config import AppConfig
from ..memory import ExtractiveSummarizer, MemoryExtractor, RuleBasedMemoryExtractor
from ..observability import RunRecorder
from ..skills import SkillContent, SkillRegistry, SkillSelector
from ..storage import MemoryStore, SessionStore, SummaryStore
from ..tools import ToolRegistry


@dataclass(frozen=True, slots=True)
class MemoryContext:
    scope: str
    session_id: str | None
    memories: tuple[Any, ...]


class MemoryContextLoader:
    """Load memories according to the Agent selected for this turn."""

    def __init__(self, config: AppConfig, memories: MemoryStore) -> None:
        self.config = config
        self.memories = memories

    def load(self, query: str, session_id: str, agent: AgentSpec) -> MemoryContext:
        scope = agent.memory_scope
        memory_session_id = session_id if scope == "session" else None
        recalled = ()
        if scope != "none":
            recalled = tuple(
                self.memories.search(
                    query,
                    limit=self.config.memory_search_limit,
                    scope=scope,
                    session_id=memory_session_id,
                )
            )
        return MemoryContext(scope, memory_session_id, recalled)

def update_summary(
    sessions: SessionStore,
    summaries: SummaryStore,
    session_id: str,
    dropped_count: int,
    recorder: RunRecorder,
    *,
    summary_max_chars: int,
    retained_count: int | None = None,
):
    current = summaries.get(session_id)
    if dropped_count <= 0 and retained_count is None:
        return current
    covered_id = int(current["covered_message_id"]) if current else 0
    # Use stable committed IDs, not positions in an externally supplied history.
    with sessions.database.connect() as connection:
        condition = "m.session_id=? AND (m.run_id IS NULL OR r.status='completed')"
        if retained_count is None:
            boundary = connection.execute(f'SELECT m.id FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} ORDER BY m.id LIMIT 1 OFFSET ?', (session_id, dropped_count - 1)).fetchone()
        else:
            boundary = connection.execute(f'SELECT m.id FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} ORDER BY m.id DESC LIMIT 1 OFFSET ?', (session_id, retained_count)).fetchone()
        if not boundary or boundary['id'] <= covered_id:
            return current
        fresh_rows = connection.execute(f'SELECT m.* FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} AND m.id > ? AND m.id <= ? ORDER BY m.id LIMIT 200', (session_id, covered_id, boundary['id'])).fetchall()
        fresh_rows = [dict(row) for row in fresh_rows]
    if not fresh_rows:
        return current
    recorder.emit(
        "summary.started",
        {
            "new_message_count": len(fresh_rows),
            "previous_covered_message_id": covered_id,
            "method": "structured-extractive-v2",
        },
    )
    summarizer = ExtractiveSummarizer(max_chars=summary_max_chars)
    try:
        content = summarizer.summarize(
            fresh_rows,
            previous_summary=current["content"] if current else None,
        )
        new_covered_id = int(fresh_rows[-1]["id"])
        while new_covered_id < boundary['id']:
            with sessions.database.connect() as connection:
                batch = connection.execute(f'SELECT m.* FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} AND m.id > ? AND m.id <= ? ORDER BY m.id LIMIT 200', (session_id, new_covered_id, boundary['id'])).fetchall()
            if not batch:
                break
            content = summarizer.summarize([dict(row) for row in batch], previous_summary=content)
            new_covered_id = int(batch[-1]['id'])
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


def extract_memory_candidates(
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

def select_skills(
    config: AppConfig,
    tools: ToolRegistry,
    recorder: RunRecorder,
    *,
    available_tools: set[str] | None = None,
    allowed_skills: set[str] | None = None,
    selected_skills: tuple[str, ...] | None = None,
    registry: SkillRegistry | None = None,
) -> list[SkillContent]:
    effective_tools = tools.names() if available_tools is None else available_tools
    recorder.emit(
        "skill.discovery.started",
        {"directories": [str(path) for path in config.skill_directories]},
    )
    registry = registry or SkillRegistry()
    registry.discover(config.skill_directories)
    if selected_skills is not None:
        loaded: list[SkillContent] = []
        for name in selected_skills:
            if allowed_skills is not None and name not in allowed_skills:
                recorder.emit("skill.skipped", {"name": name, "reason": "not_allowed"})
                continue
            try:
                descriptor = registry.get(name)
            except KeyError:
                recorder.emit("skill.skipped", {"name": name, "reason": "not_found"})
                continue
            missing = sorted(set(descriptor.metadata.required_tools) - effective_tools)
            if missing:
                recorder.emit("skill.skipped", {"name": name, "reason": "missing_tools", "missing_tools": missing})
                continue
            try:
                content = registry.load(name)
                loaded.append(content)
                recorder.emit("skill.loaded", {"name": name, "version": content.descriptor.metadata.version, "content_hash": content.content_hash})
            except (KeyError, OSError, ValueError) as exc:
                recorder.emit("skill.validation.failed", {"name": name, "message": str(exc)})
                continue
        if loaded:
            recorder.emit("skill.injected", {"skills": [item.descriptor.metadata.name for item in loaded]})
        recorder.emit("skill.selection.completed", {"matches": [{"name": item.descriptor.metadata.name} for item in loaded], "skipped_count": 0})
        return loaded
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
            "available_tools": sorted(effective_tools),
        },
    )
    selection = SkillSelector().select(
        registry,
        available_tools=effective_tools,
        allowed_skills=allowed_skills,
    )
    recorder.emit(
        "skill.selection.completed",
        {
            "matches": [
                {"name": match.descriptor.metadata.name}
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
