"""File-backed Agent Skills rooted at TOOL_ROOT/skills; no database state."""
import asyncio
import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path

import yaml

from x_claw.tools.registry import ToolDefinition

logger = logging.getLogger(__name__)


class FileSkills:
    MAX_BYTES = 100_000

    def __init__(self, workspace: Path):
        self.root = (workspace / "skills").resolve()

    def _file(self, name, path="SKILL.md"):
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
            raise ValueError("Invalid skill name")
        directory = (self.root / name).resolve()
        target = (directory / path).resolve()
        if not directory.is_relative_to(self.root) or not target.is_relative_to(directory):
            raise ValueError("Skill path is outside its directory")
        if not target.is_file() or target.stat().st_size > self.MAX_BYTES:
            raise ValueError("Skill file missing or too large")
        return target

    def _parse(self, name):
        source = self._file(name)
        raw = source.read_text(encoding="utf-8-sig")
        match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)(.*)\Z", raw, re.S)
        if not match:
            raise ValueError("SKILL.md requires YAML frontmatter")
        metadata = yaml.safe_load(match[1])
        if not isinstance(metadata, dict) or metadata.get("name") != name:
            raise ValueError("Skill name must match its directory")
        description = metadata.get("description")
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
            raise ValueError("Skill description is required (max 1024 characters)")
        if not match[2].strip():
            raise ValueError("Skill instructions are empty")
        return {"id": name, "name": name, "description": description.strip(),
                "path": f"skills/{name}/SKILL.md",
                "version": hashlib.sha256(raw.encode()).hexdigest()[:12]}, match[2].strip()

    def _catalog(self):
        items = []
        if self.root.is_dir():
            for directory in sorted(self.root.iterdir()):
                if directory.is_dir():
                    try:
                        items.append(self._parse(directory.name)[0])
                    except (ValueError, OSError, yaml.YAMLError) as exc:
                        logger.warning("Skipping skill %s: %s", directory.name, exc)
        return items

    async def list(self):
        return await asyncio.to_thread(self._catalog)

    async def search(self, query, limit=None):
        # Disclose metadata for all skills; the model chooses what to activate.
        return await self.list()

    async def load(self, name):
        item, body = await asyncio.to_thread(self._parse, name)
        return {**item, "instructions": body}

    async def read_resource(self, name, path):
        await self.load(name)
        source = self._file(name, path)
        return {"skill": name, "path": path,
                "content": await asyncio.to_thread(source.read_text, encoding="utf-8")}

    def register_tools(self, tools):
        tools.register(ToolDefinition("load_skill", "读取技能 SKILL.md 完整指令；使用技能前先调用。", {
            "type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]
        }, self.load, read_only=True))
        tools.register(ToolDefinition("read_skill_resource", "按需读取技能目录内的参考文档；path 相对技能目录。", {
            "type": "object", "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
            "required": ["name", "path"]
        }, self.read_resource, read_only=True))


async def current_time():
    now = datetime.now().astimezone()
    return {"time": now.isoformat(timespec="seconds"), "timezone": str(now.tzinfo)}


def register_clock(tools):
    tools.register(ToolDefinition("current_time", "读取服务器当前时间，包含 UTC 偏移。", {
        "type": "object", "properties": {}
    }, current_time, read_only=True))
