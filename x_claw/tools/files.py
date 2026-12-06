"""File tools restricted to one configured directory."""
from pathlib import Path
from typing import Any
import asyncio
import json


class FileTools:
    MAX_READ_BYTES = 100_000
    MAX_WRITE_BYTES = 100_000

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, value: str) -> Path:
        if not value or Path(value).is_absolute():
            raise ValueError("path must be a relative path")
        candidate = (self.root / value).resolve()
        if not candidate.is_relative_to(self.root):
            raise ValueError("path is outside TOOL_ROOT")
        return candidate

    @property
    def schemas(self) -> list[dict[str, Any]]:
        definitions = [
            ("list_files", "List files below a relative directory", {"path": {"type": "string", "description": "Relative directory; use . for root"}}, ["path"]),
            ("read_file", "Read a UTF-8 text file", {"path": {"type": "string"}}, ["path"]),
            ("write_file", "Write a UTF-8 text file, replacing existing content", {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        ]
        return [{"type": "function", "function": {"name": name, "description": description, "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}} for name, description, properties, required in definitions]

    async def execute(self, name: str, arguments: str | dict[str, Any]) -> str:
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
            path = self._path(args["path"])
            if name == "list_files":
                if not path.is_dir():
                    raise ValueError("directory does not exist")
                result = await asyncio.to_thread(lambda: sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir()))
                return json.dumps({"files": result}, ensure_ascii=False)
            if name == "read_file":
                if not path.is_file() or path.stat().st_size > self.MAX_READ_BYTES:
                    raise ValueError("file does not exist or exceeds read limit")
                content = await asyncio.to_thread(path.read_text, encoding="utf-8")
                return json.dumps({"content": content}, ensure_ascii=False)
            if name == "write_file":
                content = args["content"]
                if not isinstance(content, str) or len(content.encode("utf-8")) > self.MAX_WRITE_BYTES:
                    raise ValueError("content must be text within write limit")
                def write() -> None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content, encoding="utf-8")
                await asyncio.to_thread(write)
                return json.dumps({"path": str(path.relative_to(self.root)), "bytes": len(content.encode("utf-8"))})
            raise ValueError(f"unknown tool: {name}")
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
