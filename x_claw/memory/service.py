"""Session orchestration around context selection and the ReAct agent."""
import asyncio
import hashlib
import json
import time
from collections import defaultdict
from typing import Any

from x_claw.agent.react import Agent
from x_claw.config.settings import Settings
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.models.client import ModelRegistry


class SessionConflict(Exception):
    pass


class SessionService:
    def __init__(self, store: SessionStore, context: ContextBuilder, agent: Agent, models: ModelRegistry, settings: Settings):
        self.store = store
        self.context = context
        self.agent = agent
        self.models = models
        self.settings = settings
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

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

    async def _summary(self, session_id: str, request_id: str, model: str, turns: list[dict[str, Any]]) -> str | None:
        if not turns:
            return None
        source = "\n".join(f"用户: {turn['user_text']}\n助手: {turn['assistant_text']}" for turn in turns)
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
        start, end = turns[0]["seq"], turns[-1]["seq"]
        cached = await self.store.get_summary(session_id, start, end, source_hash)
        if cached is not None:
            await self.store.trace(session_id, request_id, 0, "summary_cache_hit", {"start_seq": start, "end_seq": end})
            return cached
        messages = [
            {"role": "system", "content": self.context.prompts.render("summary_system")},
            {"role": "user", "content": self.context.prompts.render("summary_user", history=source)},
        ]
        config = self.settings.models[model]
        if self.context.estimate(messages, []) > self.context.input_budget(config):
            return None
        try:
            await self.store.trace(session_id, request_id, 0, "summary_request", {"start_seq": start, "end_seq": end, "messages": messages})
            async with asyncio.timeout(self.settings.summary_timeout_seconds):
                answer = await self.models.chat(model, messages)
            content = answer.get("content") or ""
            if not isinstance(content, str) or not content.strip():
                return None
            await self.store.trace(session_id, request_id, 0, "summary_response", {"content": content})
            await self.store.save_summary(session_id, start, end, source_hash, content)
            await self.store.trace(session_id, request_id, 0, "summary", {"start_seq": start, "end_seq": end, "source_hash": source_hash})
            return content
        except Exception as exc:
            await self.store.trace(session_id, request_id, 0, "summary_error", {"type": type(exc).__name__, "message": str(exc)})
            return None

    async def chat(self, session_id: str, client_message_id: str, model: str, content: str) -> dict[str, Any]:
        async with asyncio.timeout(self.settings.request_timeout_seconds):
            async with self._locks[session_id]:
                return await self._chat_locked(session_id, client_message_id, model, content)

    async def _chat_locked(self, session_id: str, client_message_id: str, model: str, content: str) -> dict[str, Any]:
        session = await self.store.get_session(session_id)
        if session is None:
            raise KeyError("session not found")
        request = await self.store.begin_request(session_id, client_message_id)
        if request["status"] == "succeeded":
            return json.loads(request["response_json"])
        if request["status"] != "new":
            raise SessionConflict("This message was already started; retry with a new message ID after checking tool effects")
        request_id = request["id"]
        try:
            turns = await self.store.turns(session_id)
            selected, expired = self.context.select(content, turns, session["last_active_at"])
            now = time.time()
            await self.store.trace(session_id, request_id, 0, "recall", {"expired": expired, "selected": [{"seq": turn["seq"], "score": round(self.context.score(content, turn, now), 4)} for turn in selected]})
            groups = self.context.groups(selected)
            current = [{"role": "user", "content": content}]
            _, fitted = self.context.fit(groups, current, self.agent.tools.schemas, self.settings.models[model])
            if expired and len(fitted) < len(groups):
                kept_ids = {id(group) for group in fitted}
                dropped = [turn for turn, group in zip(selected, groups) if id(group) not in kept_ids]
                summary = await self._summary(session_id, request_id, model, dropped)
                if summary:
                    fitted = [[{"role": "assistant", "content": self.context.prompts.render("history_summary", summary=summary, source_range=f"{dropped[0]['seq']}-{dropped[-1]['seq']}")}], *fitted]
            result = await self.agent.run(
                model, current, context=self.context, model_config=self.settings.models[model], history_groups=fitted,
                trace=lambda step, event, payload: self.store.trace(session_id, request_id, step, event, payload),
                before_tool=lambda: self.store.mark_side_effect(request_id),
            )
            return await self.store.complete(session_id, request_id, client_message_id, content, model, result)
        except BaseException as exc:
            await self.store.trace(session_id, request_id, 0, "error", {"type": type(exc).__name__, "message": str(exc)})
            await self.store.fail(request_id, str(exc))
            raise
