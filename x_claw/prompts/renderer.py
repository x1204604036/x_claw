"""Load and render named Jinja2 prompt templates."""
from pathlib import Path
import re

from jinja2 import Environment, FileSystemLoader, PackageLoader, StrictUndefined, TemplateError


class PromptRenderer:
    def __init__(self, template_dir: Path | None = None):
        loader = FileSystemLoader(template_dir) if template_dir is not None else PackageLoader("x_claw.prompts", "templates")
        self.environment = Environment(loader=loader, undefined=StrictUndefined, autoescape=False, auto_reload=False)

    def render(self, name: str, **variables: object) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ValueError("Invalid prompt name")
        try:
            return self.environment.get_template(f"{name}.jinja2").render(**variables).strip()
        except TemplateError as exc:
            raise ValueError(f"Cannot render prompt {name}: {exc}") from exc


DEFAULT_RENDERER = PromptRenderer()
