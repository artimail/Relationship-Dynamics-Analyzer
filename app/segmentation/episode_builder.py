import hashlib
import re
from datetime import datetime
from app.database.repository import dump

def period_key(row, period):
    if not row['local_date']:
        return 'undated'
    day = datetime.fromisoformat(row['local_date'])
    if period == 'week':
        year, week, _ = day.isocalendar()
        return f'{year}-W{week:02d}'
    return row['local_date'][:7]

def topic(text):
    # Transparent cues, not claims that a conflict or a topic has been identified reliably.
    patterns = {'boundary': r'не звони|не пиши|побыть одной|побыть одному|границ',
                'repair': r'прости|извини|давай обсудим', 'ending': r'расста|завершить отношения',
                'support': r'поддерж|я рядом|могу послушать'}
    return next((k for k, v in patterns.items() if re.search(v, text.lower())), None)

def fragments(row, byte_limit):
    row = dict(row)
    text = row['text']
    start = 0
    used = 0
    for i, char in enumerate(text):
        size = len(char.encode('utf-8'))
        if used + size > byte_limit and i > start:
            yield {**row, 'text': text[start:i], 'span_start': start, 'span_end': i}
            start, used = i, 0
        used += size
    yield {**row, 'text': text[start:], 'span_start': start, 'span_end': len(text)}

def build_episodes(repo, config):
    signature = hashlib.sha256(dump([config.gap_hours, config.max_episode_bytes, config.period]).encode()).hexdigest()
    previous_signature = repo.get_checkpoint('segmentation_signature')
    if previous_signature and repo.counts()['episodes']:
        if signature != previous_signature:
            raise ValueError('segmentation_settings_changed_use_new_database')
        return repo.counts()['episodes']
    group = []
    group_bytes = 0
    previous = None
    previous_topic = None
    parent = None
    part = 0
    reason = 'start'

    def save():
        if not group:
            return
        eid = repo.db.execute('INSERT INTO episodes(parent_key,part,period_key,reason,byte_size) VALUES (?,?,?,?,?)',
                             (parent, part, period_key(group[0], config.period), reason, group_bytes)).lastrowid
        repo.db.executemany('INSERT INTO episode_messages VALUES (?,?,?,?)', [(eid, r['id'], r['span_start'], r['span_end']) for r in group])
        repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('episode',?)", (str(eid),))

    with repo.db:
        source = repo.db.execute("SELECT * FROM messages WHERE kind='message' ORDER BY timestamp IS NULL,timestamp,id")
        for row in (part for original in source for part in fragments(original, max(32, config.max_episode_bytes - 120))):
            current_topic = topic(row['text'])
            boundary = None
            if previous and previous['id'] != row['id']:
                if period_key(row, config.period) != period_key(previous, config.period):
                    boundary = 'period_boundary'
                elif row['timestamp'] is None or previous['timestamp'] is None:
                    boundary = 'unknown_time'
                else:
                    gap = (datetime.fromisoformat(row['timestamp']) - datetime.fromisoformat(previous['timestamp'])).total_seconds()
                    if gap > config.gap_hours * 3600:
                        boundary = 'time_gap'
                    elif current_topic and previous_topic and current_topic != previous_topic and len(group) >= 4:
                        boundary = 'semantic_cue_heuristic'
            size = len(row['text'].encode('utf-8')) + 120
            if group and (boundary or group_bytes + size > config.max_episode_bytes):
                save()
                group = []
                group_bytes = 0
                if boundary:
                    parent = None
                else:
                    part += 1
                reason = boundary or 'context_limit'
            if parent is None:
                parent = f'message-{row["id"]}'
                part = 0
            group.append(row)
            group_bytes += size
            previous = row
            previous_topic = current_topic or previous_topic
        save()
        if repo.db.execute('SELECT count(*) FROM episodes').fetchone()[0]:
            repo.checkpoint('segmentation_signature', signature)
    return repo.counts()['episodes']
