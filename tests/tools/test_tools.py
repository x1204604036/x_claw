import asyncio
import json
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_tools(root: Path) -> None:
    tools = FileTools(root)
    assert len(tools.schemas) == 3
    written = json.loads(await tools.execute("write_file", {"path": "notes/a.txt", "content": "测试"}))
    assert written["bytes"] == 6
    assert json.loads(await tools.execute("read_file", {"path": "notes/a.txt"}))["content"] == "测试"
    assert "notes/" in json.loads(await tools.execute("list_files", {"path": "."}))["files"]
    assert "error" in json.loads(await tools.execute("read_file", {"path": "../outside"}))
    for name, args in (
        ("write_file", {"path": "invalid.txt"}),
        ("write_file", {"path": "invalid.txt", "content": 123}),
        ("write_file", {"path": "invalid.txt", "content": "bad", "extra": True}),
        ("read_file", {"path": 123}),
        ("list_files", {}),
    ):
        assert "error" in json.loads(await tools.execute(name, args))
    assert not (root / "invalid.txt").exists()
    assert "error" in json.loads(await tools.execute("write_file", {"path": "large.txt", "content": "x" * 100_001}))
    assert not (root / "large.txt").exists()
    outside = root.parent / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    try:
        (root / "link").symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        print("tools: symlink case skipped (Windows account lacks symlink privilege)")
    else:
        assert "error" in json.loads(await tools.execute("read_file", {"path": "link"}))
    print("tools: ok")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check_tools(Path(directory) / "test_tools"))
