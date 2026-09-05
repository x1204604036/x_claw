"""Compatibility entry point for the local Web application."""

from __future__ import annotations

import argparse
from pathlib import Path

from .webapp.app import create_app
from .webapp.utils.streaming import relay_stream, stream_channel as _stream_channel

__all__ = ["create_app", "run", "_relay_stream", "_stream_channel"]


async def _relay_stream(request, _services, request_id, task, channel, *, detach=None):
    """Compatibility adapter for the former infrastructure-parameter signature."""
    if _services is not None:
        runs = getattr(_services, "runs", None)
    else:
        from .storage.runtime import get_runtime as get_storage_runtime

        runs = get_storage_runtime().runs
    async for event in relay_stream(
        request,
        request_id,
        task,
        channel,
        runs=runs,
        detach=detach,
    ):
        yield event


def run() -> None:
    parser = argparse.ArgumentParser(description="启动 x_claw Web 服务")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    import uvicorn

    uvicorn.run(
        create_app(args.config),
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    run()
