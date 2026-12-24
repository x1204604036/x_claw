"""Deterministic checks; validation never executes a tool."""
import json

from x_claw.skills.schema import SkillDefinition


def validate_definition(definition, tools) -> dict:
    skill = SkillDefinition.model_validate(definition).model_dump()
    if len(json.dumps(skill, ensure_ascii=False).encode("utf-8")) > 16000:
        raise ValueError("Skill definition exceeds 16000 bytes")
    missing = set(skill["required_tools"]) - tools.catalog.keys()
    if missing:
        raise ValueError("Missing tools: " + ", ".join(sorted(missing)))
    return {"schema_valid": True, "read_only": all(tools.catalog[name]["read_only"] for name in skill["required_tools"])}
