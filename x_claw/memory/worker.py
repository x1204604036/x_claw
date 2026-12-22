"""Lifecycle-managed worker; its source of truth is the SQLite outbox."""
import asyncio
import logging

from x_claw.memory.jobs import MemoryJobStore


logger = logging.getLogger(__name__)


class MemoryWorker:
    def __init__(self, memories, extractor, settings):
        self.memories, self.extractor, self.settings = memories, extractor, settings
        self.jobs = MemoryJobStore(memories)
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._stopping = False

    def wake(self):
        self._wake.set()

    def start(self):
        self._stopping = False

    def stop(self):
        self._stopping = True
        self._wake.set()

    async def process_once(self, job_id=None):
        async with self._lock:
            job = await self.jobs.claim(self.settings.memory_extract_timeout_seconds + 30, job_id)
            if job is None:
                return False
            try:
                existing = await self.memories.list(job["owner_id"], include_deleted=True)
                related = await self.memories.search(job["owner_id"], job["user_text"], limit=12)
                # Relevant themes precede recency. Include tombstones to discourage recreation.
                related_ids = {item["id"] for item in related}
                known = [*related, *(item for item in existing if item["id"] not in related_ids)][:20]
                diagnostics = {}
                candidates = await self.extractor.extract(job["model"], self.settings.models[job["model"]], job["user_text"], known, diagnostics=diagnostics)
                result = await self.memories.apply_candidates(job["owner_id"], candidates, job["turn_id"], job["source_at"], job=job, diagnostics=diagnostics)
                logger.info("memory job=%s outcome=%s", job["id"], result)
            except asyncio.CancelledError:
                # Leave the lease recoverable after shutdown; never claim success on cancellation.
                raise
            except Exception as exc:
                await self.jobs.fail(job, type(exc).__name__ + ": extraction failed")
                logger.warning("memory job=%s attempt=%s error=%s", job["id"], job["attempts"], type(exc).__name__)
            return True

    async def run(self):
        while not self._stopping:
            self._wake.clear()
            try:
                if await self.process_once():
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("memory queue polling failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1)
            except TimeoutError:
                pass

    async def wait(self, job_id):
        """Bounded acknowledgement for explicit remember requests; failures remain retryable."""
        try:
            async with asyncio.timeout(self.settings.memory_extract_timeout_seconds + 2):
                while True:
                    item = await self.jobs.get(job_id)
                    if item is None or item["status"] in {"succeeded", "failed"}:
                        return item
                    await self.process_once(job_id)
                    item = await self.jobs.get(job_id)
                    if item is None or item["status"] != "running":
                        return item
                    await asyncio.sleep(0.05)
        except TimeoutError:
            return await self.jobs.get(job_id)
