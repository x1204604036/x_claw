"""Background skill learning and optional embedding indexing."""
import asyncio
import logging
import time

from x_claw.skills.jobs import SkillJobStore


logger = logging.getLogger(__name__)


class SkillWorker:
    def __init__(self, store, learner, settings, retriever=None):
        self.store, self.learner, self.settings, self.retriever = store, learner, settings, retriever
        self.jobs = SkillJobStore(store)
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
            job = await self.jobs.claim(self.settings.skill_timeout_seconds + 30, job_id)
            if job is None:
                return False
            try:
                result = await self.learner.learn(job)
                await self.jobs.finish(job, result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.jobs.fail(job, type(exc).__name__ + ": skill learning failed")
                logger.warning("skill job=%s attempt=%s error=%s", job["id"], job["attempts"], type(exc).__name__)
            return True

    async def run(self):
        self._stopping = False
        maintenance_at = 0
        index_after = 0
        while not self._stopping:
            self._wake.clear()
            try:
                if time.monotonic() >= maintenance_at:
                    await self.jobs.cleanup(self.settings.skill_experience_retention_days)
                    maintenance_at = time.monotonic() + 3600
                if self.settings.skill_learning_enabled and await self.process_once():
                    continue
                if self.retriever and time.monotonic() >= index_after:
                    try:
                        if await self.retriever.index_once():
                            continue
                    except Exception as exc:
                        index_after = time.monotonic() + 30
                        logger.warning("skill indexing failed (%s)", type(exc).__name__)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("skill worker polling failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1)
            except TimeoutError:
                pass
