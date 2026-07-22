from __future__ import annotations

from typing import Any


class ToolArgumentsError(ValueError):
    pass


def validate_arguments(arguments: dict[str, Any], schema: dict[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise ToolArgumentsError("工具参数必须是对象")
    if schema.get("type") != "object":
        raise ToolArgumentsError("当前只支持 object 类型的工具 Schema")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    for name in required:
        if name not in arguments:
            raise ToolArgumentsError(f"缺少必填参数: {name}")
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(arguments) - set(properties))
        if unknown:
            raise ToolArgumentsError(f"存在未知参数: {', '.join(unknown)}")
    for name, value in arguments.items():
        field_schema = properties.get(name)
        if field_schema is None:
            continue
        _validate_value(name, value, field_schema)


def _validate_value(name: str, value: Any, schema: dict[str, Any]) -> None:
    expected = schema.get("type")
    valid = {
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
        "array": lambda item: isinstance(item, list),
        "object": lambda item: isinstance(item, dict),
    }
    if expected in valid and not valid[expected](value):
        raise ToolArgumentsError(f"参数 {name} 必须是 {expected}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            raise ToolArgumentsError(f"参数 {name} 长度不能小于 {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            raise ToolArgumentsError(f"参数 {name} 长度不能超过 {schema['maxLength']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolArgumentsError(f"参数 {name} 不能小于 {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolArgumentsError(f"参数 {name} 不能大于 {schema['maximum']}")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolArgumentsError(f"参数 {name} 不在允许值范围内")

