"""Versioned skill contract and database tables."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


class SkillDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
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


SCHEMA = """
CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, version INTEGER NOT NULL,
    status TEXT NOT NULL, manual INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
    definition_json TEXT, validation_json TEXT NOT NULL DEFAULT '{}',
    source_ids_json TEXT NOT NULL DEFAULT '[]', triggers_json TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_versions (
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE, version INTEGER NOT NULL,
    definition_json TEXT NOT NULL, validation_json TEXT NOT NULL, source_ids_json TEXT NOT NULL,
    created_at REAL NOT NULL, PRIMARY KEY(skill_id,version)
);
CREATE TABLE IF NOT EXISTS skill_experiences (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, model TEXT NOT NULL, user_text TEXT NOT NULL,
    calls_json TEXT NOT NULL, recalled_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_exp_time ON skill_experiences(created_at DESC);
CREATE TABLE IF NOT EXISTS skill_jobs (
    id TEXT PRIMARY KEY REFERENCES skill_experiences(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL, lease_until REAL, claim_token TEXT, result_json TEXT,
    error TEXT, created_at REAL NOT NULL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_skill_jobs_ready ON skill_jobs(status,available_at);
CREATE TABLE IF NOT EXISTS skill_embeddings (
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE, version INTEGER NOT NULL,
    model_id TEXT NOT NULL, vector_json TEXT NOT NULL, PRIMARY KEY(skill_id,model_id)
);
CREATE TABLE IF NOT EXISTS skill_sources (
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    experience_id TEXT NOT NULL, session_id TEXT NOT NULL,
    PRIMARY KEY(skill_id,experience_id)
);
CREATE INDEX IF NOT EXISTS idx_skill_sources_session ON skill_sources(session_id);
"""
