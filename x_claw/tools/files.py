"""File tools restricted to one configured directory."""
from pathlib import Path
from typing import Any
import asyncio
import os
import tempfile

from x_claw.tools.registry import ToolDefinition, ToolRegistry, ToolRejected


class FileOperations:
    MAX_READ_BYTES = 100_000
    MAX_WRITE_BYTES = 100_000

    def __init__(self, root: Path, *, protected_paths=()):
        self.root = root.resolve()
        self.protected_paths = tuple(Path(path).resolve() for path in protected_paths)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, value: str) -> Path:
        if not value or Path(value).is_absolute():
            raise ToolRejected("path must be a relative path")
        candidate = (self.root / value).resolve()
        if not candidate.is_relative_to(self.root):
            raise ToolRejected("path is outside TOOL_ROOT")
        if any(candidate.is_relative_to(path) for path in self.protected_paths):
            raise ToolRejected('path is protected; use the profile management interface')
        return candidate

    async def list_files(self, path: str) -> dict[str, Any]:
        directory = self._path(path)
        if not directory.is_dir():
            raise ValueError("directory does not exist")
        files = await asyncio.to_thread(lambda: sorted(p.name + ("/" if p.is_dir() else "") for p in directory.iterdir()))
        return {"files": files}

    async def read_file(self, path: str) -> dict[str, Any]:
        source = self._path(path)
        if not source.is_file() or source.stat().st_size > self.MAX_READ_BYTES:
            raise ValueError("file does not exist or exceeds read limit")
        return {"content": await asyncio.to_thread(source.read_text, encoding="utf-8")}

    async def write_file(self, path: str, content: str) -> dict[str, Any]:
        target = self._path(path)
        if len(content.encode("utf-8")) > self.MAX_WRITE_BYTES:
            raise ToolRejected("content must be text within write limit")

        def write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix='.xclaw-', dir=target.parent)
            try:
                with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)

        task = asyncio.create_task(asyncio.to_thread(write))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        return {"path": str(target.relative_to(self.root)), "bytes": len(content.encode("utf-8"))}


def register_file_tools(registry: ToolRegistry, root: Path, *, protected_paths=()) -> None:
    files = FileOperations(root, protected_paths=protected_paths)
    definitions = [
        ToolDefinition("list_files", "列出相对目录下的文件", {
            "type": "object", "properties": {"path": {"type": "string", "description": "相对目录；使用 . 表示根目录"}},
            "required": ["path"],
        }, files.list_files, read_only=True),
        ToolDefinition("read_file", "读取 UTF-8 文本文件", {
            "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
        }, files.read_file, read_only=True),
        ToolDefinition("write_file", "写入 UTF-8 文本文件，并覆盖已有内容", {
            "type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        }, files.write_file),
    ]
    for definition in definitions:
        registry.register(definition)


class FileTools(ToolRegistry):
    """Compatibility constructor for callers that only need file tools."""

    def __init__(self, root: Path, *, protected_paths=()):
        super().__init__()
        register_file_tools(self, root, protected_paths=protected_paths)
