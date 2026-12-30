"""Cleanup must survive partial startup and failed background workers."""
import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.config.loader import load_test_settings
from x_claw.web.app import create_app


async def check_lifecycle():
    for scenario in ('startup', 'late_startup', 'worker', 'blocked_worker', 'client_close'):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = replace(load_test_settings({}), database=root/'db', tool_root=root/'workspace',
                persona_dir=root/'persona', log_file=root/'app.log', model_io_log_file=root/'model.log',
                request_flow_log_file=root/'flow.log', default_embedding=None,
                persona_learning_enabled=False, skill_learning_enabled=False)
            app = create_app(settings)
            closed = AsyncMock(wraps=app.state.models.aclose)
            fail_start = scenario in ('startup', 'late_startup')
            entered = asyncio.Event()
            async def broken(*args):
                if scenario == 'blocked_worker':
                    entered.set()
                    await asyncio.Event().wait()
                raise RuntimeError('injected failure')
            async def close_failure():
                await closed()
                raise RuntimeError('injected close failure')
            target = app.state.sessions.store if fail_start else app.state.sessions.memory_worker
            if scenario == 'late_startup':
                target = app.state.memories
            method = 'initialize' if fail_start else 'run'
            closer = close_failure if scenario == 'client_close' else closed
            with patch.object(target, method, broken), patch.object(app.state.models, 'aclose', closer):
                try:
                    async with asyncio.timeout(5):
                        async with app.router.lifespan_context(app):
                            if scenario == 'blocked_worker':
                                await entered.wait()
                            await asyncio.sleep(0)
                except RuntimeError:
                    assert fail_start or scenario == 'client_close'
                else:
                    assert not fail_start
            closed.assert_awaited_once()
            assert not app.state.ready
            assert all(task.done() for task in app.state.background_tasks)
            # Windows refuses deletion if a log handler leaked its open stream.
            (root/'app.log').unlink()
            (root/'flow.log').unlink()
    print('lifecycle: ok')


if __name__ == '__main__':
    asyncio.run(check_lifecycle())
