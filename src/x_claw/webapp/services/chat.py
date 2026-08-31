"""Compatibility exports; conversation orchestration now lives in application."""

from ...application import ConversationService

ChatService = ConversationService

__all__ = ["ChatService", "ConversationService"]
