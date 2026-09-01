"""Request models used by the HTTP routers."""

from typing import Any

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    agent: str | None = None
    provider: str | None = None
    model: str | None = None


class MultiRunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    supervisor: str = "supervisor"
    workers: list[str] | None = None
    provider: str | None = None
    model: str | None = None


class SessionUpdateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class InboxMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10_000)


class CancelRequest(BaseModel):
    reason: str = Field(default="user_cancelled", min_length=1, max_length=500)


class SessionForkRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    up_to_message_id: int | None = Field(default=None, ge=1)


class KnowledgeDocumentRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    source_uri: str = Field(min_length=1, max_length=4096)
    content: str = Field(min_length=1, max_length=2_000_000)
    metadata: dict[str, Any] = Field(default_factory=dict)
