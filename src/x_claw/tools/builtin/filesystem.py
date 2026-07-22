from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

from ..context import ToolContext

_IGNORED_DIRECTORIES = {".git", ".venv", "__pycache__", "node_modules"}


class WorkspacePathError(PermissionError):
    pass


class ListFilesTool:
    name = "list_files"
    description = "列出 Tool Workspace 内的文件和目录。"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "recursive": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> Any:
        target = resolve_workspace_path(context.workspace, arguments.get("path", "."))
        if not target.is_dir():
            raise NotADirectoryError(f"不是目录: {arguments.get('path', '.')}")
        recursive = arguments.get("recursive", False)
        limit = min(arguments.get("limit", 100), context.max_search_results, 500)
        paths = target.rglob("*") if recursive else target.iterdir()
        items = []
        for path in paths:
            if any(part in _IGNORED_DIRECTORIES for part in path.relative_to(target).parts):
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(context.workspace.resolve()):
                continue
            stat = resolved.stat()
            items.append(
                {
                    "path": _relative(context.workspace, resolved),
                    "type": "directory" if resolved.is_dir() else "file",
                    "size": stat.st_size,
                }
            )
            if len(items) >= limit:
                break
        return {"path": _relative(context.workspace, target), "items": items, "limit": limit}


class ReadFileTool:
    name = "read_file"
    description = "读取 Tool Workspace 内的 UTF-8 文本文件。"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> Any:
        target = resolve_workspace_path(context.workspace, arguments["path"])
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {arguments['path']}")
        with target.open("rb") as stream:
            raw = stream.read(context.max_file_read_bytes + 1)
        truncated_by_bytes = len(raw) > context.max_file_read_bytes
        raw = raw[: context.max_file_read_bytes]
        if b"\x00" in raw:
            raise ValueError("read_file 不支持二进制文件")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("read_file 当前只支持 UTF-8 文本") from exc
        lines = text.splitlines()
        start = arguments.get("start_line", 1)
        end = arguments.get("end_line", len(lines))
        if end < start:
            raise ValueError("end_line 不能小于 start_line")
        selected = lines[start - 1 : end]
        return {
            "path": _relative(context.workspace, target),
            "start_line": start,
            "end_line": min(end, len(lines)),
            "content": "\n".join(selected),
            "truncated_by_bytes": truncated_by_bytes,
        }


class FileInfoTool:
    name = "file_info"
    description = "查看 Tool Workspace 内文件或目录的元数据。"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> Any:
        target = resolve_workspace_path(context.workspace, arguments["path"])
        if not target.exists():
            raise FileNotFoundError(f"路径不存在: {arguments['path']}")
        stat = target.stat()
        return {
            "path": _relative(context.workspace, target),
            "type": "directory" if target.is_dir() else "file",
            "size": stat.st_size,
            "modified_ns": stat.st_mtime_ns,
        }


class SearchTextTool:
    name = "search_text"
    description = "在 Tool Workspace 的 UTF-8 文本文件中搜索字面文本。"
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 500},
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "case_sensitive": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> Any:
        target = resolve_workspace_path(context.workspace, arguments.get("path", "."))
        query = arguments["query"]
        case_sensitive = arguments.get("case_sensitive", False)
        needle = query if case_sensitive else query.lower()
        limit = min(arguments.get("limit", 50), context.max_search_results, 500)
        results = []
        for file_path in _text_files(target, context.workspace):
            try:
                with file_path.open("rb") as stream:
                    raw = stream.read(context.max_file_read_bytes)
                if b"\x00" in raw:
                    continue
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for line_number, line in enumerate(text.splitlines(), start=1):
                haystack = line if case_sensitive else line.lower()
                if needle not in haystack:
                    continue
                results.append(
                    {
                        "path": _relative(context.workspace, file_path),
                        "line": line_number,
                        "text": line[:500],
                    }
                )
                if len(results) >= limit:
                    return {"query": query, "results": results, "limit": limit}
        return {"query": query, "results": results, "limit": limit}


class WriteFileTool:
    name = "write_file"
    description = "在 Tool Workspace 内写入 UTF-8 文本；默认需要人工审批。"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "content": {"type": "string", "maxLength": 1048576},
            "overwrite": {"type": "boolean"},
            "create_parents": {"type": "boolean"},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> Any:
        target = resolve_workspace_path(context.workspace, arguments["path"])
        content = arguments["content"]
        encoded = content.encode("utf-8")
        if len(encoded) > context.max_file_read_bytes:
            raise ValueError("写入内容超过 max_file_read_bytes 限制")
        target_existed = target.exists()
        overwrite = arguments.get("overwrite", False)
        if target_existed and not overwrite:
            raise FileExistsError("目标已存在；必须显式设置 overwrite=true")
        parent = target.parent
        if not parent.exists():
            if not arguments.get("create_parents", False):
                raise FileNotFoundError("父目录不存在；必须显式设置 create_parents=true")
            parent.mkdir(parents=True, exist_ok=True)
            # 创建后重新校验，防止符号链接父目录逃逸。
            target = resolve_workspace_path(context.workspace, arguments["path"])
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".x_claw_",
            delete=False,
        ) as stream:
            stream.write(content)
            temp_path = Path(stream.name)
        try:
            if overwrite:
                os.replace(temp_path, target)
            else:
                os.link(temp_path, target)
                temp_path.unlink()
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return {
            "path": _relative(context.workspace, target),
            "bytes_written": len(encoded),
            "overwritten": target_existed,
        }


def resolve_workspace_path(workspace: Path, requested: str) -> Path:
    root = workspace.expanduser().resolve()
    candidate = Path(requested).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise WorkspacePathError(f"路径越过 Tool Workspace: {requested}")
    return resolved


def _relative(workspace: Path, path: Path) -> str:
    relative = path.resolve().relative_to(workspace.resolve())
    return "." if not relative.parts else relative.as_posix()


def _text_files(target: Path, workspace: Path) -> Iterable[Path]:
    if target.is_file():
        yield target
        return
    if not target.is_dir():
        raise FileNotFoundError(f"搜索路径不存在: {target}")
    for directory, dirs, files in os.walk(target):
        dirs[:] = [name for name in dirs if name not in _IGNORED_DIRECTORIES]
        base = Path(directory)
        for name in files:
            path = (base / name).resolve()
            if path.is_relative_to(workspace.resolve()):
                yield path
