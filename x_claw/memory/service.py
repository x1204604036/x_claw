"""Session orchestration around context selection and the ReAct agent."""
import asyncio
import hashlib
import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from x_claw.agent.react import Agent
from x_claw.agent.runtime import RunRuntime, RunSuspended
from x_claw.config.settings import Settings
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.extractor import MemoryExtractor
from x_claw.memory.worker import MemoryWorker
from x_claw.memory.semantic import SemanticMemory
from x_claw.models.client import ModelRegistry
from x_claw.observability.tracing import RunTracer, http_request_id, model_scope, safe_data


flow_logger = logging.getLogger("x_claw.request_flow")
flow_logger.propagate = False


class SessionConflict(Exception):
    pass


class SessionService:
    def __init__(self, store: SessionStore, context: ContextBuilder, agent: Agent, models: ModelRegistry, settings: Settings, *, memories: LongTermMemoryStore | None = None, semantic: SemanticMemory | None = None, skill_retriever=None, persona=None):
        self.store = store
        self.context = context
        self.agent = agent
        self.models = models
        self.settings = settings
        self.memories = memories
        self.semantic = semantic
        self.skill_retriever = skill_retriever
        self.skill_worker = None
        self.persona, self.persona_worker = persona, None
        self.extractor = MemoryExtractor(models, context, context.prompts, settings.memory_extract_timeout_seconds) if memories else None
        self.memory_worker = MemoryWorker(memories, self.extractor, settings) if memories else None
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._active: dict[str, asyncio.Task] = {}

    @staticmethod
    def _flow(session_id: str, request_id: str | None, event: str, stage: str,
              payload: Any = None, started_at: float | None = None) -> None:
        record: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "request_id": request_id,
            "stage": stage,
            "event": event,
            "payload": payload if payload is not None else {},
        }
        if started_at is not None:
            record["elapsed_ms"] = round((time.monotonic() - started_at) * 1000, 1)
        details = " ".join((
            f"event={event}",
            f"stage={stage}",
            f"session_id={session_id}",
            f"request_id={request_id or '-'}",
            f"payload={json.dumps(safe_data(record['payload']), ensure_ascii=False, default=str)}",
            f"elapsed_ms={record['elapsed_ms']}" if "elapsed_ms" in record else "",
        )).strip()
        flow_logger.info("%s", details, stacklevel=2)

    async def create(self) -> dict[str, Any]:
        return await self.store.create_session()

    async def get(self, session_id: str) -> dict[str, Any] | None:
        session = await self.store.get_session(session_id)
        if session is None:
            return None
        recent = await self.store.turns(session_id, self.settings.recent_turns)
        return {"session_id": session_id, "created_at": session["created_at"], "last_active_at": session["last_active_at"], "turns": recent}

    async def delete(self, session_id: str) -> bool:
        async with self._locks[session_id]:
            return await self.store.delete_session(session_id)

    async def _summary(self, session_id: str, request_id: str, model: str, turns: list[dict[str, Any]], tracer: RunTracer | None = None) -> str | None:
        if not turns:
            return None
        source = "\n".join(f"用户: {turn['user_text']}\n助手: {turn['assistant_text']}" for turn in turns)
        messages = [
            {"role": "system", "content": self.context.prompts.render("summary_system")},
            {"role": "user", "content": self.context.prompts.render("summary_user", history=source)},
        ]
        source_hash = hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode("utf-8")).hexdigest()
        start, end = turns[0]["seq"], turns[-1]["seq"]
        cached = await self.store.get_summary(session_id, start, end, source_hash)
        if cached is not None:
            await self.store.trace(session_id, request_id, 0, "summary_cache_hit", {"start_seq": start, "end_seq": end})
            self._flow(session_id, request_id, "summary_cache_hit", "summary", {"start_seq": start, "end_seq": end, "content": cached})
            return cached
        config = self.settings.models[model]
        if self.context.estimate(messages, [], config) > self.context.input_budget(config):
            self._flow(session_id, request_id, "summary_skipped", "summary", {"reason": "input_budget_exceeded", "start_seq": start, "end_seq": end})
            return None
        try:
            summary_step_id = await tracer.start("summary", model, {"start_seq": start, "end_seq": end}) if tracer else None
            await self.store.trace(session_id, request_id, 0, "summary_request", {"start_seq": start, "end_seq": end, "messages": messages})
            self._flow(session_id, request_id, "summary_generation_started", "summary", {"start_seq": start, "end_seq": end, "messages": messages})
            async with asyncio.timeout(self.settings.summary_timeout_seconds):
                if tracer and summary_step_id:
                    with model_scope(tracer.run_id, summary_step_id):
                        answer = await self.models.chat(model, messages)
                else:
                    answer = await self.models.chat(model, messages)
            content = answer.get("content") or ""
            if not isinstance(content, str) or not content.strip():
                if tracer and summary_step_id:
                    await tracer.finish(summary_step_id, "failed", error=ValueError("empty summary"))
                self._flow(session_id, request_id, "summary_empty", "summary", {"start_seq": start, "end_seq": end, "answer": answer})
                return None
            await self.store.trace(session_id, request_id, 0, "summary_response", {"content": content})
            await self.store.save_summary(session_id, start, end, source_hash, content)
            if tracer and summary_step_id:
                await tracer.finish(summary_step_id, "succeeded", {"summary": content})
            await self.store.trace(session_id, request_id, 0, "summary", {"start_seq": start, "end_seq": end, "source_hash": source_hash})
            self._flow(session_id, request_id, "summary_saved", "summary", {"start_seq": start, "end_seq": end, "content": content})
            return content
        except Exception as exc:
            if tracer and 'summary_step_id' in locals() and summary_step_id:
                await tracer.finish(summary_step_id, "failed", error=exc)
            await self.store.trace(session_id, request_id, 0, "summary_error", {"type": type(exc).__name__, "message": str(exc)})
            self._flow(session_id, request_id, "summary_failed", "summary", {"type": type(exc).__name__, "message": str(exc)})
            return None

    async def chat(self, session_id: str, client_message_id: str, model: str, content: str, *, acceptance=None) -> dict[str, Any]:
        started_at = time.monotonic()
        self._flow(session_id, None, "request_received", "request", {
            "client_message_id": client_message_id, "model": model, "content": content,
        }, started_at)
        entered_lock = False
        try:
            async with asyncio.timeout(self.settings.request_timeout_seconds):
                async with self._locks[session_id]:
                    entered_lock = True
                    response, request_id = await self._chat_locked(session_id, client_message_id, model, content, started_at, acceptance=acceptance)
        except BaseException as exc:
            if not entered_lock:
                self._flow(session_id, None, "request_failed", "request", {"type": type(exc).__name__, "message": str(exc)}, started_at)
            raise
        if self.memory_worker and response.get("memory_job_id"):
            self.memory_worker.wake()
            if "记住" in content or "remember" in content.lower():
                await self.memory_worker.wait(response["memory_job_id"])
        if self.skill_worker and response.get('skill_job_id'):
            self.skill_worker.wake()
        if self.persona_worker and response.get('persona_job_id'):
            self.persona_worker.wake()
        return response

    async def _chat_locked(self, session_id: str, client_message_id: str, model: str, content: str, started_at: float, *, acceptance=None) -> tuple[dict[str, Any], str | None]:
        try:
            session = await self.store.get_session(session_id)
        except BaseException as exc:
            self._flow(session_id, None, "request_failed", "session_lookup", {"type": type(exc).__name__, "message": str(exc)}, started_at)
            raise
        if session is None:
            self._flow(session_id, None, "request_failed", "session_lookup", {"reason": "session_not_found"}, started_at)
            raise KeyError("session not found")
        self._flow(session_id, None, "session_found", "session_lookup")
        try:
            request = await self.store.begin_request(session_id, client_message_id)
        except BaseException as exc:
            self._flow(session_id, None, "request_failed", "request_registration", {"type": type(exc).__name__, "message": str(exc)}, started_at)
            raise
        request_id = request["id"]
        if request["status"] in {'succeeded', 'acceptance_failed'}:
            try:
                response = json.loads(request["response_json"])
            except BaseException as exc:
                self._flow(session_id, request_id, "request_failed", "response_restore", {"type": type(exc).__name__, "message": str(exc)}, started_at)
                raise
            self._flow(session_id, request_id, "cached_response_returned", "response", {"response": response}, started_at)
            return response, None
        if request["status"] != "new":
            self._flow(session_id, request_id, "request_conflict", "request_registration", {"status": request["status"]}, started_at)
            raise SessionConflict("This message was already started; retry with a new message ID after checking tool effects")
        self._flow(session_id, request_id, "request_started", "request_registration", {"status": request["status"]}, started_at)
        tracer = RunTracer(self.store, session_id, request_id)
        self._active[request_id] = asyncio.current_task()
        context_step_id = None
        try:
            await self.store.start_run(session_id, request_id, model, content, http_request_id.get())
            context_step_id = await tracer.start("context", "build_context", {"model": model})
            turns = await self.store.turns(session_id)
            selected, expired = self.context.select(content, turns, session["last_active_at"])
            now = time.time()
            selected_turns = [{
                "seq": turn["seq"],
                "score": round(self.context.score(content, turn, now), 4),
                "user_text": turn["user_text"],
                "assistant_text": turn["assistant_text"],
            } for turn in selected]
            recall_payload = {"expired": expired, "selected": selected_turns}
            await self.store.trace(session_id, request_id, 0, "recall", recall_payload)
            self._flow(session_id, request_id, "context_recalled", "context", recall_payload)
            groups = self.context.groups(selected)
            current = [{"role": "user", "content": content}]
            persona_snapshot = await self.persona.snapshot() if self.persona else None
            if persona_snapshot is not None:
                await self.store.trace(session_id, request_id, 0, 'persona_loaded', {
                    'revisions': {name: persona_snapshot[name]['revision'] for name in ('user', 'soul')},
                    'warnings': persona_snapshot['errors'],
                })
            recalled_memories = await self.semantic.search("local", content) if self.semantic else await self.memories.search("local", content) if self.memories else []
            recalled_skills = await self.skill_retriever.search(content) if self.skill_retriever else []
            memory_diagnostics = {}
            task_enabled = self.agent.task is not None and self.agent.task.enabled
            # Preflight the actual first stage. Planning exposes no callable
            # tools; execution validates its own schemas and task state later.
            preflight_tools = [] if task_enabled else self.agent.tools.schemas
            preflight_instruction = self.agent.prompts.render('task_plan') if task_enabled else ''
            fitted_messages, fitted = self.context.fit(groups, current, preflight_tools, self.settings.models[model], memories=recalled_memories, memory_diagnostics=memory_diagnostics, skills=recalled_skills, persona=persona_snapshot, task_instruction=preflight_instruction)
            await tracer.finish(context_step_id, "succeeded", {"selected_turns": [item["seq"] for item in selected_turns], "fitted_groups": len(fitted), "memory_count": len(recalled_memories), "memory_selection": memory_diagnostics, "memory_scores": [{"id": item["id"], "relevance": item["relevance"], "semantic_similarity": item.get("semantic_similarity"), "priority": item["priority"]} for item in recalled_memories], "message_count": len(fitted_messages)})
            context_step_id = None
            self._flow(session_id, request_id, "context_fitted", "context", {
                "selected_group_count": len(groups), "fitted_group_count": len(fitted),
                "dropped_group_count": len(groups) - len(fitted), "messages": fitted_messages,
            })
            if expired and len(fitted) < len(groups):
                kept_ids = {id(group) for group in fitted}
                dropped = [turn for turn, group in zip(selected, groups) if id(group) not in kept_ids]
                summary = await self._summary(session_id, request_id, model, dropped, tracer)
                if summary:
                    fitted = [[{"role": "assistant", "content": self.context.prompts.render("history_summary", summary=summary, source_range=f"{dropped[0]['seq']}-{dropped[-1]['seq']}")}], *fitted]
            result = await self.agent.run(
                model, current, context=self.context, model_config=self.settings.models[model], history_groups=fitted, memories=recalled_memories,
                skills=recalled_skills,
                persona=persona_snapshot,
                trace=lambda step, event, payload: self._record_trace(session_id, request_id, step, event, payload),
                before_tool=lambda: self.store.mark_side_effect(request_id),
                tracer=tracer,
                runtime=RunRuntime(self.store, request_id, self.agent.tools, self.settings.tool_policy, self.settings.tool_root),
                acceptance=acceptance,
            )
            self._flow(session_id, request_id, "agent_completed", "agent", {"result": result})
            if persona_snapshot is not None:
                result['persona'] = {'revisions': {name: persona_snapshot[name]['revision'] for name in ('user', 'soul')}, 'warnings': persona_snapshot['errors']}
            response = await self.store.complete(session_id, request_id, client_message_id, content, model, result,
                                                 memory_job=self.memories is not None and self.settings.memory_learning_enabled,
                                                 skill_job=self.skill_worker is not None and self.settings.skill_learning_enabled,
                                                 persona_job=self.persona_worker is not None)
            if self.semantic:
                self.semantic.wake()
            self._flow(session_id, request_id, "request_completed", "response", {"response": response}, started_at)
            return response, request_id
        except RunSuspended:
            raise
        except asyncio.CancelledError:
            runtime = RunRuntime(self.store, request_id, self.agent.tools)
            run = await self.store.get_run(session_id, request_id)
            if run and run['status'] == 'cancelled':
                raise RunSuspended('cancelled')
            await self.store.fail(request_id, 'Request interrupted or timed out')
            raise
        except BaseException as exc:
            if context_step_id:
                await tracer.finish(context_step_id, "failed", error=exc)
            self._flow(session_id, request_id, "request_failed", "request", {"type": type(exc).__name__, "message": str(exc)}, started_at)
            await self.store.trace(session_id, request_id, 0, "error", {"type": type(exc).__name__, "message": str(exc)})
            await self.store.fail(request_id, str(exc))
            raise
        finally:
            self._active.pop(request_id, None)

    async def cancel_run(self, session_id, run_id):
        run = await self.store.get_run(session_id, run_id)
        if run is None:
            raise KeyError('run not found')
        if run['status'] in {'succeeded', 'acceptance_failed'}:
            raise SessionConflict('completed runs cannot be cancelled')
        if run['status'] == 'cancelled':
            return {'run_id': run_id, 'status': 'cancelled'}
        changed = await self.store._call(lambda db: db.execute("UPDATE chat_requests SET status='cancelled' WHERE id=? AND status NOT IN ('succeeded','acceptance_failed')", (run_id,)).rowcount)
        if not changed:
            raise SessionConflict('completed runs cannot be cancelled')
        task = self._active.get(run_id)
        if task and not task.done():
            task.cancel()
        return {'run_id': run_id, 'status': 'cancelled'}

    async def resume_run(self, session_id, run_id):
        if self._locks[session_id].locked():
            raise SessionConflict('session is busy')
        async with self._locks[session_id]:
            run = await self.store.get_run(session_id, run_id)
            if run is None:
                raise KeyError('run not found')
            if run['status'] in {'succeeded', 'acceptance_failed'}:
                raise SessionConflict('run already completed')
            runtime = RunRuntime(self.store, run_id, self.agent.tools, self.settings.tool_policy, self.settings.tool_root)
            state = await runtime.load()
            if state is None:
                raise SessionConflict('run has no checkpoint')
            if run_id in self._active:
                raise SessionConflict('run is active')
            self._active[run_id] = asyncio.current_task()
            tracer = RunTracer(self.store, session_id, run_id)
            try:
                changed = await self.store._call(lambda db: db.execute(
                    "UPDATE chat_requests SET status='running',error=NULL WHERE id=? AND status=?",
                    (run_id, run['status'])).rowcount)
                if not changed:
                    raise SessionConflict('run state changed; refresh before resuming')
                await runtime.check_control()
                await self.store._call(lambda db: db.execute('UPDATE runs SET finished_at=NULL WHERE id=?', (run_id,)))
                async with asyncio.timeout(self.settings.request_timeout_seconds):
                    result = await self.agent.run(state['model'], state['conversation'], context=self.context,
                        model_config=self.settings.models[state['model']], tracer=tracer, runtime=runtime,
                        trace=lambda step, event, payload: self._record_trace(session_id, run_id, step, event, payload))
                    persona = state.get('persona')
                    if persona:
                        result['persona'] = {'revisions': {n: persona[n]['revision'] for n in ('user', 'soul')}, 'warnings': persona['errors']}
                    response = await self.store.complete(session_id, run_id, run['client_message_id'],
                        state['conversation'][0]['content'], state['model'], result,
                        memory_job=self.memories is not None and self.settings.memory_learning_enabled,
                        skill_job=self.skill_worker is not None and self.settings.skill_learning_enabled,
                        persona_job=self.persona_worker is not None)
                for worker in (self.memory_worker, self.skill_worker, self.persona_worker, self.semantic):
                    if worker:
                        worker.wake()
                return response
            except RunSuspended:
                raise
            except SessionConflict:
                raise
            except asyncio.CancelledError:
                run = await self.store.get_run(session_id, run_id)
                if run and run['status'] == 'cancelled':
                    raise RunSuspended('cancelled')
                await self.store.fail(run_id, 'Request interrupted or timed out')
                raise
            except BaseException as exc:
                await self.store.fail(run_id, str(exc))
                raise
            finally:
                self._active.pop(run_id, None)

    async def _record_trace(self, session_id: str, request_id: str, step: int, event: str, payload: Any) -> None:
        await self.store.trace(session_id, request_id, step, event, payload)
        self._flow(session_id, request_id, f"trace.{event}", "agent", {"step": step, "data": payload})
