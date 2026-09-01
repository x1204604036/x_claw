"""Shared knowledge retrieval instances for the running process."""

from dataclasses import dataclass

from ..runtime import LazyProxy, RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from ..storage.runtime import get_runtime as get_storage_runtime
from .embedding import FeatureHashEmbedder
from .indexing import KnowledgeIndexer
from .query import KnowledgeRetriever
from .repository import KnowledgeRepository
from .splitter import TextSplitter


@dataclass(frozen=True, slots=True)
class RetrievalRuntime:
    knowledge_repository: KnowledgeRepository
    knowledge_indexer: KnowledgeIndexer
    knowledge_retriever: KnowledgeRetriever


def _build(settings: RuntimeSettings) -> RetrievalRuntime:
    config = get_config()
    repository = KnowledgeRepository(get_storage_runtime().database)
    embedder = FeatureHashEmbedder(config.retrieval.embedding_dimensions)
    indexer = KnowledgeIndexer(
        repository,
        TextSplitter(config.retrieval.chunk_size, config.retrieval.chunk_overlap),
        embedder,
    )
    return RetrievalRuntime(
        repository,
        indexer,
        KnowledgeRetriever(repository, embedder, config.retrieval),
    )


def get_runtime() -> RetrievalRuntime:
    return resolve_domain("retrieval", _build)


knowledge_repository = LazyProxy(
    "knowledge_repository", lambda: get_runtime().knowledge_repository
)
knowledge_indexer = LazyProxy(
    "knowledge_indexer", lambda: get_runtime().knowledge_indexer
)
knowledge_retriever = LazyProxy(
    "knowledge_retriever", lambda: get_runtime().knowledge_retriever
)

