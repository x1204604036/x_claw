"""Strict schemas for bounded model planning and progress assessment."""
import json
from jsonschema import validate, ValidationError


TEXTS = {'type': 'array', 'maxItems': 12, 'items': {'type': 'string', 'maxLength': 400}}
PLAN_SCHEMA = {'type': 'object', 'additionalProperties': False,
    'required': ['goal', 'deliverables', 'constraints', 'assumptions', 'gaps', 'mode'],
    'properties': {'goal': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
        'deliverables': TEXTS, 'constraints': TEXTS, 'assumptions': TEXTS,
        'mode': {'enum': ['direct', 'clarify', 'execute']},
        'gaps': {'type': 'array', 'maxItems': 8, 'items': {'type': 'object', 'additionalProperties': False,
            'required': ['id', 'question', 'required'], 'properties': {
                'id': {'type': 'string', 'minLength': 1, 'maxLength': 40},
                'question': {'type': 'string', 'maxLength': 400}, 'required': {'type': 'boolean'}}}}}}
REVIEW_SCHEMA = {'type': 'object', 'additionalProperties': False,
    'required': ['decision', 'gaps'], 'properties': {'strategy': {'type': 'string', 'maxLength': 500},
        'decision': {'enum': ['continue', 'replan', 'finalize', 'clarify']},
        'gaps': {'type': 'array', 'maxItems': 8, 'items': {'type': 'object', 'additionalProperties': False,
            'required': ['id', 'status', 'evidence_ids'], 'properties': {
                'id': {'type': 'string', 'maxLength': 40},
                'status': {'enum': ['open', 'resolved', 'unavailable']}, 'evidence_ids': TEXTS}}}}}


def parse(text, schema):
    try:
        if not isinstance(text, str) or len(text) > 16000:
            raise ValueError('structured response too large or missing')
        text = text.strip()
        if text.startswith(('```json\n', '```\n')) and text.endswith('\n```'):
            text = text.split('\n', 1)[1].rsplit('\n', 1)[0]
        value = json.loads(text)
        validate(value, schema)
        ids = [g['id'] for g in value['gaps']]
        if len(ids) != len(set(ids)):
            raise ValueError('duplicate gap ids')
        return value
    except (TypeError, ValueError, ValidationError) as exc:
        raise ValueError('Invalid structured task response') from exc


def parse_plan(text):
    return parse(text, PLAN_SCHEMA)


def parse_review(text):
    return parse(text, REVIEW_SCHEMA)
