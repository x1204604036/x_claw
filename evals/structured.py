"""Strict JSON and local-only Draft 2020-12 schemas."""
import json
from typing import Any
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry


def resolve_schema(schema: Any) -> Any:
    if isinstance(schema, str):
        if schema not in {"memory-extraction-v1", "unified-extraction-v1"}:
            raise ValueError(f"unknown evaluation schema: {schema}")
        return json.loads(Path(__file__).with_name("schemas").joinpath(schema + '.json').read_text(encoding="utf-8"))
    return schema


def validate_schema(schema: Any) -> None:
    schema = resolve_schema(schema)
    Draft202012Validator.check_schema(schema)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"$ref", "$dynamicRef"} and isinstance(child, str) and not child.startswith("#"):
                    raise ValueError("evaluation schemas only support local fragment references")
                if key == "$schema" and child != "https://json-schema.org/draft/2020-12/schema":
                    raise ValueError("evaluation schemas use JSON Schema Draft 2020-12")
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)


def parse_json(text: str) -> Any:
    def invalid_constant(value: str) -> None:
        raise ValueError(f"invalid JSON constant: {value}")

    def unique_keys(pairs: list) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result
    return json.loads(text, parse_constant=invalid_constant, object_pairs_hook=unique_keys)


def schema_matches(instance: Any, schema: Any) -> bool:
    schema = resolve_schema(schema)
    validate_schema(schema)
    return Draft202012Validator(schema, registry=Registry()).is_valid(instance)
