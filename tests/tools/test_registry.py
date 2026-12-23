"""Registry checks independent of built-in file tools."""
import asyncio
import json

from jsonschema.exceptions import SchemaError

from x_claw.agent.react import Agent
from x_claw.tools.registry import ToolDefinition, ToolRegistry


async def check_registry() -> None:
    registry = ToolRegistry()
    executed = []

    async def total(items):
        executed.append(items)
        return {"total": sum(items)}

    parameters = {
        "type": "object", "properties": {"items": {"type": "array", "items": {"type": "integer"}, "minItems": 1}},
        "required": ["items"],
    }
    definition = ToolDefinition("total", "Sum integers", parameters, total)
    registry.register(definition)
    parameters["required"].clear()
    exported = registry.schemas
    assert exported[0]["function"]["parameters"]["additionalProperties"] is False
    exported[0]["function"]["parameters"]["required"].clear()
    assert registry.schemas[0]["function"]["parameters"]["required"] == ["items"]
    for arguments in ('{', '[]', 'null', {}, {"items": "1"}, {"items": [True]}, {"items": []}, {"items": [1], "extra": 2}):
        assert "error" in json.loads(await registry.execute("total", arguments))
    assert not executed
    assert "unknown tool" in json.loads(await registry.execute("missing", {}))["error"]
    assert json.loads(await registry.execute("total", '{"items": [1, 2]}')) == {"total": 3}
    assert json.loads(await registry.execute("total", {"items": [4]})) == {"total": 4}
    try:
        registry.register(definition)
    except ValueError as exc:
        assert "already registered" in str(exc)
    else:
        raise AssertionError("duplicate registration accepted")
    try:
        registry.register(ToolDefinition("invalid", "", {"type": "object", "required": "items"}, total))
    except SchemaError:
        pass
    else:
        raise AssertionError("invalid schema accepted")
    assert len(registry.schemas) == 1

    async def failing():
        raise OSError("operation failed")

    registry.register(ToolDefinition("failing", "", {"type": "object"}, failing))
    assert json.loads(await registry.execute("failing", {})) == {"error": "operation failed"}

    async def cancelled():
        raise asyncio.CancelledError()

    registry.register(ToolDefinition("cancelled", "", {"type": "object"}, cancelled))
    try:
        await registry.execute("cancelled", {})
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("cancellation swallowed")

    class Models:
        async def chat(self, model, messages, tools):
            assert tools == registry.schemas
            if messages[-1]["role"] == "user":
                return {"tool_calls": [{"id": "sum-1", "function": {"name": "total", "arguments": '{"items": [5, 6]}'}}]}
            assert messages[-1]["tool_call_id"] == "sum-1"
            assert json.loads(messages[-1]["content"]) == {"total": 11}
            return {"content": "11"}

    result = await Agent(Models(), registry, 2, 2).run("test", [{"role": "user", "content": "sum"}])
    assert result["content"] == "11"
    print("registry: ok")


if __name__ == "__main__":
    asyncio.run(check_registry())
