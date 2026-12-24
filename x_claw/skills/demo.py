"""Preview the actual skill prompt and exercise timestamp tools without an LLM."""
import asyncio
import json

from x_claw.config.settings import Settings
from x_claw.context.builder import ContextBuilder
from x_claw.skills.filesystem import FileSkills, register_clock
from x_claw.tools.files import FileTools


async def main():
    settings = Settings.load()
    skills = FileSkills(settings.tool_root)
    tools = FileTools(settings.tool_root)
    register_clock(tools)
    skills.register_tools(tools)
    messages, _ = ContextBuilder(settings).fit(
        [], [{"role": "user", "content": "创建一个文件，写入当前时间。"}],
        tools.schemas, settings.models[settings.default_model], skills=await skills.list())
    preview = settings.tool_root / 'skill-system-prompt.txt'
    preview.write_text(messages[0]['content'] + '\n', encoding='utf-8')
    loaded = json.loads(await tools.execute('load_skill', {'name': 'write-current-time'}))
    if 'error' in loaded:
        raise RuntimeError(loaded['error'])
    messages.extend([
        {"role": "assistant", "content": None, "tool_calls": [{"id": "load-demo", "type": "function",
            "function": {"name": "load_skill", "arguments": '{"name":"write-current-time"}'}}]},
        {"role": "tool", "tool_call_id": "load-demo", "content": json.dumps(loaded, ensure_ascii=False)},
    ])
    (settings.tool_root / 'skill-loaded-messages.json').write_text(
        json.dumps(messages, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    clock = json.loads(await tools.execute('current_time', {}))
    result = json.loads(await tools.execute('write_file', {'path': 'current-time.txt', 'content': clock['time'] + '\n'}))
    if 'error' in result:
        raise RuntimeError(result['error'])
    print(messages[0]['content'])
    print(f"\nCreated {result['path']}: {clock['time']}")
    print(f"Prompt saved to {preview}")


if __name__ == '__main__':
    asyncio.run(main())
