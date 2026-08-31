"""Async Tavily Search and Extract API adapter."""

from __future__ import annotations

import os
import re
from typing import Any

import httpx

from ...config import WebConfig
from ..errors import (
    WebAuthenticationError,
    WebProviderError,
    WebRateLimitError,
    WebResponseError,
    WebTimeoutError,
)
from ..models import (
    WebExtractFailure,
    WebExtractResponse,
    WebExtractResult,
    WebSearchResponse,
    WebSearchResult,
)
from ..security import validate_public_http_url

_SECRET_PATTERN = re.compile(r"tvly-[A-Za-z0-9_-]+")


class TavilyClient:
    def __init__(
        self,
        config: WebConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.transport = transport

    async def search(
        self,
        query: str,
        *,
        search_depth: str | None = None,
        max_results: int | None = None,
        topic: str = "general",
        time_range: str | None = None,
        include_domains: tuple[str, ...] = (),
        exclude_domains: tuple[str, ...] = (),
    ) -> WebSearchResponse:
        payload: dict[str, Any] = {
            "query": query,
            "search_depth": search_depth or self.config.search_depth,
            "max_results": max_results or self.config.max_results,
            "topic": topic,
            "include_answer": False,
            "include_raw_content": False,
        }
        if time_range:
            payload["time_range"] = time_range
        if include_domains:
            payload["include_domains"] = list(include_domains)
        if exclude_domains:
            payload["exclude_domains"] = list(exclude_domains)
        data = await self._post("/search", payload)
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            raise WebResponseError("Tavily Search 响应缺少 results")
        results = tuple(self._search_result(item) for item in raw_results)
        return WebSearchResponse(
            query=str(data.get("query") or query),
            results=results,
            response_time=_optional_float(data.get("response_time")),
            request_id=_optional_string(data.get("request_id")),
        )

    async def extract(
        self,
        url: str,
        *,
        query: str | None = None,
        extract_depth: str = "basic",
    ) -> WebExtractResponse:
        safe_url = validate_public_http_url(url)
        payload: dict[str, Any] = {
            "urls": safe_url,
            "extract_depth": extract_depth,
            "format": "markdown",
            "include_images": False,
            "include_usage": True,
        }
        if query:
            payload["query"] = query
        data = await self._post("/extract", payload)
        raw_results = data.get("results")
        raw_failures = data.get("failed_results", [])
        if not isinstance(raw_results, list) or not isinstance(raw_failures, list):
            raise WebResponseError("Tavily Extract 响应格式无效")
        results = tuple(self._extract_result(item) for item in raw_results)
        failures = tuple(self._extract_failure(item) for item in raw_failures)
        return WebExtractResponse(
            results=results,
            failed_results=failures,
            response_time=_optional_float(data.get("response_time")),
            request_id=_optional_string(data.get("request_id")),
        )

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        api_key = os.getenv(self.config.api_key_env)
        if not api_key:
            raise WebAuthenticationError(
                f"缺少 Tavily API Key，请设置环境变量 {self.config.api_key_env}"
            )
        try:
            async with httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                timeout=self.config.timeout_seconds,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    path,
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
        except httpx.TimeoutException as exc:
            raise WebTimeoutError("Tavily 请求超时", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise WebProviderError("连接 Tavily 失败", retryable=True) from exc
        if response.status_code >= 400:
            self._raise_status(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise WebResponseError("Tavily 返回了非法 JSON") from exc
        if not isinstance(data, dict):
            raise WebResponseError("Tavily 响应必须是 JSON 对象")
        return data

    @staticmethod
    def _raise_status(response: httpx.Response) -> None:
        status = response.status_code
        detail = _safe_detail(response)
        if status in {401, 403}:
            raise WebAuthenticationError(
                f"Tavily 认证失败: {detail}",
                status_code=status,
            )
        if status == 429:
            raise WebRateLimitError(
                f"Tavily 请求频率受限: {detail}",
                status_code=status,
                retryable=True,
            )
        raise WebResponseError(
            f"Tavily 请求失败 HTTP {status}: {detail}",
            status_code=status,
            retryable=status >= 500,
        )

    @staticmethod
    def _search_result(value: Any) -> WebSearchResult:
        if not isinstance(value, dict):
            raise WebResponseError("Tavily Search result 必须是对象")
        return WebSearchResult(
            title=str(value.get("title") or ""),
            url=str(value.get("url") or ""),
            content=str(value.get("content") or ""),
            score=float(value.get("score") or 0.0),
            published_date=_optional_string(value.get("published_date")),
        )

    @staticmethod
    def _extract_result(value: Any) -> WebExtractResult:
        if not isinstance(value, dict):
            raise WebResponseError("Tavily Extract result 必须是对象")
        return WebExtractResult(
            url=str(value.get("url") or ""),
            raw_content=str(value.get("raw_content") or ""),
        )

    @staticmethod
    def _extract_failure(value: Any) -> WebExtractFailure:
        if not isinstance(value, dict):
            raise WebResponseError("Tavily Extract failure 必须是对象")
        return WebExtractFailure(
            url=str(value.get("url") or ""),
            error=str(value.get("error") or value.get("reason") or "提取失败"),
        )


def _safe_detail(response: httpx.Response) -> str:
    try:
        raw = response.json()
    except ValueError:
        detail = response.text
    else:
        detail = str(raw.get("detail", raw)) if isinstance(raw, dict) else str(raw)
    return _SECRET_PATTERN.sub("***REDACTED***", detail[:1000])


def _optional_string(value: Any) -> str | None:
    return str(value) if value not in {None, ""} else None


def _optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None
