import tempfile
import unittest
from pathlib import Path
from app.database.repository import Repository

class DatabaseTests(unittest.TestCase):
    def test_transaction_and_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'test.sqlite3'
            r = Repository(p)
            with r.db:
                r.checkpoint('ok', {'saved': True})
            with self.assertRaises(RuntimeError):
                with r.db:
                    r.checkpoint('bad', 1)
                    raise RuntimeError()
            r.close()
            r = Repository(p)
            self.assertEqual(r.get_checkpoint('ok'), {'saved': True})
            self.assertIsNone(r.get_checkpoint('bad'))
            self.assertEqual(r.counts()['integrity'], 'ok')
            r.close()
