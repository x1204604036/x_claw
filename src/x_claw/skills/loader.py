from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .schema import SkillContent, SkillDescriptor, SkillMetadata


class SkillValidationError(ValueError):
    pass


class SkillLoader:
    max_file_bytes = 128 * 1024
    max_header_lines = 100

    def load_metadata(self, skill_file: Path, root: Path) -> SkillDescriptor:
        root = root.resolve()
        resolved = skill_file.resolve()
        if not resolved.is_relative_to(root):
            raise SkillValidationError("Skill 文件越过配置的根目录")
        if resolved.name != "SKILL.md":
            raise SkillValidationError("Skill 入口文件必须命名为 SKILL.md")
        if resolved.stat().st_size > self.max_file_bytes:
            raise SkillValidationError("SKILL.md 超过 128 KiB 限制")
        header, _instructions = self._read_parts(resolved, metadata_only=True)
        metadata = self._metadata_from(header)
        if resolved.parent.name != metadata.name:
            raise SkillValidationError(
                f"目录名 {resolved.parent.name!r} 必须与 Skill name {metadata.name!r} 一致"
            )
        return SkillDescriptor(metadata=metadata, path=resolved, root=root)

    def load_content(self, descriptor: SkillDescriptor) -> SkillContent:
        resolved = descriptor.path.resolve()
        if not resolved.is_relative_to(descriptor.root.resolve()):
            raise SkillValidationError("Skill 文件越过配置的根目录")
        raw = resolved.read_bytes()
        if len(raw) > self.max_file_bytes:
            raise SkillValidationError("SKILL.md 超过 128 KiB 限制")
        text = raw.decode("utf-8")
        header, instructions = self._split_text(text)
        current_metadata = self._metadata_from(header)
        if current_metadata != descriptor.metadata:
            raise SkillValidationError("Skill 元数据在发现后发生变化，请重新扫描")
        if not instructions.strip():
            raise SkillValidationError("Skill 指令正文不能为空")
        return SkillContent(
            descriptor=descriptor,
            instructions=instructions.strip(),
            content_hash=hashlib.sha256(raw).hexdigest(),
        )

    def _read_parts(
        self,
        path: Path,
        *,
        metadata_only: bool,
    ) -> tuple[dict[str, Any], str]:
        with path.open("r", encoding="utf-8") as stream:
            first = stream.readline()
            if first.strip() != "---":
                raise SkillValidationError("SKILL.md 必须以 Front Matter '---' 开始")
            header_lines = []
            for index, line in enumerate(stream, start=1):
                if line.strip() == "---":
                    return _parse_header(header_lines), "" if metadata_only else stream.read()
                if index > self.max_header_lines:
                    raise SkillValidationError("Front Matter 超过 100 行或缺少结束标记")
                header_lines.append(line)
        raise SkillValidationError("Front Matter 缺少结束标记 '---'")

    def _split_text(self, text: str) -> tuple[dict[str, Any], str]:
        lines = text.splitlines(keepends=True)
        if not lines or lines[0].strip() != "---":
            raise SkillValidationError("SKILL.md 必须以 Front Matter '---' 开始")
        for index, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                return _parse_header(lines[1:index]), "".join(lines[index + 1 :])
        raise SkillValidationError("Front Matter 缺少结束标记 '---'")

    def _metadata_from(self, header: dict[str, Any]) -> SkillMetadata:
        name = header.get("name")
        description = header.get("description")
        version = header.get("version")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name):
            raise SkillValidationError("name 必须是 1～64 位小写字母、数字、- 或 _")
        if not isinstance(description, str) or not description.strip():
            raise SkillValidationError("description 必须是非空字符串")
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise SkillValidationError("version 必须使用 x.y.z 格式")
        required_tools = _string_list(header.get("required_tools", []), "required_tools")
        keywords = _string_list(header.get("keywords", []), "keywords")
        return SkillMetadata(
            name=name,
            description=description.strip(),
            version=version,
            required_tools=required_tools,
            keywords=keywords,
        )


def _parse_header(lines: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    active_list: str | None = None
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("-"):
            if active_list is None:
                raise SkillValidationError("Front Matter 列表项缺少字段名")
            result[active_list].append(_scalar(stripped[1:].strip()))
            continue
        if ":" not in stripped:
            raise SkillValidationError(f"无法解析 Front Matter 行: {stripped}")
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", key):
            raise SkillValidationError(f"非法 Front Matter 字段名: {key}")
        if not value:
            result[key] = []
            active_list = key
        elif value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            result[key] = [] if not inner else [_scalar(item.strip()) for item in inner.split(",")]
            active_list = None
        else:
            result[key] = _scalar(value)
            active_list = None
    return result


def _scalar(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def _string_list(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise SkillValidationError(f"{field} 必须是字符串列表")
    return tuple(item.strip() for item in value)
