"""Durable execution, approvals and recovery checks."""
import asyncio
import tempfile
from pathlib import Path

from x_claw.memory.store import SessionStore
from x_claw.agent.runtime import RunRuntime, RunSuspended, recover_runs
from x_claw.tools.registry import ToolRegistry, ToolDefinition


async def check_runtime():
    with tempfile.TemporaryDirectory() as directory:
        store = SessionStore(Path(directory) / 'state.db')
        await store.initialize()
        sid = (await store.create_session())['session_id']
        rid = (await store.begin_request(sid, 'message'))['id']
        await store.start_run(sid, rid, 'test', 'input', None)
        tools = ToolRegistry()
        effects = []
        async def write(path):
            effects.append(path)
            return {'saved': path}
        tools.register(ToolDefinition('write', 'write', {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']}, write))
        runtime = RunRuntime(store, rid, tools, [{'tool': 'write', 'path': '*', 'action': 'approve'}])
        denied = RunRuntime(store, rid, tools, [{'tool': 'write', 'path': 'private/*', 'action': 'deny'}], Path(directory))
        for path in ('private/a', './private/a', 'other/../private/a', 'private\\a'):
            assert denied.decision('write', {'path': path}) == 'deny', path
        (Path(directory)/'private/sub').mkdir(parents=True)
        try:
            (Path(directory)/'link').symlink_to(Path(directory)/'private/sub', target_is_directory=True)
        except OSError:
            print('runtime policy: symlink check skipped (privilege unavailable)')
        else:
            # Windows may collapse '..' before following a link. Match the actual
            # file-tool destination rather than assuming POSIX path semantics.
            from x_claw.tools.files import FileOperations
            actual = FileOperations(Path(directory))._path('link/../secret')
            expected = 'deny' if actual.is_relative_to((Path(directory)/'private').resolve()) else 'allow'
            assert denied.decision('write', {'path': 'link/../secret'}) == expected
            assert denied.decision('write', {'path': 'link/secret'}) == 'deny'
        await runtime.save({'conversation': [{'role': 'user', 'content': 'private'}]})
        try:
            await runtime.execute('1:0', 'write', {'path': 'a'})
        except RunSuspended as exc:
            assert exc.status == 'waiting_approval'
        else:
            raise AssertionError('approval required')
        assert effects == []
        await runtime.approve('1:0')
        first = await runtime.execute('1:0', 'write', {'path': 'a'})
        assert await runtime.execute('1:0', 'write', {'path': 'a'}) == first
        assert effects == ['a']
        try:
            await runtime.execute('1:0', 'write', {'path': 'other'})
        except ValueError:
            pass
        else:
            raise AssertionError('execution identity must bind arguments')
        await store._call(lambda db: db.execute("UPDATE tool_executions SET status='running' WHERE run_id=?", (rid,)))
        await store._call(lambda db: db.execute("UPDATE chat_requests SET status='running' WHERE id=?", (rid,)))
        await recover_runs(store)
        assert (await store.get_run(sid, rid))['status'] == 'interrupted'
        try:
            await runtime.execute('1:0', 'write', {'path': 'a'})
        except RunSuspended as exc:
            assert exc.status == 'needs_reconciliation'
        else:
            raise AssertionError('unknown effects must not replay')
        assert effects == ['a']
        await runtime.resolve('1:0', result=first)
        assert await runtime.execute('1:0', 'write', {'path': 'a'}) == first
        assert effects == ['a']
        # Cancellation wins transactionally over completion.
        await store._call(lambda db: db.execute("UPDATE chat_requests SET status='cancelled' WHERE id=?", (rid,)))
        try:
            await store.complete(sid, rid, 'message', 'input', 'test', {'content': 'done'})
        except RunSuspended as exc:
            assert exc.status == 'cancelled'
        else:
            raise AssertionError('cancelled run committed a turn')
        assert await store.turns(sid) == []
        # A handler cancelled after dispatch is unknown, never implicitly retried.
        await store._call(lambda db: db.execute("UPDATE chat_requests SET status='running' WHERE id=?", (rid,)))
        entered = asyncio.Event()
        async def slow():
            entered.set()
            await asyncio.Event().wait()
        tools.register(ToolDefinition('slow', 'slow', {'type': 'object'}, slow))
        running = asyncio.create_task(runtime.execute('2:0', 'slow', {}))
        await asyncio.wait_for(entered.wait(), 5)
        running.cancel()
        try:
            await running
        except asyncio.CancelledError:
            pass
        assert next(r for r in await runtime.ledger() if r['execution_id'] == '2:0')['status'] == 'unknown'
        try:
            await runtime.execute('2:0', 'slow', {})
        except RunSuspended as exc:
            assert exc.status == 'needs_reconciliation'
        else:
            raise AssertionError('cancelled effect replayed')
        print('durable runtime checks: ok')


if __name__ == '__main__':
    asyncio.run(check_runtime())
