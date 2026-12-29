import json
from app.importers.attribution import for_message

def episode_payload(repo, eid, config):
    episode = repo.db.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
    rows = list(repo.db.execute('SELECT m.*,p.alias,em.span_start,em.span_end FROM episode_messages em JOIN messages m ON m.id=em.message_id LEFT JOIN participants p ON p.id=m.participant_id WHERE em.episode_id=? ORDER BY m.timestamp IS NULL,m.timestamp,m.id,em.span_start', (eid,)))
    def serialize(row, context_only=False):
        text = row['text']
        flags = json.loads(row['warnings'])
        if 'span_start' in row.keys():
            text = text[row['span_start']:row['span_end']]
            if row['span_start'] or row['span_end'] != len(row['text']):
                flags.append('partial_message_fragment')
        return {'id': row['id'], 'speaker': row['alias'] or 'unknown', 'text': text,
                **for_message(repo, row),
                'timestamp': row['timestamp'],
                'reply_to': row['reply_to'], 'context_only': context_only,
                'source_warnings': flags}
    context = []
    if config.overlap_messages and rows and rows[0]['timestamp']:
        before = list(repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE kind=\'message\' AND (timestamp < ? OR (timestamp=? AND m.id<?)) ORDER BY timestamp DESC,m.id DESC LIMIT ?',
                                     (rows[0]['timestamp'], rows[0]['timestamp'], rows[0]['id'], config.overlap_messages)))
        after = list(repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE kind=\'message\' AND (timestamp > ? OR (timestamp=? AND m.id>?)) ORDER BY timestamp,m.id LIMIT ?',
                                    (rows[-1]['timestamp'], rows[-1]['timestamp'], rows[-1]['id'], config.overlap_messages)))
        context = [serialize(r, True) for r in list(reversed(before)) + after]
    return {'episode_id': eid, 'parent_key': episode['parent_key'], 'part': episode['part'],
            'messages': [serialize(r) for r in rows], 'neighbor_context': context}
