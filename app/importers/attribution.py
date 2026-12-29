"""Separate delivery sender from authorship. No text-based forwarding guesses."""
import json
from .normalizer import normalize_text

POLICY = 'telegram-forwarding-v1'


def extract(node):
    containers = []
    def walk(n):
        if n.has('text') or n.has('reply_to') or n.tag == 'blockquote': return
        if n.has('forwarded'): containers.append(n)
        for child in n.children:
            if not isinstance(child, str): walk(child)
    walk(node)
    names = []
    def label_text(n):
        if n.has('date'): return ''
        return ''.join(c if isinstance(c, str) else label_text(c) for c in n.children)
    for container in containers:
        label = container.find('from_name', skip_forwarded=False)
        if label:
            name = normalize_text(label_text(label))
            if name: names.append(name)
    distinct = set(names)
    ambiguous = len(containers) > 1 or len(distinct) > 1
    return {'is_forwarded': bool(containers),
            'original_author': next(iter(distinct)) if len(distinct) == 1 and not ambiguous else None,
            'attribution_status': 'ambiguous' if ambiguous else ('established' if distinct else 'unknown'),
            'metadata_source': 'telegram_html_forwarded_container' if containers else 'telegram_html_no_forward_marker'}


def store(repo, mid, value):
    repo.db.execute('''INSERT INTO message_attribution VALUES (?,?,?,?,?)
        ON CONFLICT(message_id) DO UPDATE SET is_forwarded=excluded.is_forwarded,
        original_author=excluded.original_author,attribution_status=excluded.attribution_status,
        metadata_source=excluded.metadata_source''',
        (mid, int(value['is_forwarded']), value['original_author'], value['attribution_status'], value['metadata_source']))


def for_message(repo, row, external=False):
    keys = row.keys()
    mid = row['id'] if 'id' in keys else row['message_id']
    alias = row['alias'] if 'alias' in keys else (row['speaker'] if 'speaker' in keys else None)
    # Read-only legacy databases remain exportable before their authorized migration.
    table = repo.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_attribution'").fetchone()
    meta = repo.db.execute('SELECT * FROM message_attribution WHERE message_id=?', (mid,)).fetchone() if table else None
    legacy = 'warnings' in keys and 'forwarded_content_not_authored_by_sender' in json.loads(row['warnings'])
    forwarded = bool(meta['is_forwarded']) if meta else legacy
    author = meta['original_author'] if meta else None
    status = meta['attribution_status'] if meta else ('unknown' if forwarded or not alias else 'established')
    if not forwarded and alias: status = 'established'
    return {'sender': alias or 'unknown', 'original_author': ('source_author_anonymized' if author else None) if external else author,
            'is_forwarded': forwarded, 'attribution_status': status,
            'attribution_basis': meta['metadata_source'] if meta else ('legacy_warning' if legacy else 'legacy_metadata_not_verified')}
