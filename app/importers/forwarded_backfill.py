"""Explicit metadata-only rescan of unchanged, previously imported HTML files."""
import re
from .telegram_html import export_files, sha_file, MessageParser
from .attribution import extract, store
from app.analysis.attribution_review import audit


def enrich(repo, directory, config):
    files = export_files(directory, config)
    for path in files:
        row = repo.db.execute('SELECT sha256 FROM imports WHERE source_file=?',(path.name,)).fetchone()
        if not row or row[0]!=sha_file(path): raise ValueError('forwarding_backfill_requires_unchanged_imported_html')
    count = 0
    with repo.db:
        repo.db.execute('CREATE TEMP TABLE IF NOT EXISTS forward_backfill_changed(id INTEGER PRIMARY KEY)')
        repo.db.execute('DELETE FROM forward_backfill_changed')
        for path in files:
            def consume(node):
                nonlocal count
                anchor = node.attrs.get('id','')
                match = re.fullmatch(r'message(-?\d+)',anchor)
                if not match: return
                mid = int(match[1])
                row = repo.db.execute('SELECT source_file,source_anchor FROM messages WHERE id=?',(mid,)).fetchone()
                if not row: raise ValueError('forwarding_backfill_message_not_imported')
                if row['source_file']!=path.name: return  # Canonical source wins on duplicate files.
                if row['source_anchor']!=anchor: raise ValueError('forwarding_backfill_source_mismatch')
                value=extract(node)
                previous=repo.db.execute('SELECT * FROM message_attribution WHERE message_id=?',(mid,)).fetchone()
                if value['is_forwarded'] and (not previous or not previous['is_forwarded'] or previous['original_author']!=value['original_author'] or previous['attribution_status']!=value['attribution_status']):
                    repo.db.execute('INSERT OR IGNORE INTO forward_backfill_changed VALUES (?)',(mid,))
                store(repo,mid,value)
                count += 1
            parser = MessageParser(consume)
            with path.open(encoding='utf-8-sig') as stream:
                for block in iter(lambda:stream.read(65536),''): parser.feed(block)
            parser.close()
            if parser.stack: raise ValueError('truncated_html_message')
    result={'metadata_records_checked':count,'original_messages_and_results_unchanged':True,**audit(repo)}
    repo.db.execute('DROP TABLE forward_backfill_changed')
    return result
