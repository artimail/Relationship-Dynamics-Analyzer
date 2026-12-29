import json
import hashlib
from app.database.repository import dump
from app.llm.model_manager import prompt
from app.llm.response_validator import AnalysisResult11, model_schema, validate_response
from app.segmentation.context_manager import episode_payload
from .context_memory import recall, ground_facts, ground_dynamics
from .language import generate

def prepare(repo, eid, config, client):
    system, version = prompt('episode', config.analysis_language)
    schema = model_schema(AnalysisResult11)
    payload = episode_payload(repo, eid, config)
    payload['history'] = recall(repo, eid)
    core = {m['id'] for m in payload['messages']}
    # Grammar constrains primary claims to core IDs; neighboring messages cannot
    # accidentally become a separate counted observation.
    schema['$defs']['Observation']['properties']['message_ids']['items']['enum'] = sorted(core)
    schema['$defs']['Hypothesis']['properties']['supporting_ids']['items']['enum'] = sorted(core)
    schema['$defs']['ContextFact']['properties']['message_ids']['items']['enum'] = sorted(core)
    schema['$defs']['Dynamic']['properties']['current_ids']['items']['enum'] = sorted(core)
    start = min((m['timestamp'] for m in payload['messages'] if m['timestamp']), default=None)
    earlier = []
    candidates = {m['id'] for m in payload['neighbor_context']}
    for fact in payload['history']:
        candidates.update(m['id'] for m in fact['evidence'])
    for mid in candidates:
        stamp = repo.db.execute('SELECT timestamp FROM messages WHERE id=?',(mid,)).fetchone()[0]
        if stamp and start and stamp < start:
            earlier.append(mid)
    if earlier:
        schema['$defs']['Dynamic']['properties']['earlier_ids']['items']['enum'] = sorted(earlier)
    else:
        schema['$defs']['Dynamic']['properties']['earlier_ids']['maxItems'] = 0
    budget = client.budget(system, schema)
    warnings = []
    while payload['history'] and len(dump(payload).encode()) > budget:
        payload['history'].pop(0)
        warnings.append('historical_context_omitted_for_budget')
    while payload['neighbor_context'] and len(dump(payload).encode()) > budget:
        payload['neighbor_context'].pop()
        if 'neighbor_context_reduced' not in warnings:
            warnings.append('neighbor_context_reduced')
    if len(dump(payload).encode()) > budget:
        raise ValueError('episode_requires_split')
    allowed = {m['id'] for m in payload['messages'] + payload['neighbor_context']}
    for fact in payload['history']:
        allowed.update(m['id'] for m in fact['evidence'])
    return system, version, schema, payload, allowed, core, warnings

def analyze(repo, eid, config, client):
    system, version, schema, payload, allowed, core, warnings = prepare(repo, eid, config, client)
    result, metrics, seconds, language_warnings = generate(client, system, payload, schema, config, allowed, core_ids=core)
    warnings += language_warnings
    grounded = ground_facts(repo, result['context_facts'])
    if len(grounded) != len(result['context_facts']):
        warnings.append('ungrounded_context_fact_discarded')
    result['context_facts'] = grounded
    warnings += ground_dynamics(repo, result, config.analysis_language)
    return {'result': result, 'metrics': metrics, 'seconds': seconds, 'prompt_version': version,
            'schema_sha256': hashlib.sha256(dump(schema).encode()).hexdigest(),
            'input_bytes': len(dump(payload).encode()), 'message_ids': sorted(allowed), 'warnings': warnings}
