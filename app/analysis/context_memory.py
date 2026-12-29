"""Bounded, provenance-linked context. No inferred personality profiles or fuzzy identity merges."""
import json
from app.database.repository import dump
from app.importers.attribution import for_message
from .attribution_review import state

def recall(repo, eid, max_bytes=900):
    start = repo.db.execute('SELECT min(m.timestamp) FROM episode_messages e JOIN messages m ON m.id=e.message_id WHERE e.episode_id=?', (eid,)).fetchone()[0]
    if not start:
        return []
    result = []
    rows = repo.db.execute('SELECT * FROM context_facts WHERE last_timestamp<? ORDER BY last_timestamp DESC,id DESC LIMIT 20', (start,))
    for row in rows:
        if state(repo,'episode',row['episode_id']) not in ('not_flagged','resolved'): continue
        current=repo.db.execute('SELECT run_id FROM episode_results WHERE episode_id=?',(row['episode_id'],)).fetchone()
        if current and current[0]!=row['run_id']: continue
        ids = json.loads(row['message_ids'])
        evidence = [dict(id=r['id'],text=r['text'],**for_message(repo,r)) for r in repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id IN (' + ','.join('?' for _ in ids) + ')', ids)]
        # Do not crop evidence to manufacture an apparently complete quotation.
        item = {'kind': row['kind'], 'label': row['label'], 'statement': row['statement'],
                'source_episode': row['episode_id'], 'evidence': evidence,
                'status': 'model_extracted_context_not_established_fact'}
        if len(dump(result + [item]).encode()) <= max_bytes:
            result.append(item)
        if len(result) == 3:
            break
    return list(reversed(result))

def save(repo, run_id, eid, result, language):
    for fact in result.get('context_facts', []):
        stamps = [r[0] for r in repo.db.execute('SELECT timestamp FROM messages WHERE id IN (' + ','.join('?' for _ in fact['message_ids']) + ')', fact['message_ids'])]
        if not stamps or any(s is None for s in stamps):
            continue
        repo.db.execute('INSERT INTO context_facts(run_id,episode_id,kind,label,statement,message_ids,last_timestamp,language) VALUES (?,?,?,?,?,?,?,?)',
                        (run_id,eid,fact['kind'],fact['label'],fact['statement'],dump(fact['message_ids']),max(stamps),language))

def ground_facts(repo, facts):
    verified=[]
    for fact in facts:
        rows=list(repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id IN ('+','.join('?' for _ in fact['message_ids'])+')',fact['message_ids']))
        # Store only verbatim source material, never an inferred cause or personality.
        if any(not for_message(repo,row)['is_forwarded'] and fact['statement'] in row['text'] and (fact['label'] in fact['statement'] or fact['kind']=='participant' and fact['label']==row['alias']) for row in rows):
            verified.append(fact)
    return verified

def ground_dynamics(repo, result, language):
    warnings=[]
    note={'ru':'Недостаточно сопоставимых более ранних свидетельств для вывода об изменении.',
          'uk':'Недостатньо порівнянних попередніх свідчень для висновку про зміну.',
          'en':'There is insufficient comparable earlier evidence to establish a change.'}[language]
    for item in result.get('dynamics',[]):
        def times(ids):
            return [r[0] for r in repo.db.execute('SELECT timestamp FROM messages WHERE id IN ('+','.join('?' for _ in ids)+')',ids)]
        before,after=times(item['earlier_ids']),times(item['current_ids'])
        if not before or not after or any(t is None for t in before+after) or max(before)>=min(after):
            item['statement']=note
            item['earlier_ids']=[]
            warnings.append('dynamic_claim_replaced_with_temporal_uncertainty')
    return warnings
