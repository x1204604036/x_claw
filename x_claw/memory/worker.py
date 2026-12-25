"""Lifecycle-managed worker; its source of truth is the SQLite outbox."""
import asyncio
from x_claw.observability.tracing import run_context
import logging
import json
import time

from x_claw.memory.jobs import MemoryJobStore


logger = logging.getLogger(__name__)


class MemoryWorker:
    def __init__(self, memories, extractor, settings, *, persona=None):
        self.memories, self.extractor, self.settings = memories, extractor, settings
        self.persona = persona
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
            job = await self.jobs.claim(max(self.settings.memory_extract_timeout_seconds, self.settings.persona_timeout_seconds) + 60, job_id)
            if job is None:
                return False
            usage_context = run_context.set((job['id'], 'memory_learning'))
            try:
                existing = await self.memories.list(job["owner_id"], include_deleted=True)
                related = await self.memories.search(job["owner_id"], job["user_text"], limit=12)
                # Relevant themes precede recency. Include tombstones to discourage recreation.
                related_ids = {item["id"] for item in related}
                known = [*related, *(item for item in existing if item["id"] not in related_ids)][:20]
                diagnostics = {}
                from x_claw.memory.unified import UnifiedExtractor
                if isinstance(self.extractor, UnifiedExtractor):
                    from x_claw.persona.jobs import PersonaJobs
                    persona_jobs = PersonaJobs(self.persona) if self.persona else None
                    branch = await persona_jobs.get(job['id']) if persona_jobs else None
                    if job.get('extraction_json'):
                        extraction = json.loads(job['extraction_json'])
                    else:
                        snapshot = await self.persona.snapshot() if branch else None
                        extraction = await self.extractor.extract(job['model'], job['user_text'], known, snapshot)
                        # Replay needs the compare-and-set revisions, not another full copy of private profiles.
                        extraction['snapshot'] = {name: {'revision': snapshot[name]['revision']}
                                                  for name in ('user', 'soul')} if snapshot else None
                        if not await self.jobs.save_extraction(job, extraction):
                            return True
                    if branch and branch['status'] not in {'succeeded', 'failed'}:
                        claim = await persona_jobs.claim(60, job['id'])
                        if claim is None:
                            raise RuntimeError('Profile branch is leased or backing off')
                        try:
                            if claim['plan'] is None:
                                await self.persona.prepare(claim, extraction['changes'], extraction['snapshot'])
                            if await self.persona.apply_plan(claim) is None:
                                raise RuntimeError('Profile branch lease lost')
                        except ValueError as exc:
                            # A profile size/schema rejection must not block valid searchable facts.
                            await persona_jobs.reject(claim, exc)
                        except BaseException:
                            # The extraction and any file plan are durable; release only this branch.
                            await persona_jobs.fail(claim, 'Profile apply failed')
                            raise
                    candidates = extraction['memories']
                else:
                    candidates = await self.extractor.extract(job["model"], self.settings.models[job["model"]], job["user_text"], known, diagnostics=diagnostics)
                result = await self.memories.apply_candidates(job["owner_id"], candidates, job["turn_id"], job["source_at"], job=job, diagnostics=diagnostics)
                logger.info("memory job=%s outcome=%s", job["id"], result)
            except asyncio.CancelledError:
                # Leave the lease recoverable after shutdown; never claim success on cancellation.
                raise
            except Exception as exc:
                await self.jobs.fail(job, type(exc).__name__ + ": extraction failed")
                if self.persona and (await self.jobs.get(job['id']) or {}).get('status') == 'failed':
                    await self.memories._call(lambda db: db.execute(
                        "UPDATE persona_jobs SET status='failed',error='Unified extraction failed',finished_at=? WHERE id=? AND status='pending' AND plan_json IS NULL",
                        (time.time(), job['id'])))
                logger.warning("memory job=%s attempt=%s error=%s", job["id"], job["attempts"], type(exc).__name__)
            finally:
                run_context.reset(usage_context)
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
