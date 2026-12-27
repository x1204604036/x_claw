"""One model decision routes durable statements to profiles or searchable memory."""
import asyncio
import json

from x_claw.context.builder import ContextBuilder
from x_claw.context.evidence import evidence_scope
from x_claw.memory.extractor import MemoryExtractor
from x_claw.persona.extractor import PersonaExtractor, InvalidExtractionResponse, is_profile_lookup, TEMPORARY, PERMANENT, QUESTION, SECRET
from x_claw.persona.schema import FIELDS, covered_by_profile
from x_claw.prompts.renderer import DEFAULT_RENDERER


class UnifiedExtractor:
    def __init__(self, models, settings, prompts=None):
        self.models, self.settings = models, settings
        self.prompts = prompts or DEFAULT_RENDERER
        self.context = ContextBuilder(settings, self.prompts)

    async def extract(self, model, user_text, existing, snapshot=None):
        if is_profile_lookup(user_text):
            return {'changes': [], 'memories': []}
        known = [{'id': item.get('id'), 'category': item['category'], 'key': item['memory_key'],
                  'content': item['content'], 'scope': item.get('scope', 'personal'),
                  'protected': bool(item.get('manual') or item.get('deleted'))} for item in existing[:20]]
        profile = {name: {'fields': snapshot[name]['fields'],
                          'protected_fields': snapshot[name].get('protected_fields', []),
                          'managed_fields': snapshot[name].get('managed_fields', [])} for name in FIELDS} if snapshot else None
        system = {'role': 'system', 'content': self.prompts.render('unified_extract_system',
                  fields_json=json.dumps({name: sorted(fields) for name, fields in FIELDS.items()}))}
        while True:
            user = {'role': 'user', 'content': json.dumps({'user_text': user_text,
                    'current_fields': profile, 'existing_memories': known}, ensure_ascii=False)}
            if self.context.estimate([system, user], [], self.settings.models[model]) <= self.context.input_budget(self.settings.models[model]):
                break
            if not known:
                return {'changes': [], 'memories': []}
            known.pop()
        options = {'response_format': {'type': 'json_object'}, 'reasoning_effort': 'none'} if model == 'ollama' else {}
        async with asyncio.timeout(max(self.settings.memory_extract_timeout_seconds, self.settings.persona_timeout_seconds)):
            answer = await self.models.chat(model, [system, user], **options)
        raw = answer.get('content')
        if not isinstance(raw, str):
            raise ValueError('Unified extraction response is not text')
        raw = raw.strip()
        if raw.startswith('```json') and raw.endswith('```'):
            raw = raw[7:-3].strip()
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not {'changes', 'memories'}.intersection(payload):
            raise InvalidExtractionResponse('Expected changes or memories')
        PersonaExtractor.validate_structure({'changes': payload.get('changes', [])})
        memories_payload = payload.get('memories', [])
        if not isinstance(memories_payload, list):
            raise InvalidExtractionResponse('Expected a memories list')
        for item in memories_payload:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(key), str) and item[key].strip()
                for key in ('category', 'key', 'content', 'evidence')
            ):
                raise InvalidExtractionResponse('Each memory requires category, key, content and evidence')
        changes = PersonaExtractor.validate(payload, user_text) if snapshot else []
        memory_payload = {'memories': payload.get('memories', [])}
        candidates = MemoryExtractor.validate(memory_payload, user_text, existing, known)
        # Route duplicate evidence to the profile; core profile aliases also cover
        # old records and protected/deleted fields. Project-specific facts remain searchable.
        routed_evidence = {change['evidence'] for change in changes}
        memories = []
        for item in candidates:
            evidence = item['evidence']
            scope = evidence_scope(evidence, user_text)
            if QUESTION.search(scope) or SECRET.search(item['content']):
                continue
            if TEMPORARY.search(scope) and not PERMANENT.search(scope):
                continue
            if evidence in routed_evidence:
                continue
            if snapshot and covered_by_profile({'memory_key': item['key'], 'scope': item['scope']}, snapshot):
                continue
            memories.append(item)
        return {'changes': changes, 'memories': memories}
