"""Small, allowlisted Markdown profiles and their persistent metadata."""
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from x_claw.prompts.renderer import DEFAULT_RENDERER


FIELDS = {
    'user': {'preferred_name', 'timezone', 'language', 'response_style', 'occupation', 'location'},
    'soul': {'name', 'role', 'tone'},
}
FILENAMES = {'user': 'USER.md', 'soul': 'SOUL.md'}
DEFAULTS = {
    'user': ({}, ''),
    'soul': ({'name': 'XClaw', 'role': '个人助手', 'tone': '清楚、直接、友好'}, '不确定时说明不确定。区分建议、已执行操作与实际验证结果。'),
}


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def allowed_field(document, field):
    return document in FIELDS and isinstance(field, str) and (
        field in FIELDS[document] or bool(re.fullmatch(r'extra\.[\w-]{1,64}', field)))


def validate_fields(document, fields):
    if document not in FIELDS or not isinstance(fields, dict) or any(not allowed_field(document, key) for key in fields):
        raise ValueError('Unknown profile document or field')
    if sum(key.startswith('extra.') for key in fields) > 20:
        raise ValueError('At most 20 profile extensions are allowed per document')
    result = {}
    for key, value in fields.items():
        limit = 600 if key.startswith('extra.') else 200
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f'{key} must be nonempty text of at most {limit} characters')
        result[key] = value.strip()
        if key == 'timezone':
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError('timezone must be a valid IANA time zone') from exc
    return result


def render_document(document, fields, notes=''):
    fields = validate_fields(document, fields)
    if not isinstance(notes, str):
        raise ValueError('Profile notes must be text')
    header_fields = {key: value for key, value in fields.items() if not key.startswith('extra.')}
    extensions = {key[6:]: value for key, value in fields.items() if key.startswith('extra.')}
    if extensions:
        header_fields['extensions'] = extensions
    header = yaml.safe_dump(header_fields, allow_unicode=True, sort_keys=True).strip()
    return f'---\n{header}\n---\n\n{notes.strip()}\n'


def parse_document(document, raw, max_bytes=8192):
    if len(raw.encode('utf-8')) > max_bytes:
        raise ValueError('Profile exceeds file size limit')
    match = re.fullmatch(r'---\r?\n(.*?)\r?\n---(?:\r?\n|$)(.*)', raw, re.S)
    if not match:
        raise ValueError('Profile requires YAML frontmatter')
    try:
        fields = yaml.safe_load(match[1])
    except yaml.YAMLError as exc:
        raise ValueError('Invalid profile YAML') from exc
    if fields is None:
        fields = {}
    if not isinstance(fields, dict):
        raise ValueError('Profile YAML must be a mapping')
    extensions = fields.pop('extensions', {})
    if not isinstance(extensions, dict) or any(not isinstance(key, str) for key in extensions):
        raise ValueError('Profile extensions must be a topic-to-text mapping')
    for key, value in extensions.items():
        if 'extra.' + key in fields:
            raise ValueError('Duplicate profile extension')
        fields['extra.' + key] = value
    fields = validate_fields(document, fields)
    return {'fields': fields, 'notes': match[2].strip(), 'revision': digest(raw)}


def prompt_text(snapshot, prompts=None):
    payload = {name: {'fields': snapshot[name]['fields'], 'notes': snapshot[name]['notes']} for name in FIELDS}
    requirements = {}
    for field in ('language', 'response_style'):
        if field in payload['user']['fields']:
            requirements['user.' + field] = payload['user']['fields'][field]
    # Only assistant requirements and allowlisted user preferences are actionable.
    # User background/notes are never promoted into instructions.
    soul = payload['soul']
    requirements.update({key: value for key, value in soul['fields'].items() if key.startswith('extra.')})
    if soul['notes']:
        requirements['soul.notes'] = soul['notes']
    return (prompts or DEFAULT_RENDERER).render('persona_context',
        persona_json=json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
        response_requirements_json=json.dumps(requirements, ensure_ascii=False, separators=(',', ':')) if requirements else '')


def covered_by_profile(memory, snapshot):
    if memory.get('scope') == 'project':
        return False
    aliases = {
        'preferred_name': {'名字', '我的名字', '用户姓名', '姓名', '称呼', '用户称呼'},
        'timezone': {'时区', '用户时区'},
        'language': {'语言', '回答语言', '回复语言', '偏好语言'},
        'response_style': {'回答风格', '回复风格', '回答长度', '回答篇幅'},
        'occupation': {'职业', '我的职业'},
        'location': {'常住地', '常住城市', '居住城市'},
    }
    key = str(memory.get('memory_key', '')).strip()
    fields = set(snapshot['user']['fields']) | set(snapshot['user'].get('managed_fields', []))
    return any(field in fields and key in names for field, names in aliases.items())


SCHEMA = '''
CREATE TABLE IF NOT EXISTS persona_fields (
    document TEXT NOT NULL, field TEXT NOT NULL, value_hash TEXT NOT NULL,
    source_at REAL NOT NULL, manual INTEGER NOT NULL, deleted INTEGER NOT NULL,
    last_job_id TEXT, PRIMARY KEY(document,field)
);
CREATE TABLE IF NOT EXISTS persona_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, document TEXT NOT NULL, revision TEXT NOT NULL,
    raw TEXT NOT NULL, source TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS persona_jobs (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    model TEXT NOT NULL, user_text TEXT NOT NULL, source_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL, lease_until REAL, claim_token TEXT,
    plan_json TEXT, result_json TEXT, error TEXT, created_at REAL NOT NULL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_persona_jobs_ready ON persona_jobs(status,available_at);
'''
