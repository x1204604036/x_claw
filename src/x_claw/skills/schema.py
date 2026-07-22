from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    name: str
    description: str
    version: str
    required_tools: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillDescriptor:
    metadata: SkillMetadata
    path: Path
    root: Path


@dataclass(frozen=True, slots=True)
class SkillContent:
    descriptor: SkillDescriptor
    instructions: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class SkillIssue:
    path: Path
    message: str

