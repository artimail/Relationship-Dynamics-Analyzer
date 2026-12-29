"""Shared engine scope. An intersecting semantic episode is kept intact."""
import calendar
import hashlib
from datetime import date
from app.database.repository import dump

def resolve_scope(repo, kind='all', start=None, end=None, aggregation='month'):
    if aggregation not in ('week', 'month') or kind not in ('all', 'first_month', 'range'):
        raise ValueError('invalid_scope')
    if kind == 'first_month':
        first = repo.db.execute("SELECT min(local_date) FROM messages WHERE kind='message'").fetchone()[0]
        if not first:
            raise ValueError('no_dated_messages')
        day = date.fromisoformat(first)
        start = day.replace(day=1).isoformat()
        end = day.replace(day=calendar.monthrange(day.year, day.month)[1]).isoformat()
    if kind != 'all':
        try:
            if date.fromisoformat(start) > date.fromisoformat(end):
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('invalid_date_range') from None
    else:
        start = end = None
    value = {'kind': kind, 'start': start, 'end': end, 'aggregation': aggregation}
    value['id'] = hashlib.sha256(dump(value).encode()).hexdigest()[:16]
    value['boundary_policy'] = 'whole_intersecting_episodes_with_neighbor_context'
    return value

def install_scope(repo, scope):
    repo.db.execute('CREATE TEMP TABLE IF NOT EXISTS selected_episodes(id INTEGER PRIMARY KEY)')
    repo.db.execute('DELETE FROM selected_episodes')
    if scope['kind'] == 'all':
        repo.db.execute('INSERT INTO selected_episodes SELECT id FROM episodes')
    elif scope['kind']=='episodes':
        repo.db.executemany('INSERT OR IGNORE INTO selected_episodes VALUES (?)',((eid,) for eid in scope['episode_ids']))
    else:
        repo.db.execute('INSERT INTO selected_episodes SELECT DISTINCT em.episode_id FROM episode_messages em JOIN messages m ON m.id=em.message_id WHERE m.local_date BETWEEN ? AND ?', (scope['start'], scope['end']))
    repo.db.commit()

def scoped_coverage(repo, scope):
    install_scope(repo, scope)
    total, done = repo.db.execute('SELECT count(*),count(r.episode_id) FROM selected_episodes s LEFT JOIN episode_results r ON r.episode_id=s.id').fetchone()
    messages = repo.db.execute('SELECT count(DISTINCT message_id) FROM episode_messages WHERE episode_id IN (SELECT id FROM selected_episodes)').fetchone()[0]
    incomplete = repo.db.execute('SELECT count(DISTINCT em.message_id) FROM episode_messages em JOIN selected_episodes s ON s.id=em.episode_id LEFT JOIN episode_results r ON r.episode_id=em.episode_id WHERE r.episode_id IS NULL').fetchone()[0]
    bounds = repo.db.execute('SELECT min(m.local_date),max(m.local_date) FROM messages m JOIN episode_messages em ON em.message_id=m.id JOIN selected_episodes s ON s.id=em.episode_id').fetchone()
    outside = 0
    if scope['kind'] not in ('all','episodes'):
        outside = repo.db.execute('SELECT count(DISTINCT m.id) FROM messages m JOIN episode_messages em ON em.message_id=m.id JOIN selected_episodes s ON s.id=em.episode_id WHERE m.local_date IS NULL OR m.local_date < ? OR m.local_date > ?', (scope['start'], scope['end'])).fetchone()[0]
    return {'total_episodes': total, 'analyzed_episodes': done, 'total_messages': messages,
            'fully_analyzed_messages': messages - incomplete, 'scope': scope,
            'actual_start': bounds[0], 'actual_end': bounds[1], 'boundary_messages_outside_dates': outside,
            'whole_archive': scope['kind'] == 'all'}

def job_filter(kind, scope):
    if kind == 'episode':
        return ' AND CAST(target AS INTEGER) IN (SELECT id FROM selected_episodes)', ()
    prefix = 'scope:' + scope['id'] + ':'
    if kind == 'validation':
        return " AND ((target NOT GLOB '*[^0-9]*' AND CAST(target AS INTEGER) IN (SELECT id FROM selected_episodes)) OR target LIKE ?)", (prefix + '%',)
    if kind == 'period':
        return ' AND target LIKE ?', (prefix + '%',)
    return ' AND 0', ()

def advance_scoped(repo, config, client, scope):
    from .job_manager import _plan_level
    install_scope(repo, scope)
    for kind in ('episode', 'validation'):
        sql, args = job_filter(kind, scope)
        if repo.db.execute("SELECT 1 FROM analysis_jobs WHERE kind=? AND status!='completed'" + sql + ' LIMIT 1', (kind, *args)).fetchone():
            return False
    rows = repo.db.execute('SELECT e.id,min(m.local_date) AS day FROM episodes e JOIN selected_episodes s ON s.id=e.id JOIN episode_messages em ON em.episode_id=e.id JOIN messages m ON m.id=em.message_id GROUP BY e.id ORDER BY day,min(m.timestamp),min(m.id),min(em.span_start)')
    groups = {}
    for row in rows:
        day = row['day']
        if not day:
            period = 'undated'
        elif scope['aggregation'] == 'month':
            period = day[:7]
        else:
            year, week, _ = date.fromisoformat(day).isocalendar()
            period = f'{year}-W{week:02d}'
        groups.setdefault(period, []).append('e:' + str(row['id']))
    for period, keys in groups.items():
        level = 0
        while True:
            planned = _plan_level(repo, keys, period, 'period', level, config, client, scope=scope)
            if any(not repo.db.execute('SELECT 1 FROM period_results WHERE result_key=?', (key,)).fetchone() for key in planned):
                return True
            if len(planned) == 1:
                with repo.db:
                    repo.checkpoint('scope_root:' + scope['id'] + ':' + period, planned[0])
                break
            keys, level = planned, level + 1
    return False
