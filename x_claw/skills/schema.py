"""Structured synthesis contract rendered to a standard SKILL.md after review."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


class SkillDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(max_length=64, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(min_length=1, max_length=500)
    triggers: list[str] = Field(min_length=1, max_length=12)
    inputs: dict[str, Any]
    required_tools: list[str] = Field(min_length=1, max_length=12)
    instructions: list[str] = Field(min_length=1, max_length=16)
    success_criteria: list[str] = Field(min_length=1, max_length=8)
    fallback: str = Field(min_length=1, max_length=1000)

    @field_validator("triggers", "required_tools", "instructions", "success_criteria")
    @classmethod
    def nonempty_strings(cls, values):
        if any(not value.strip() or len(value) > 1000 for value in values):
            raise ValueError("Skill list entries must be nonempty and at most 1000 characters")
        return list(dict.fromkeys(value.strip() for value in values))

    @field_validator("inputs")
    @classmethod
    def input_schema(cls, schema):
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError("Invalid skill input schema") from exc
        if schema.get("type") != "object" or "$ref" in schema:
            raise ValueError("Skill inputs must be an inline object schema")
        return schema

