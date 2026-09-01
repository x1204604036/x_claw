# Independent RAG Subsystem Design

## Goal

Separate personal long-term Memory from knowledge-base RAG and deliver a usable,
local-first RAG path for indexing documents and retrieving citation-ready context.

## Boundary

Memory remains responsible for user identity, preferences, habits and confirmed
facts. Its candidate extraction, approval, session/shared scope, importance,
recency and usage lifecycle stay unchanged.

RAG is a new `x_claw.retrieval` subsystem. It owns knowledge documents, chunks,
embeddings, retrieval ranking and citations. It never reads or writes
`MemoryStore`, `memory_candidates`, `memories` or `memory_usage`.

Existing memories are not migrated into the knowledge base because their origin,
governance and ranking semantics are different.

## Architecture

```text
Knowledge API
    -> KnowledgeIndexer
       -> TextSplitter
       -> Embedder
       -> KnowledgeRepository

Agent -> knowledge_search Tool
          -> KnowledgeRetriever
             -> Query Embedder
             -> Hybrid Candidate Ranking
             -> Reranker
             -> ContextPacker
             -> RetrievalResult + Citations
```

The first integration is Agentic RAG: `knowledge_search` is an explicit Tool. RAG
is not injected into every prompt. This keeps ordinary conversations cheap and
makes retrieval decisions observable through the existing Tool event and logging
pipeline.

## Components

### Domain models

- `KnowledgeDocument`: stable document identity, title, source URI, content hash,
  metadata and lifecycle timestamps.
- `KnowledgeChunk`: document identity, ordinal, text and embedding version.
- `Citation`: public retrieval result with citation id, document/chunk provenance,
  title, source URI, snippet and component scores.
- `RetrievalResult`: query, packed context and ordered citations.

### Indexing

`KnowledgeIndexer.index_text()` validates the input, normalizes line endings,
splits text with configurable overlap, embeds every chunk and atomically replaces
the document plus chunks. The content hash provides idempotency for the same
source and content. Re-indexing a source replaces stale chunks.

The MVP accepts plain text or Markdown through the HTTP API. File/PDF loaders are
future adapters and do not belong in this change.

### Retrieval

`KnowledgeRetriever.search()` loads active chunks from `KnowledgeRepository`,
calculates keyword and feature-hash vector relevance, then reranks candidates with
an exact phrase/title signal. It limits duplicate chunks per document and packs
the final snippets within `max_context_chars`.

The deterministic local embedder is intentionally provider-independent and has
its own implementation in `retrieval`; RAG does not import Memory ranking helpers.
The interface allows a real embedding provider to replace it later.

### Persistence

SQLite receives independent tables:

- `knowledge_documents`
- `knowledge_chunks`
- `knowledge_queries`

Foreign keys and indexes connect chunks to documents and record retrieval usage.
No RAG table references a Memory table.

### Configuration

`RetrievalConfig` contains `enabled`, chunk size/overlap, result limit, context
character budget, embedding dimensions and keyword/vector weights. Validation
prevents invalid overlap and zero total ranking weight.

### Application integration

`bootstrap.py` constructs `KnowledgeRepository`, `KnowledgeIndexer` and
`KnowledgeRetriever`, then injects the retriever into `build_tool_registry()`.
`ApplicationServices` exposes the three services explicitly.

When retrieval is enabled, `knowledge_search` is registered and allowed for the
built-in assistant, researcher and reviewer Agents. Supervisor remains without
Tools.

### HTTP API

- `POST /v1/knowledge/documents` indexes text/Markdown.
- `GET /v1/knowledge/documents` lists active documents.
- `DELETE /v1/knowledge/documents/{document_id}` removes a document and chunks.
- `GET /v1/knowledge/search?q=...` returns packed context and citations.

Errors use 400 for invalid input and 404 for missing documents.

## Testing

- Database isolation test proves RAG has independent tables and no Memory writes.
- Indexing tests cover splitting, overlap, idempotent source replacement and delete.
- Retrieval tests cover keyword/vector ranking, source metadata and context budget.
- Tool tests prove citation-ready output and registry/Agent availability.
- API test covers index, list, search and delete.
- Existing Memory lifecycle and ranking tests remain unchanged and must pass.

## Non-goals

- PDF/Office/Web crawler ingestion.
- External vector databases.
- LLM query rewriting or answer generation inside RAG.
- Automatic RAG injection on every turn.
- Migrating or sharing Memory records with the knowledge base.

