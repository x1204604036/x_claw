import asyncio
import json
import os
import logging
import sqlite3
import tempfile
from dataclasses import replace
from pathlib import Path
from contextlib import closing

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.operations import StateOwnership
from x_claw.ops import backup, restore
from x_claw.logging.setup import PrivateRotatingFileHandler


async def check_operations():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root/'state/sessions.db', tool_root=root/'state/workspace')
        store = SessionStore(settings.database)
        await store.initialize()
        sid = (await store.create_session())['session_id']
        settings.tool_root.mkdir()
        settings.persona_root.mkdir()
        (settings.tool_root/'result.txt').write_text('verified artifact', encoding='utf-8')
        (settings.tool_root/'manifest.json').write_text('artifact manifest', encoding='utf-8')
        (settings.persona_root/'USER.md').write_text('profile', encoding='utf-8')
        with StateOwnership(settings):
            try:
                with StateOwnership(settings):
                    raise AssertionError('multiple state owners admitted')
            except RuntimeError:
                pass
            try:
                backup(settings, root/'blocked')
            except RuntimeError:
                pass
            else:
                raise AssertionError('online backup admitted')
        backup(settings, root/'backup')
        try:
            restore(root/'backup', root/'backup/nested')
        except ValueError:
            pass
        else:
            raise AssertionError('recursive restore destination admitted')
        restore(root/'backup', root/'restored')
        with closing(sqlite3.connect(root/'restored/sessions.sqlite3')) as db:
            assert db.execute('SELECT id FROM sessions').fetchone()[0] == sid
        assert (root/'restored/workspace/result.txt').read_text() == 'verified artifact'
        assert (root/'restored/persona/USER.md').read_text() == 'profile'
        (root/'backup/workspace/manifest.json').write_text('tampered', encoding='utf-8')
        try:
            restore(root/'backup', root/'bad-restore')
        except ValueError:
            pass
        else:
            raise AssertionError('tampered backup restored')
        assert not (root/'bad-restore').exists()
        handler = PrivateRotatingFileHandler(root/'private.log', maxBytes=60, backupCount=2, encoding='utf-8')
        try:
            for _ in range(5):
                handler.emit(logging.LogRecord('test', logging.INFO, '', 0, 'private message '*3, (), None))
        finally:
            handler.close()
        logs = list(root.glob('private.log*'))
        assert len(logs) == 3
        if os.name != 'nt':
            assert all(path.stat().st_mode & 0o077 == 0 for path in logs)
        print('operations checks: ok')


if __name__ == '__main__':
    asyncio.run(check_operations())
