from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(record.event_data, ensure_ascii=False, default=str)


class JsonlLogger:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._logger = logging.getLogger(f"x_claw.jsonl.{path.resolve()}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        if not self._logger.handlers:
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(_JsonFormatter())
            self._logger.addHandler(handler)

    def write(self, event: dict[str, Any]) -> None:
        self._logger.info("event", extra={"event_data": event})

