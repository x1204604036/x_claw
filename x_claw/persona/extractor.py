"""Propose allowlisted field edits from the current user's words only."""
import asyncio
import json
import re

from x_claw.context.builder import ContextBuilder
from x_claw.context.evidence import ground_evidence, evidence_scope
from x_claw.persona.schema import FIELDS, validate_fields, allowed_field
from x_claw.prompts.renderer import DEFAULT_RENDERER


TEMPORARY = re.compile(r'这次|本次|本轮|这份|这篇|这封|暂时|仅限|今天|今晚|明天|下周|this time|temporar|tonight|today', re.I)
PERMANENT = re.compile(r'以后|今后|一直|长期|平时|通常|默认|习惯|主要|一贯|从今天起|从今天开始|from now on|always|permanent', re.I)
QUESTION = re.compile(r'吗|是不是|是否|什么|怎么|如何|为什么|假如|假设|如果|他说|她说|引用|[？?]|\b(if|suppose|quoted)\b', re.I)
SETTING = re.compile(r'(你|助手).{0,16}(叫|名字|名称|角色|语气|风格|回答|负责|担任|当|作为|扮演|是|做|执行|操作|协作|沟通)|your name|call yourself|you should', re.I)
SECRET = re.compile(r'\b(sk-|tvly-|bearer\s)|api.?key|密码|密钥', re.I)
PROFILE_LABEL = r'(?:名字|名称|称呼|职业|时区|常住地|语言|职责|角色|语气)'
PROFILE_LOOKUP = re.compile(
    r'(?:请问)?(?:我|你|我的|你的)(?:叫什么(?:名字)?|是谁|是做什么的|'
    rf'的?(?:主要)?{PROFILE_LABEL}(?:(?:和|及)(?:主要)?{PROFILE_LABEL})*'
    r'(?:是什么|是啥|叫什么)?)(?:呢|啊)?')


def is_profile_lookup(user_text):
    """Recognize only unambiguous profile queries, never mixed introductions."""
    clauses = [part.strip() for part in re.split(r'[，,。！？?!；;\n]', user_text) if part.strip()]
    return bool(clauses) and all(PROFILE_LOOKUP.fullmatch(part) for part in clauses)


class InvalidExtractionResponse(ValueError):
    """Malformed model output should retry rather than become an empty success."""


class PersonaExtractor:
    def __init__(self, models, settings, prompts=None):
        self.models, self.settings = models, settings
        self.prompts = prompts or DEFAULT_RENDERER
        self.context = ContextBuilder(settings, self.prompts)

    async def extract(self, model, user_text, snapshot):
        if is_profile_lookup(user_text):
            return []
        if not re.search(r'我|你|助手|名字|称呼|时区|语言|回答|语气|风格|职业|记住|忘记|以后|今后|\b(my|your|you|remember|forget|prefer)\b', user_text, re.I):
            return []
        payload = {'user_text': user_text, 'current_fields': {name: snapshot[name]['fields'] for name in FIELDS}}
        messages = [
            {'role': 'system', 'content': self.prompts.render('persona_extract_system', fields_json=json.dumps({key: sorted(value) for key, value in FIELDS.items()}))},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ]
        if self.context.estimate(messages, [], self.settings.models[model]) > self.context.input_budget(self.settings.models[model]):
            return []
        options = {'response_format': {'type': 'json_object'}, 'reasoning_effort': 'none'} if model == 'ollama' else {}
        async with asyncio.timeout(self.settings.persona_timeout_seconds):
            answer = await self.models.chat(model, messages, **options)
        raw = (answer.get('content') or '').strip()
        if raw.startswith('```json') and raw.endswith('```'):
            raw = raw[7:-3].strip()
        payload = json.loads(raw)
        self.validate_structure(payload)
        return self.validate(payload, user_text)

    @staticmethod
    def validate_structure(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get('changes'), list):
            raise InvalidExtractionResponse('Expected a changes list')
        for change in payload['changes']:
            if not isinstance(change, dict) or not all(
                isinstance(change.get(key), str) and change[key].strip()
                for key in ('document', 'field', 'operation', 'evidence')
            ):
                raise InvalidExtractionResponse('Each change requires document, field, operation and evidence')
            if change['operation'] not in {'set', 'delete'}:
                raise InvalidExtractionResponse('Unknown change operation')
            document, field = change['document'], change['field']
            if not allowed_field(document, field) or (
                field.startswith('extra.') and field[6:] in FIELDS.get(document, set())
            ):
                raise InvalidExtractionResponse('Use a canonical profile field or a distinct extra topic')
            if change['operation'] == 'set' and (
                not isinstance(change.get('value'), str) or not change['value'].strip()
            ):
                raise InvalidExtractionResponse('A set change requires a text value')
            if change['operation'] == 'delete' and (
                change.get('value') is not None
                or not re.search(r'忘记|删除|清除|forget|delete|remove', change['evidence'], re.I)
            ):
                raise InvalidExtractionResponse('A deletion requires explicit deletion evidence and null value')

    @staticmethod
    def validate(payload, user_text):
        accepted, seen = [], set()
        for change in payload.get('changes', [])[:8]:
            if not isinstance(change, dict):
                continue
            document, field, operation, evidence = (change.get(key) for key in ('document', 'field', 'operation', 'evidence'))
            if not all(isinstance(value, str) for value in (document, field, operation, evidence)):
                continue
            if not allowed_field(document, field) or operation not in {'set', 'delete'}:
                continue
            evidence = ground_evidence(evidence, user_text)
            if evidence is None:
                continue
            scope = evidence_scope(evidence, user_text)
            if QUESTION.search(scope):
                continue
            if TEMPORARY.search(scope) and not PERMANENT.search(scope):
                continue
            if operation == 'delete':
                if not re.search(r'忘记|删除|清除|forget|delete|remove', evidence, re.I):
                    continue
                value = None
            else:
                value = change.get('value')
                try:
                    value = validate_fields(document, {field: value})[field]
                except ValueError:
                    continue
                if SECRET.search(value):
                    continue
                if field in {'preferred_name', 'name', 'occupation', 'location'} and value not in evidence:
                    continue
                if field in {'response_style', 'language'} and not PERMANENT.search(evidence):
                    continue
                if field in {'response_style', 'language'} and re.search(r'项目|文档|报告', evidence):
                    continue
            if document == 'soul' and not SETTING.search(evidence):
                continue
            if (document, field) in seen:
                continue
            seen.add((document, field))
            accepted.append({'document': document, 'field': field, 'operation': operation, 'value': value, 'evidence': evidence})
        return accepted
