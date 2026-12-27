"""Synthesize from training traces and independently validate a held-out request."""
import asyncio
import json

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from x_claw.context.builder import ContextBuilder, ContextTooLong, terms
from x_claw.observability.tracing import safe_text
from x_claw.prompts.renderer import DEFAULT_RENDERER
from x_claw.skills.schema import SkillDefinition
from x_claw.skills.validator import validate_definition
from x_claw.skills.filesystem import render_skill


class SkillLearner:
    def __init__(self, store, tools, models, settings, prompts=None):
        self.store, self.tools, self.models, self.settings = store, tools, models, settings
        self.prompts = prompts or DEFAULT_RENDERER
        self.context = ContextBuilder(settings, self.prompts)

    def signature(self, experience):
        calls = experience["calls"]
        if not calls or len(calls) > 12:
            return None
        catalog = self.tools.catalog
        names = []
        for call in calls:
            if not isinstance(call, dict) or call.get("status") != "succeeded" or call.get("name") not in catalog:
                return None
            try:
                if not isinstance(call.get("arguments"), dict):
                    return None
                Draft202012Validator(catalog[call["name"]]["parameters"]).validate(call["arguments"])
                result = json.loads(call["result"])
                if isinstance(result, dict) and "error" in result:
                    return None
            except (ValueError, TypeError, KeyError, ValidationError):
                return None
            names.append(call["name"])
        return tuple(names)

    def messages(self, template, payload):
        return [
            {"role": "system", "content": self.prompts.render(template, schema_json=json.dumps(SkillDefinition.model_json_schema(), ensure_ascii=False))},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]

    async def ask(self, model, template, payload):
        messages = self.messages(template, payload)
        if self.context.estimate(messages, [], self.settings.models[model]) > self.context.input_budget(self.settings.models[model]):
            raise ValueError("Skill learning input exceeds context budget")
        options = {"response_format": {"type": "json_object"}, "reasoning_effort": "none"} if model == "ollama" else {}
        answer = await self.models.chat(model, messages, **options)
        raw = (answer.get("content") or "").strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Skill learning response must be a JSON object")
        return payload

    async def learn(self, job):
        current = await self.store.experience(job["id"])
        if current is None:
            return {"outcome": "source_deleted"}
        signature = self.signature(current)
        if not signature:
            return {"outcome": "no_valid_tool_evidence"}
        previous = await self.store.experiences(limit=100, before=current["created_at"],
                                                predicate=lambda item: self.signature(item) == signature)
        needed = self.settings.skill_min_experiences - 1
        if len(previous) < needed:
            return {"outcome": "insufficient_evidence", "valid_requests": len(previous) + 1}
        # Remove concrete argument values before comparing task wording. A directory
        # name should not outrank a matching task with a different directory.
        def task_terms(experience):
            text = experience["user_text"]
            for call in experience["calls"]:
                for value in call["arguments"].values():
                    if isinstance(value, str) and len(value) > 1:
                        text = text.replace(value, " ")
            return terms(text)
        query_terms = task_terms(current)
        previous.sort(key=lambda item: len(query_terms & task_terms(item)) / max(1, len(query_terms)), reverse=True)
        training = previous[:max(needed, 6)]
        known = await self.store.files.list()
        async with asyncio.timeout(self.settings.skill_timeout_seconds):
            payload = {
                "training_experiences": training,
                "known_skills": known[:8],
                "tool_catalog": {name: self.tools.catalog[name] for name in set(signature)},
            }
            budget = self.context.input_budget(self.settings.models[current["model"]])
            while self.context.estimate(self.messages("skill_extract_system", payload), [], self.settings.models[current["model"]]) > budget:
                if payload["known_skills"]:
                    payload["known_skills"].pop()
                elif len(training) > needed:
                    training.pop()
                else:
                    return {"outcome": "input_budget"}
            proposal = await self.ask(current["model"], "skill_extract_system", payload)
            if proposal.get("skill") is None:
                return {"outcome": "no_reusable_pattern"}
            ids = proposal.get("evidence_ids")
            allowed = {item["id"] for item in training}
            if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids) or len(set(ids)) < needed or not set(ids).issubset(allowed):
                return {"outcome": "invalid_evidence"}
            allowed = set(ids)
            training = [item for item in training if item["id"] in allowed]
            definition = SkillDefinition.model_validate(proposal["skill"]).model_dump()
            checks = validate_definition(definition, self.tools)
            if set(definition["required_tools"]) != set(signature):
                return {"outcome": "unsupported_tool_dependency"}
            # A discoverable skill must be loadable in full. Use the whole rendered
            # file as a conservative upper bound (load_skill omits frontmatter).
            raw = render_skill(definition)
            metadata = {key: definition[key] for key in ('name', 'description')}
            metadata.update(id=definition['name'], path=f"skills/{definition['name']}/SKILL.md", version='0' * 12)
            loaded_json = json.dumps({**metadata, 'instructions': raw}, ensure_ascii=False)
            if len(raw.encode('utf-8')) > 12_000 or len(loaded_json.encode('utf-8')) > self.settings.max_tool_result_bytes:
                return {'outcome': 'output_budget'}
            try:
                self.context.fit([], [
                    {'role': 'user', 'content': current['user_text']},
                    {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'load', 'type': 'function',
                     'function': {'name': 'load_skill', 'arguments': json.dumps({'name': definition['name']})}}]},
                    {'role': 'tool', 'tool_call_id': 'load', 'content': loaded_json},
                ], self.tools.schemas, self.settings.models[current['model']], skills=[metadata, *known], truncate_tools=False)
            except ContextTooLong:
                return {'outcome': 'output_budget'}
            review = await self.ask(current["model"], "skill_validate_system", {
                "skill": definition, "training_ids": sorted(allowed), "training_experiences": training,
                "holdout": current,
            })
        approved = all(review.get(key) is True for key in ("approved", "matches_holdout", "parameterized", "no_new_permissions"))
        report = {**checks, "approved": approved, "holdout_id": current["id"],
                  "evidence_count": len(allowed) + 1, "reason": safe_text(review.get("reason", ""), 1000),
                  "method": "historical_holdout_review", "user_confirmed": False}
        if not approved:
            return {"outcome": "candidate", "skill": definition, "validation": report}
        result = await self.store.publish(definition, source_ids=[*sorted(allowed), current['id']], job=job)
        return {**(result or {"outcome": "protected_or_stale"}), "validation": report}
