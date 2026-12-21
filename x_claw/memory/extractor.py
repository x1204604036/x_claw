"""Extract grounded, structured memories with the selected chat model."""
import asyncio
import json
from typing import Any

from x_claw.config.settings import ModelConfig
from x_claw.context.builder import ContextBuilder
from x_claw.models.client import ModelRegistry
from x_claw.prompts.renderer import PromptRenderer


class MemoryExtractor:
    def __init__(self, models: ModelRegistry, context: ContextBuilder, prompts: PromptRenderer, timeout_seconds: float):
        self.models = models
        self.context = context
        self.prompts = prompts
        self.timeout_seconds = timeout_seconds

    async def extract(self, model: str, config: ModelConfig, user_text: str, existing: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
        known = [{"category": item["category"], "key": item["memory_key"], "content": item["content"]} for item in existing[:20]]
        system = {"role": "system", "content": self.prompts.render("memory_extract_system")}
        while True:
            user = {"role": "user", "content": self.prompts.render(
                "memory_extract_user", user_text=user_text, existing_json=json.dumps(known, ensure_ascii=False))}
            messages = [system, user]
            if self.context.estimate(messages, []) <= self.context.input_budget(config):
                break
            if not known:
                return []
            known.pop()
        async with asyncio.timeout(self.timeout_seconds):
            options = {"response_format": {"type": "json_object"}, "reasoning_effort": "none"} if model == "ollama" else {}
            answer = await self.models.chat(model, messages, **options)
        content = answer.get("content")
        if not isinstance(content, str):
            raise ValueError("Memory extraction response is not text")
        raw = content.strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("Memory extraction response is not JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("memories"), list):
            raise ValueError("Memory extraction response has no memories list")
        result = []
        for item in payload["memories"][:4]:
            if not isinstance(item, dict):
                continue
            category, key, fact, evidence = (item.get(field) for field in ("category", "key", "content", "evidence"))
            if not all(isinstance(value, str) for value in (category, key, fact, evidence)):
                continue
            category, key, fact, evidence = (value.strip() for value in (category, key, fact, evidence))
            if category not in {"fact", "preference", "goal"} or not key or not fact or not evidence:
                continue
            if len(key) > 100 or len(fact) > 2000 or evidence not in user_text:
                continue
            result.append((category, key, fact))
        return result
