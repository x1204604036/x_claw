"""HTTP middleware shared by all routers."""

from __future__ import annotations

import time
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..observability import system_logger


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id
        started_at = time.monotonic()
        system_logger.info(
            "http.request.received",
            {"method": request.method, "path": request.url.path},
            source="web",
            request_id=request_id,
        )
        try:
            response = await call_next(request)
        except Exception as exc:
            system_logger.info(
                "http.request.failed",
                {
                    "method": request.method,
                    "path": request.url.path,
                    "error": type(exc).__name__,
                    "duration_ms": round((time.monotonic() - started_at) * 1000, 3),
                },
                source="web",
                request_id=request_id,
            )
            raise
        else:
            response.headers["X-Request-ID"] = request_id
            system_logger.info(
                "http.request.completed",
                {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": round((time.monotonic() - started_at) * 1000, 3),
                },
                source="web",
                request_id=request_id,
            )
            return response
