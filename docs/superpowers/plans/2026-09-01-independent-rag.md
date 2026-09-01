# Independent RAG Subsystem Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver an independent local-first RAG subsystem with document indexing,
hybrid retrieval, citation packing, a `knowledge_search` Tool and HTTP management.

**Architecture:** `x_claw.retrieval` owns domain models, indexing, persistence and
query services. Bootstrap injects its retriever into the Tool factory; Memory keeps
its existing store, lifecycle and prompt injection with no shared tables or code.

**Tech Stack:** Python 3.12+, dataclasses, SQLite, FastAPI, unittest

**Spec:** `docs/superpowers/specs/2026-09-01-independent-rag-design.md`

## Global Constraints

- RAG must not import or write `MemoryStore` or any Memory table.
- Keep all embedding and ranking implementations provider-independent.
- Preserve all existing Memory behavior and API contracts.
- Use RED -> GREEN -> refactor for every behavior.

---

### Task 1: Configuration and domain contracts

**Files:**
- Create: `src/x_claw/retrieval/models.py`
- Create: `src/x_claw/retrieval/embedding.py`
- Create: `src/x_claw/retrieval/splitter.py`
- Modify: `src/x_claw/config.py`
- Test: `tests/test_retrieval.py`

**Produces:** `RetrievalConfig`, `KnowledgeDocument`, `KnowledgeChunk`, `Citation`,
`RetrievalResult`, `FeatureHashEmbedder`, `TextSplitter`.

- [x] Write failing tests for config validation, deterministic embeddings and
  overlapping chunks.
- [x] Run focused tests and verify expected failures.
- [x] Implement the minimal contracts and algorithms.
- [x] Run focused tests and verify GREEN.

### Task 2: Independent persistence and indexing

**Files:**
- Create: `src/x_claw/retrieval/repository.py`
- Create: `src/x_claw/retrieval/indexing.py`
- Modify: `src/x_claw/storage/database.py`
- Test: `tests/test_retrieval.py`

**Consumes:** Task 1 models, splitter and embedder.

**Produces:** `KnowledgeRepository` and `KnowledgeIndexer.index_text()`.

- [x] Write failing tests for independent tables, indexing, source replacement,
  idempotent content and deletion.
- [x] Run tests and verify failures are caused by missing persistence behavior.
- [x] Add knowledge tables and implement repository/indexer transactions.
- [x] Run focused retrieval and Memory migration tests.

### Task 3: Hybrid retrieval, reranking and context packing

**Files:**
- Create: `src/x_claw/retrieval/query.py`
- Create: `src/x_claw/retrieval/__init__.py`
- Test: `tests/test_retrieval.py`

**Consumes:** `KnowledgeRepository`, `FeatureHashEmbedder`, domain models and
`RetrievalConfig`.

**Produces:** `KnowledgeRetriever.search(query, limit=None) -> RetrievalResult`.

- [x] Write failing ranking, citation provenance, document-diversity and context
  budget tests.
- [x] Verify RED.
- [x] Implement keyword/vector candidate ranking, reranking and packing.
- [x] Verify focused tests are GREEN.

### Task 4: Agent Tool and explicit composition

**Files:**
- Create: `src/x_claw/tools/builtin/knowledge.py`
- Modify: `src/x_claw/tools/builtin/__init__.py`
- Modify: `src/x_claw/tools/factory.py`
- Modify: `src/x_claw/tools/__init__.py`
- Modify: `src/x_claw/bootstrap.py`
- Modify: `src/x_claw/config.py`
- Modify: `config.example.toml`
- Test: `tests/test_retrieval.py`
- Test: `tests/test_config.py`

**Produces:** registered `KnowledgeSearchTool` and explicit RAG services in
`ApplicationServices`.

- [x] Write failing tests for Tool schema, citation output, registry availability
  and built-in Agent allowlists.
- [x] Verify RED.
- [x] Implement Tool registration and Composition Root injection.
- [x] Run Tool, config, bootstrap and Agent isolation tests.

### Task 5: Knowledge HTTP API

**Files:**
- Create: `src/x_claw/webapp/routers/knowledge.py`
- Modify: `src/x_claw/webapp/routers/__init__.py`
- Modify: `src/x_claw/webapp/app.py`
- Modify: `src/x_claw/webapp/schemas.py`
- Test: `tests/test_api.py`

**Consumes:** `KnowledgeRepository`, `KnowledgeIndexer`, `KnowledgeRetriever`.

**Produces:** document index/list/delete and search endpoints.

- [x] Write an API lifecycle test and verify RED.
- [x] Implement request schema and knowledge router.
- [x] Verify API and architecture tests are GREEN.

### Task 6: Documentation and final verification

**Files:**
- Modify: `README.md`
- Modify: `docs/codebase-guide.md`
- Modify: `docs/architecture-review-2026-08-31.md`
- Modify: this plan

- [x] Document Memory/RAG responsibilities, schemas, data flow, Tool and API use.
- [x] Run retrieval, Memory, Tool, API and architecture test groups.
- [x] Run the full suite, `compileall`, `git diff --check` and status checks.
- [x] Commit, merge to main, run post-merge full verification and clean the worktree.
