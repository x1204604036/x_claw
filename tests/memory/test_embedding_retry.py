"""One bad embedding must not starve later memories, including after restart."""
import asyncio
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.semantic import SemanticMemory


async def check_embedding_retry():
    with tempfile.TemporaryDirectory() as directory:
        store = LongTermMemoryStore(Path(directory)/'db')
        await store.initialize()
        bad = await store.upsert('local', 'fact', 'bad', 'bad content')
        good = await store.upsert('local', 'fact', 'good', 'good content')
        class Embedder:
            config = SimpleNamespace(base_url='http://test', model='test')
            async def embed(self, text):
                if text.startswith('bad'):
                    raise ValueError('bad record')
                return [1.0, 0.0]
        semantic = SemanticMemory(store, Embedder())
        assert await semantic.index_once()
        semantic = SemanticMemory(store, Embedder())
        assert await semantic.index_once()
        assert [row['id'] for row in await store.indexed_vectors('local', semantic.model_id)] == [good['id']]
        assert not await semantic.index_once()
        now = time.time()
        with patch('x_claw.memory.long_term.time.time', return_value=now+11):
            assert (await store.next_unindexed(semantic.model_id))['id'] == bad['id']
            assert await semantic.index_once()
        with patch('x_claw.memory.long_term.time.time', return_value=now+22):
            assert await store.next_unindexed(semantic.model_id) is None
        with patch('x_claw.memory.long_term.time.time', return_value=now+32):
            assert (await store.next_unindexed(semantic.model_id))['id'] == bad['id']
        assert await store.next_unindexed('another-model') is not None
        await store.update('local', bad['id'], 'fixed')
        # Changing the version bypasses the old failure's cooldown.
        semantic.embedder.embed = AsyncMock(return_value=[1.0, 0.0])
        assert await semantic.index_once()
        assert len(await store.indexed_vectors('local', semantic.model_id)) == 2
        assert await store._call(lambda db: db.execute('SELECT COUNT(*) FROM embedding_retries').fetchone()[0]) == 0
        await store.update('local', bad['id'], 'cancelled')
        semantic.embedder.embed = AsyncMock(side_effect=asyncio.CancelledError)
        try:
            await semantic.index_once()
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('cancellation swallowed')
        assert (await store.next_unindexed(semantic.model_id))['id'] == bad['id']
    print('embedding retry: ok')


if __name__ == '__main__':
    asyncio.run(check_embedding_retry())
