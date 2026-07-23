from __future__ import annotations

import asyncio
import json
import socket
import urllib.error
import urllib.request
from typing import Any


from .errors import (
    ProviderAuthenticationError,
    ProviderConnectionError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)


async def post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _post_json_sync,
        url,
        payload,
        headers or {},
        timeout,
    )


def _post_json_sync(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", errors="replace")
        message = f"HTTP {exc.code}: {detail}"
        if exc.code in {401, 403}:
            raise ProviderAuthenticationError(
                message, status_code=exc.code
            ) from exc
        if exc.code == 429:
            raise ProviderRateLimitError(
                message, retryable=True, status_code=exc.code
            ) from exc
        if exc.code in {408, 504}:
            raise ProviderTimeoutError(
                message, retryable=True, status_code=exc.code
            ) from exc
        raise ProviderResponseError(
            message,
            retryable=exc.code >= 500,
            status_code=exc.code,
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise ProviderTimeoutError(
                f"模型服务请求超时: {exc.reason}", retryable=True
            ) from exc
        raise ProviderConnectionError(
            f"连接模型服务失败: {exc.reason}", retryable=True
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderTimeoutError(
            f"模型服务请求超时: {exc}", retryable=True
        ) from exc
