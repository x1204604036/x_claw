"""Normalized Tavily results returned to x_claw web tools."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WebSearchResult:
    title: str
    url: str
    content: str
    score: float
    published_date: str | None = None


@dataclass(frozen=True, slots=True)
class WebSearchResponse:
    query: str
    results: tuple[WebSearchResult, ...]
    response_time: float | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class WebExtractResult:
    url: str
    raw_content: str


@dataclass(frozen=True, slots=True)
class WebExtractFailure:
    url: str
    error: str


@dataclass(frozen=True, slots=True)
class WebExtractResponse:
    results: tuple[WebExtractResult, ...]
    failed_results: tuple[WebExtractFailure, ...]
    response_time: float | None = None
    request_id: str | None = None
