"""Transactional imports and immutable source versions in the existing state DB."""
import hashlib
import json
import time
import uuid

from x_claw.context.builder import terms
from x_claw.memory.semantic import cosine


SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_bases (
 id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_documents (
 id TEXT PRIMARY KEY, base_id TEXT NOT NULL REFERENCES knowledge_bases(id),
 source_url TEXT NOT NULL, current_version TEXT, created_at REAL NOT NULL,
 UNIQUE(base_id, source_url)
);
CREATE TABLE IF NOT EXISTS knowledge_versions (
 id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
 title TEXT NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL,
 fetched_url TEXT NOT NULL, author TEXT NOT NULL, published_at TEXT NOT NULL,
 fetched_at REAL NOT NULL, parser_version TEXT NOT NULL,
 UNIQUE(document_id, content_hash)
);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
 version_id TEXT NOT NULL REFERENCES knowledge_versions(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL, section TEXT NOT NULL, content TEXT NOT NULL,
 start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL,
 vector TEXT, model_id TEXT, PRIMARY KEY(version_id, ordinal)
);
CREATE TABLE IF NOT EXISTS knowledge_imports (
 id TEXT PRIMARY KEY, base_id TEXT NOT NULL REFERENCES knowledge_bases(id),
 url TEXT NOT NULL, status TEXT NOT NULL, version_id TEXT, document_id TEXT,
 attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL DEFAULT 0,
 embedding_calls INTEGER NOT NULL DEFAULT 0, embedding_chars INTEGER NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '', warning TEXT NOT NULL DEFAULT '',
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_jobs ON knowledge_imports(status, available_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_versions ON knowledge_versions(document_id);
"""


class KnowledgeStore:
    def __init__(self, store, config):
        self.store, self.config = store, config

    async def initialize(self):
        def init(db):
            db.executescript(SCHEMA)
            db.execute('INSERT OR IGNORE INTO knowledge_bases VALUES (?,?,?)', ('default', '默认知识库', time.time()))
            # Safe read/parse/index work may restart; publication is transactional.
            db.execute("UPDATE knowledge_imports SET status='queued', available_at=0 WHERE status IN ('fetching','parsing','indexing')")
        await self.store._call(init)

    async def bases(self):
        return await self.store._call(lambda db: [dict(r) for r in db.execute('SELECT * FROM knowledge_bases ORDER BY created_at')])

    async def create_base(self, name):
        name = name.strip()
        if not 1 <= len(name) <= 100:
            raise ValueError('Knowledge base name must be 1..100 characters')
        def save(db):
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT COUNT(*) FROM knowledge_bases').fetchone()[0] >= 50:
                raise ValueError('Knowledge base limit reached')
            base = {'id': str(uuid.uuid4()), 'name': name, 'created_at': time.time()}
            db.execute('INSERT INTO knowledge_bases VALUES (:id,:name,:created_at)', base)
            return base
        return await self.store._call(save)

    async def enqueue(self, base_id, url):
        from x_claw.knowledge.fetch import normalize_url
        url = normalize_url(url)
        def save(db):
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM knowledge_bases WHERE id=?', (base_id,)).fetchone():
                raise ValueError('Knowledge base not found')
            existing = db.execute("SELECT * FROM knowledge_imports WHERE base_id=? AND url=? AND status IN ('queued','fetching','parsing','indexing')", (base_id, url)).fetchone()
            if existing:
                return dict(existing)
            if db.execute("SELECT COUNT(*) FROM knowledge_imports WHERE status IN ('queued','fetching','parsing','indexing')").fetchone()[0] >= self.config.max_pending:
                raise ValueError('Import queue is full; wait for pending jobs')
            now, job_id = time.time(), str(uuid.uuid4())
            db.execute('INSERT INTO knowledge_imports (id,base_id,url,status,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                       (job_id, base_id, url, 'queued', now, now))
            return dict(db.execute('SELECT * FROM knowledge_imports WHERE id=?', (job_id,)).fetchone())
        return await self.store._call(save)

    async def jobs(self):
        return await self.store._call(lambda db: [dict(r) for r in db.execute('SELECT * FROM knowledge_imports ORDER BY created_at DESC LIMIT 100')])

    async def record_embedding(self, job_id, characters):
        # Count attempts before sending: unknown provider outcomes still count.
        await self.store._call(lambda db: db.execute('UPDATE knowledge_imports SET embedding_calls=embedding_calls+1,embedding_chars=embedding_chars+? WHERE id=?',
                                                     (characters, job_id)))

    async def check_capacity(self, job, count):
        def check(db):
            doc = db.execute('SELECT id FROM knowledge_documents WHERE base_id=? AND source_url=?', (job['base_id'], job['url'])).fetchone()
            if doc is None and db.execute('SELECT COUNT(*) FROM knowledge_documents').fetchone()[0] >= self.config.max_documents:
                raise ValueError('Knowledge document limit reached')
            # Publication enforces the exact count transactionally. This preflight
            # prevents spending on embeddings when a new document cannot fit.
            if doc is None and db.execute('SELECT COUNT(*) FROM knowledge_chunks').fetchone()[0] + count > self.config.max_chunks:
                raise ValueError('Knowledge chunk limit reached')
        await self.store._call(check)

    async def job(self, job_id):
        def get(db):
            row = db.execute('SELECT * FROM knowledge_imports WHERE id=?', (job_id,)).fetchone()
            return dict(row) if row else None
        return await self.store._call(get)

    async def claim(self):
        def claim(db):
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM knowledge_imports WHERE status='queued' AND available_at<=? ORDER BY created_at LIMIT 1", (time.time(),)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE knowledge_imports SET status='fetching', attempts=attempts+1, updated_at=? WHERE id=?", (time.time(), row['id']))
            return dict(db.execute('SELECT * FROM knowledge_imports WHERE id=?', (row['id'],)).fetchone())
        return await self.store._call(claim)

    async def update_job(self, job_id, status, *, error='', warning='', retry_at=0):
        await self.store._call(lambda db: db.execute('UPDATE knowledge_imports SET status=?,error=?,warning=?,available_at=?,updated_at=? WHERE id=?',
            (status, error[:500], warning[:500], retry_at, time.time(), job_id)))

    async def retry(self, job_id):
        def reset(db):
            db.execute('BEGIN IMMEDIATE')
            count = db.execute("SELECT COUNT(*) FROM knowledge_imports WHERE status IN ('queued','fetching','parsing','indexing')").fetchone()[0]
            if count >= self.config.max_pending:
                raise ValueError('Import queue is full')
            changed = db.execute("UPDATE knowledge_imports SET status='queued',attempts=0,error='',available_at=0,updated_at=? WHERE id=? AND status='failed'", (time.time(), job_id)).rowcount
            if not changed:
                raise ValueError('Only failed import jobs can be retried')
        await self.store._call(reset)

    async def publish(self, job, page, parsed, chunks, *, warning=''):
        digest = hashlib.sha256(('parser-v1\n'+parsed.title+'\n'+parsed.content).encode()).hexdigest()
        def save(db):
            db.execute('BEGIN IMMEDIATE')
            doc = db.execute('SELECT * FROM knowledge_documents WHERE base_id=? AND source_url=?', (job['base_id'], job['url'])).fetchone()
            if doc is None:
                if db.execute('SELECT COUNT(*) FROM knowledge_documents').fetchone()[0] >= self.config.max_documents:
                    raise ValueError('Knowledge document limit reached')
                doc_id = str(uuid.uuid4())
                db.execute('INSERT INTO knowledge_documents VALUES (?,?,?,?,?)', (doc_id, job['base_id'], job['url'], None, time.time()))
            else:
                doc_id = doc['id']
            existing = db.execute('SELECT id FROM knowledge_versions WHERE document_id=? AND content_hash=?', (doc_id, digest)).fetchone()
            if existing:
                version_id, status = existing['id'], 'unchanged'
                # A later explicit re-import can fill previously missing vectors.
                for chunk in chunks:
                    if chunk.get('vector'):
                        db.execute('UPDATE knowledge_chunks SET vector=?,model_id=? WHERE version_id=? AND ordinal=?',
                                   (json.dumps(chunk['vector']), chunk['model_id'], version_id, chunk['ordinal']))
            else:
                count = db.execute('SELECT COUNT(*) FROM knowledge_chunks').fetchone()[0]
                if count + len(chunks) > self.config.max_chunks:
                    raise ValueError('Knowledge chunk limit reached; delete unused documents first')
                version_id, status = str(uuid.uuid4()), 'ready'
                db.execute('INSERT INTO knowledge_versions VALUES (?,?,?,?,?,?,?,?,?,?)',
                           (version_id, doc_id, parsed.title, parsed.content, digest, page.url, parsed.author,
                            parsed.published_at, time.time(), 'html-text-v1/char1600-overlap180'))
                db.executemany('INSERT INTO knowledge_chunks VALUES (?,?,?,?,?,?,?,?)', [
                    (version_id, c['ordinal'], c['section'], c['content'], c['start'], c['end'],
                     json.dumps(c['vector']) if c.get('vector') else None, c.get('model_id')) for c in chunks])
            db.execute('UPDATE knowledge_documents SET current_version=? WHERE id=?', (version_id, doc_id))
            db.execute('UPDATE knowledge_imports SET status=?,version_id=?,document_id=?,error=\'\',warning=?,updated_at=? WHERE id=?',
                       (status, version_id, doc_id, warning, time.time(), job['id']))
            return version_id
        return await self.store._call(save)

    async def documents(self, base_id='default'):
        return await self.store._call(lambda db: [dict(r) for r in db.execute('''SELECT d.*,v.title,v.fetched_at,v.author,v.published_at,
            (SELECT COUNT(*) FROM knowledge_versions WHERE document_id=d.id) AS versions
            FROM knowledge_documents d JOIN knowledge_versions v ON v.id=d.current_version
            WHERE d.base_id=? ORDER BY v.fetched_at DESC''', (base_id,))])

    async def read(self, document_id, version_id=None, ordinal=None):
        def get(db):
            row = db.execute('''SELECT v.*,d.base_id,d.source_url FROM knowledge_documents d JOIN knowledge_versions v
                ON v.document_id=d.id WHERE d.id=? AND v.id=COALESCE(?,d.current_version)''', (document_id, version_id)).fetchone()
            if row is None:
                return None
            result = dict(row)
            if ordinal is not None:
                chunk = db.execute('SELECT ordinal,section,content,start_offset,end_offset FROM knowledge_chunks WHERE version_id=? AND ordinal=?', (row['id'], ordinal)).fetchone()
                if chunk is None:
                    return None
                result.update(dict(chunk))
            result['url'] = f"/knowledge?document={document_id}&version={row['id']}"
            return result
        return await self.store._call(get)

    async def delete(self, document_id):
        def remove(db):
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT base_id,source_url FROM knowledge_documents WHERE id=?', (document_id,)).fetchone()
            if not row:
                return False
            if db.execute("SELECT 1 FROM knowledge_imports WHERE base_id=? AND url=? AND status IN ('queued','fetching','parsing','indexing')", (row['base_id'], row['source_url'])).fetchone():
                raise ValueError('Wait for the active import before deleting this document')
            db.execute('DELETE FROM knowledge_imports WHERE base_id=? AND url=?', (row['base_id'], row['source_url']))
            db.execute('DELETE FROM knowledge_documents WHERE id=?', (document_id,))
            return True
        return await self.store._call(remove)

    async def search(self, base_id, query, *, limit=5, vector=None, model_id=None, min_similarity=.45):
        if not query.strip() or len(query) > 2000 or not 1 <= limit <= 10:
            raise ValueError('Query must be 1..2000 characters and limit 1..10')
        def scan(db):
            return [dict(r) for r in db.execute('''SELECT c.*,d.id AS document_id,v.title,v.fetched_url,v.fetched_at
                FROM knowledge_documents d JOIN knowledge_versions v ON v.id=d.current_version
                JOIN knowledge_chunks c ON c.version_id=v.id WHERE d.base_id=?''', (base_id,))]
        rows = await self.store._call(scan)
        def rank():
            query_terms = terms(query)
            lexical, semantic = [], []
            for i, row in enumerate(rows):
                score = len(query_terms & terms(row['title']+' '+row['section']+' '+row['content'])) / max(1, len(query_terms))
                if score > 0:
                    lexical.append((score, i))
                if vector and row['model_id'] == model_id and row['vector']:
                    similarity = cosine(vector, json.loads(row['vector']))
                    if similarity >= min_similarity:
                        semantic.append((similarity, i))
            fused = {}
            for candidates in (lexical, semantic):
                for position, (_, i) in enumerate(sorted(candidates, reverse=True)[:30], 1):
                    fused[i] = fused.get(i, 0) + 1 / (60 + position)
            results = []
            for i in sorted(fused, key=fused.get, reverse=True)[:limit]:
                row = rows[i]
                results.append({k: row[k] for k in ('document_id', 'version_id', 'ordinal', 'section', 'title', 'content', 'fetched_url', 'fetched_at')} | {
                    'score': fused[i], 'url': f"/knowledge?document={row['document_id']}&version={row['version_id']}&chunk={row['ordinal']}"})
            return results
        # Full scanning is deliberately bounded by max_chunks, and off the event loop.
        import asyncio
        return await asyncio.to_thread(rank)
