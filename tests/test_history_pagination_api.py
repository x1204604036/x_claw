import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from x_claw.application import bootstrap
from x_claw.core.models import Message
from x_claw.storage import Database, RunStore, SessionStore


class HistoryPaginationApiTest(unittest.TestCase):
    def test_visible_cursor_pages_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Initialize the current explicit composition root before importing
            # routers; no legacy runtime/provider_factory adapter is required.
            # Use the repository's supported config while redirecting workspace.
            with patch.dict('os.environ', {'X_CLAW_WORKSPACE': str(root)}):
                bootstrap.initialize()
            from x_claw.webapp.routers import records
            db = Database(root / 'pagination.db')
            db.initialize()
            sessions, runs = SessionStore(db), RunStore(db)
            sid = sessions.create()
            for n in range(6):
                sessions.append_message(sid, Message(role='user', content=str(n)), run_id=None, step=None)
                sessions.append_message(sid, Message(role='tool', content='hidden'), run_id=None, step=None)
            with patch.multiple(records, sessions=sessions, runs=runs):
                app = FastAPI()
                app.include_router(records.build_records_router())
                with TestClient(app) as client:
                    first = client.get(f'/v1/sessions/{sid}?limit=2').json()
                    second = client.get(f'/v1/sessions/{sid}', params={'limit': 2, 'before_id': first['next_before_id']}).json()
                    self.assertEqual([m['content'] for m in first['messages']], ['4', '5'])
                    self.assertEqual([m['content'] for m in second['messages']], ['2', '3'])
                    self.assertTrue(first['has_more'])
                    self.assertIn('run_status', first['messages'][0])
                    self.assertEqual(client.get(f'/v1/sessions/{sid}?limit=0').status_code, 422)
                    self.assertEqual(client.get('/v1/sessions/missing').status_code, 404)
