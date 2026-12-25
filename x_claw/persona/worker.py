"""Apply explicit profile edits asynchronously without blocking chat completion."""
import asyncio
from x_claw.observability.tracing import run_context
import logging

from x_claw.persona.jobs import PersonaJobs


logger = logging.getLogger(__name__)


class PersonaWorker:
    def __init__(self, store, extractor, settings):
        self.store, self.extractor, self.settings = store, extractor, settings
        self.jobs = PersonaJobs(store)
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._stopping = False

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stopping = True
        self.wake()

    async def process_once(self, job_id=None):
        async with self._lock:
            job = await self.jobs.claim(self.settings.persona_timeout_seconds + 30, job_id)
            if job is None:
                return False
            usage_context = run_context.set((job['id'], 'persona_learning'))
            try:
                if job['plan'] is None:
                    snapshot = await self.store.snapshot()
                    changes = await self.extractor.extract(job['model'], job['user_text'], snapshot)
                    await self.store.prepare(job, changes, snapshot)
                await self.store.apply_plan(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.jobs.fail(job, type(exc).__name__ + ': profile update failed')
                logger.warning('persona job=%s attempt=%s error=%s', job['id'], job['attempts'], type(exc).__name__)
            finally:
                run_context.reset(usage_context)
            return True

    async def run(self):
        self._stopping = False
        while not self._stopping:
            self._wake.clear()
            try:
                if await self.process_once():
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('persona worker polling failed')
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1)
            except TimeoutError:
                pass
