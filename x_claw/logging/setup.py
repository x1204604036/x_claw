"""Application logging."""
import logging
from pathlib import Path


def setup_logging(path: Path, name: str = "x_claw") -> logging.Logger:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    handler = logging.FileHandler(path, encoding="utf-8")
    path.chmod(0o600)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def setup_request_flow_logging(path: Path) -> logging.Logger:
    """Configure the dedicated structured request lifecycle log."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("x_claw.request_flow")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    handler = logging.FileHandler(path, encoding="utf-8")
    path.chmod(0o600)
    handler.setFormatter(logging.Formatter("%(asctime)s %(filename)s:%(lineno)d %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


class ModelIOHandler(logging.Handler):
    """Send each model I/O record to its configured file."""

    def __init__(self) -> None:
        super().__init__()
        self._files: dict[Path, logging.FileHandler] = {}

    def emit(self, record: logging.LogRecord) -> None:
        path = Path(record.model_io_path).resolve()
        handler = self._files.get(path)
        if handler is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(path, encoding="utf-8")
            path.chmod(0o600)
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            self._files[path] = handler
        handler.emit(record)

    def close(self) -> None:
        for handler in self._files.values():
            handler.close()
        self._files.clear()
        super().close()

    def close_file(self, path: Path) -> None:
        """Release one registry's file while preserving other log destinations."""
        self.acquire()
        try:
            handler = self._files.pop(path.resolve(), None)
            if handler is not None:
                handler.close()
        finally:
            self.release()


def setup_model_io_logging() -> None:
    logger = logging.getLogger("x_claw.model_io")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(isinstance(handler, ModelIOHandler) for handler in logger.handlers):
        logger.addHandler(ModelIOHandler())


def close_model_io_logging(path: Path) -> None:
    for handler in logging.getLogger("x_claw.model_io").handlers:
        if isinstance(handler, ModelIOHandler):
            handler.close_file(path)
