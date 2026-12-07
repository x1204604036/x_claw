"""Load named prompt templates and substitute explicit variables."""
from importlib.resources import files
from pathlib import Path
import re
from string import Template


class PromptRenderer:
    def __init__(self, template_dir: Path | None = None):
        self.template_dir = template_dir or files("x_claw.prompts").joinpath("templates")
        self._cache: dict[str, Template] = {}

    def render(self, name: str, **variables: object) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ValueError("Invalid prompt name")
        template = self._cache.get(name)
        if template is None:
            source = self.template_dir.joinpath(f"{name}.txt").read_text(encoding="utf-8")
            template = self._cache[name] = Template(source.strip())
        try:
            return template.substitute({key: str(value) for key, value in variables.items()})
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Cannot render prompt {name}: {exc}") from exc


DEFAULT_RENDERER = PromptRenderer()
