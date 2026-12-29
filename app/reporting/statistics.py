from collections import Counter
from datetime import datetime
import json
from app.scheduler.job_manager import coverage

def statistics(repo, gap_hours=6):
    participants = {r['alias']: {'messages': 0, 'characters': 0, 'session_starts': 0,
                                'reply_references': 0} for r in repo.db.execute('SELECT alias FROM participants')}
    monthly = {}
    flags = Counter()
    previous = None
    unknown_sender = 0
    for row in repo.db.execute("SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON m.participant_id=p.id WHERE kind='message' ORDER BY timestamp IS NULL,timestamp,m.id"):
        flags.update(json.loads(row['warnings']))
        alias = row['alias']
        if alias is None:
            unknown_sender += 1
            continue
        entry = participants[alias]
        entry['messages'] += 1
        entry['characters'] += len(row['text'])
        entry['reply_references'] += int(row['reply_to'] is not None)
        month = row['local_date'][:7] if row['local_date'] else 'undated'
        monthly.setdefault(month, Counter())[alias] += 1
        if row['timestamp']:
            stamp = datetime.fromisoformat(row['timestamp'])
            if previous is None or (stamp - previous).total_seconds() > gap_hours * 3600:
                entry['session_starts'] += 1
            previous = stamp
    return {'participants': participants, 'monthly_message_counts': dict(sorted(monthly.items())),
            'unknown_sender_messages': unknown_sender, 'source_flags': dict(flags),
            'coverage': coverage(repo), 'import': repo.get_checkpoint('import', {}),
            'limitations': ['Counts use unique source messages, never overlapping contexts or fragments.',
                            'Session start is an operational pause-based metric, not emotional initiative.',
                            'Message counts and reply links do not measure affection or response expectations.',
                            'Missing media, deleted messages and offline interactions are not observed.']}
