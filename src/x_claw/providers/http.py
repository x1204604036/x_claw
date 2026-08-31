from __future__ import annotations

import asyncio
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator
from typing import Any

import httpx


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


async def stream_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> AsyncIterator[dict[str, Any]]:
    """Read OpenAI SSE or Ollama NDJSON without buffering the response."""
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            trust_env=not _is_local_url(url),
        ) as client:
            async with client.stream(
                "POST",
                url,
                json=payload,
                headers=request_headers,
            ) as response:
                await _raise_for_stream_status(response)
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith("data:"):
                        line = line[5:].strip()
                    if line == "[DONE]":
                        break
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ProviderResponseError(
                            f"模型流返回了非法 JSON: {line[:200]}"
                        ) from exc
                    if isinstance(item, dict):
                        yield item
    except httpx.ConnectTimeout as exc:
        raise ProviderTimeoutError(
            f"连接模型服务超时: {exc}", retryable=True
        ) from exc
    except httpx.ReadTimeout as exc:
        raise ProviderTimeoutError(
            f"读取模型流超时: {exc}", retryable=True
        ) from exc
    except httpx.WriteTimeout as exc:
        raise ProviderTimeoutError(
            f"发送模型请求超时: {exc}", retryable=True
        ) from exc
    except httpx.PoolTimeout as exc:
        raise ProviderTimeoutError(
            f"等待模型连接池超时: {exc}", retryable=True
        ) from exc
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError(
            f"模型服务请求超时: {exc}", retryable=True
        ) from exc
    except httpx.ConnectError as exc:
        raise ProviderConnectionError(
            f"连接模型服务失败: {exc}", retryable=True
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderConnectionError(
            f"读取模型流失败: {exc}", retryable=True
        ) from exc


async def _raise_for_stream_status(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    detail = (await response.aread())[:2048].decode("utf-8", errors="replace")
    message = f"HTTP {response.status_code}: {detail}"
    if response.status_code in {401, 403}:
        raise ProviderAuthenticationError(message, status_code=response.status_code)
    if response.status_code == 429:
        raise ProviderRateLimitError(
            message, retryable=True, status_code=response.status_code
        )
    if response.status_code in {408, 504}:
        raise ProviderTimeoutError(
            message, retryable=True, status_code=response.status_code
        )
    raise ProviderResponseError(
        message,
        retryable=response.status_code >= 500,
        status_code=response.status_code,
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
        opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if _is_local_url(url)
            else urllib.request.build_opener()
        )
        with opener.open(request, timeout=timeout) as response:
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


def _is_local_url(url: str) -> bool:
    hostname = (urllib.parse.urlsplit(url).hostname or "").lower()
    return hostname in {"localhost", "127.0.0.1", "::1"}
