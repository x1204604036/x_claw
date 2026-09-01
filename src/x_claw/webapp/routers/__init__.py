"""HTTP routers grouped by business responsibility."""

from .catalog import build_catalog_router
from .chat import build_chat_router
from .records import build_records_router
from .knowledge import build_knowledge_router

__all__ = [
    "build_catalog_router",
    "build_chat_router",
    "build_knowledge_router",
    "build_records_router",
]
