"""Bounded, deterministic reduction; every leaf remains available with provenance."""
import json
import hashlib
import copy
from app.database.repository import dump
from app.llm.model_manager import prompt
from app.llm.response_validator import AnalysisResult11, model_schema, references, validate_response
from .language import generate
from .context_memory import ground_dynamics
from app.importers.attribution import for_message
from .attribution_review import state

def compact(result):
    # Explicit lossy projection for bounded hierarchy; full results stay in SQLite.
    observations = result.get('observations', [])[:1]
    hypotheses = result.get('hypotheses', [])[:1]
    return {'observations': copy.deepcopy(observations), 'hypotheses': copy.deepcopy(hypotheses),
            'unknowns': result.get('unknowns', [])[:1],
            'compression': 'selected complete fields; omissions explicit; originals in DB',
            'omitted_observations': max(0, len(result.get('observations', [])) - 1),
            'omitted_hypotheses': max(0, len(result.get('hypotheses', [])) - 1)}

def review_for(repo, target):
    review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + target,)).fetchone()
    if not review:
        return {'status': 'not_reviewed'}
    value = json.loads(review[0])
    return {'assessments': value['assessments'], 'unknowns': value['unknowns'][:1], 'review_is_compressed': True}

def get_node(repo, key):
    if key.startswith('e:'):
        eid = int(key[2:])
        row = repo.db.execute('SELECT result FROM episode_results WHERE episode_id=?', (eid,)).fetchone()
        value = compact(json.loads(row[0]))
        value['review'] = review_for(repo, str(eid))
        period = repo.db.execute('SELECT period_key FROM episodes WHERE id=?', (eid,)).fetchone()[0]
        return {'key': key, 'period': period, 'result': value, 'attribution_review':state(repo,'episode',eid)}
    row = repo.db.execute('SELECT result,period_key,coverage FROM period_results WHERE result_key=?', (key,)).fetchone()
    value = compact(json.loads(row['result']))
    value['review'] = review_for(repo, key)
    return {'key': key, 'period': row['period_key'], 'result': value, 'attribution_review':state(repo,'period',key)}

def payload_for(repo, spec):
    nodes = [get_node(repo, k) for k in spec['sources']]
    for node in nodes:
        ids=sorted(references(node['result']))[:4]
        rows=repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id IN ('+','.join('?' for _ in ids)+')',ids)
        node['original_evidence']=[dict(id=r['id'],text=r['text'] if len(r['text'].encode())<=400 else None,
                                        excerpt_omitted=len(r['text'].encode())>400,
                                        timestamp=r['timestamp'],**for_message(repo,r)) for r in rows]
        node['evidence_is_bounded']=True
    return {'period': spec['period'], 'coverage': spec['coverage'], 'children': nodes}

def fit_payload(payload, byte_budget):
    value = copy.deepcopy(payload)
    shortened = False
    for limit in (100, 80, 60, 40, 20):
        if len(dump(value).encode()) <= byte_budget:
            return value, shortened
        def shrink(node, field=None):
            if isinstance(node, dict):
                return {k: shrink(v, k) for k, v in node.items()}
            if isinstance(node, list):
                return [shrink(v, field) for v in node]
            if isinstance(node, str) and field in ('statement', 'rationale', 'alternatives', 'unknowns'):
                return '[omitted: read source]' if len(node) > limit else node
            return node
        value = shrink(value)
        shortened = True
    if len(dump(value).encode()) > byte_budget:
        raise ValueError('context_budget_exceeded')
    return value, shortened

def analyze(repo, spec, config, client, kind='period'):
    system, version = prompt(kind, config.analysis_language)
    schema = model_schema(AnalysisResult11)
    payload, shortened = fit_payload(payload_for(repo, spec), client.budget(system, schema))
    allowed = set()
    for node in payload['children']:
        allowed.update(references(node['result']))
        review = node['result'].get('review', {})
        allowed.update(references(review))
    result, metrics, seconds, language_warnings = generate(client, system, payload, schema, config, allowed)
    language_warnings += ground_dynamics(repo, result, config.analysis_language)
    return {'result': result, 'metrics': metrics, 'seconds': seconds, 'prompt_version': version,
            'schema_sha256': hashlib.sha256(dump(schema).encode()).hexdigest(),
            'input_bytes': len(dump(payload).encode()), 'message_ids': sorted(allowed),
            'warnings': ['hierarchical_summary_is_lossy', 'same_model_validation_limits'] + language_warnings + (['summary_projection_reduced_to_fit_context'] if shortened else [])}
