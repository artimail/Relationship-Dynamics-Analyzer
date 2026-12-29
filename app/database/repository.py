import json
import sqlite3
from datetime import datetime, timezone
from .migrations import migrate

def now():
    return datetime.now(timezone.utc).isoformat()

def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

class Repository:
    def __init__(self, path, readonly=False):
        if readonly:
            self.db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            self.db.row_factory = sqlite3.Row
            # mode=ro protects the DB file while permitting connection-local TEMP tables.
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        try:
            migrate(self.db, path)
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def checkpoint(self, key, value):
        self.db.execute('INSERT INTO checkpoints VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, dump(value)))

    def get_checkpoint(self, key, default=None):
        row = self.db.execute('SELECT value FROM checkpoints WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def counts(self):
        tables = ('messages', 'participants', 'episodes', 'episode_results', 'period_results', 'hypotheses')
        result = {t: self.db.execute('SELECT count(*) FROM ' + t).fetchone()[0] for t in tables}
        result['jobs'] = {r[0]: r[1] for r in self.db.execute('SELECT status,count(*) FROM analysis_jobs GROUP BY status')}
        result['integrity'] = self.db.execute('PRAGMA quick_check').fetchone()[0]
        return result
