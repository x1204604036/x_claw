"""Snapshot experiment inputs without retaining credentials."""
import hashlib
import json
import subprocess
import uuid
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def snapshot_prompts(destination: Path, override: Path | None = None) -> dict:
    defaults = files("x_claw.prompts").joinpath("templates")
    templates = {entry.name: entry.read_text(encoding="utf-8") for entry in defaults.iterdir()
                 if entry.name.endswith(".jinja2")}
    if override is not None:
        if not override.is_dir():
            raise ValueError(f"prompt directory does not exist: {override}")
        for entry in override.glob("*.jinja2"):
            if entry.name not in templates:
                raise ValueError(f"unknown prompt template: {entry.name}")
            templates[entry.name] = entry.read_text(encoding="utf-8")
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in templates.items():
        (destination / name).write_text(content, encoding="utf-8")
    return {"sha256": digest(templates), "files": {name: digest(text) for name, text in sorted(templates.items())}}


def make_manifest(cases, settings, model, mode, repeat, prompts) -> dict:
    def git(*args):
        try:
            result = subprocess.run(["git", *args], cwd=Path(__file__).resolve().parent.parent,
                                    capture_output=True, text=True, encoding="utf-8", timeout=5)
            return result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None
    selected = model or settings.default_model
    config = settings.models[selected]
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"experiment_id": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8],
            "mode": mode, "repeat": repeat, "prompts": prompts,
            "dataset_sha256": digest(cases), "code": {"commit": git("rev-parse", "HEAD"),
            "dirty": bool(status) if status is not None else None, "diff_sha256": digest(git("diff", "HEAD"))},
            "model": {"name": selected, "model": config.model,
                      "context_window_tokens": config.context_window_tokens, "max_output_tokens": config.max_output_tokens,
                      "sampling": "provider defaults", "revision": "unknown"},
            "execution": {"concurrency": 1, "max_steps": settings.max_steps,
                          "agent_timeout_seconds": settings.agent_timeout_seconds,
                          "request_timeout_seconds": settings.request_timeout_seconds,
                          "memory_extract_timeout_seconds": settings.memory_extract_timeout_seconds}}


def write_artifacts(directory: Path, report: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    def write(name, value):
        (directory / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write("manifest.json", report["experiment"])
    write("summary.json", report)
    with (directory / "results.jsonl").open("w", encoding="utf-8") as stream:
        for result in report["cases"]:
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
