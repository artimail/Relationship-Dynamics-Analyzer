from .schema import SCHEMA
import sqlite3
import hashlib
import json
from contextlib import closing

def source_signature(connection):
    digest=hashlib.sha256()
    count=connection.execute('SELECT count(*) FROM messages').fetchone()[0]
    for row in connection.execute('SELECT * FROM messages ORDER BY id'):
        digest.update(json.dumps(tuple(row),ensure_ascii=False,separators=(',',':')).encode('utf-8'))
    return count,digest.hexdigest()

def migrate(connection, path=None):
    version = connection.execute('PRAGMA user_version').fetchone()[0]
    if version not in (0, 1, 2, 3, 4):
        raise ValueError('unsupported_database_version')
    before=source_signature(connection) if version in (1,2,3) else None
    if version in (1, 2, 3) and path is not None:
        # Runs only in the authorized processor, beside its database, before mutation.
        backup = path.with_name(path.name + ('.before-forwarding-v4.bak' if version == 3 else '.before-1.1.bak'))
        if not backup.exists():
            temporary = backup.with_suffix('.tmp')
            with closing(sqlite3.connect(temporary)) as target:
                connection.backup(target)
                if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('migration_backup_failed')
            temporary.replace(backup)
        with closing(sqlite3.connect(backup.resolve().as_uri()+'?mode=ro',uri=True)) as saved:
            if saved.execute('PRAGMA quick_check').fetchone()[0]!='ok' or source_signature(saved)!=before:
                raise ValueError('migration_backup_not_matching_source')
    if version != 4:
        try:
            connection.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
            from app.analysis.attribution_review import audit
            audit_connection = type('ConnectionRepo', (), {'db': connection})()
            audit(audit_connection, transactional=False)
            if before is not None and source_signature(connection)!=before:
                raise ValueError('migration_source_changed')
            if connection.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise ValueError('migration_integrity_failed')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
