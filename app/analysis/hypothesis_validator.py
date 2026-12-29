import json
import hashlib
from app.database.repository import dump
from app.llm.model_manager import prompt
from app.llm.response_validator import ValidationResult11, model_schema, validate_response, references
from app.segmentation.context_manager import episode_payload
from .language import generate
from app.importers.attribution import for_message
from .attribution_review import state

def analyze(repo, target, config, client):
    is_episode = str(target).isdigit()
    if is_episode:
        original = json.loads(repo.db.execute('SELECT result FROM episode_results WHERE episode_id=?', (int(target),)).fetchone()[0])
        context = episode_payload(repo, int(target), config)
    else:
        original = json.loads(repo.db.execute('SELECT result FROM period_results WHERE result_key=?', (target,)).fetchone()[0])
        rows = []
        for mid in sorted(references(original)):
            row = repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id=?', (mid,)).fetchone()
            rows.append({'id': mid, 'speaker': row['alias'] or 'unknown', 'text': row['text'][:200],
                         **for_message(repo, row),
                         'excerpt_incomplete': len(row['text']) > 200})
        context = {'messages': rows, 'neighbor_context': []}
    system, version = prompt('validation', config.analysis_language)
    schema = model_schema(ValidationResult11)
    payload = {'hypotheses': original['hypotheses'], 'observations': original['observations'], 'messages': context['messages'], 'neighbor_context': context['neighbor_context']}
    payload['previous_result_attribution_review']=state(repo,'episode' if is_episode else 'period',target)
    warnings = ['same_model_second_pass_not_independent_expert']
    while payload['neighbor_context'] and len(dump(payload).encode()) > client.budget(system, schema):
        payload['neighbor_context'].pop()
        warnings.append('neighbor_context_reduced')
    if not is_episode:
        warnings.append('aggregate_review_uses_bounded_original_excerpts')
        limit = 200
        while len(dump(payload).encode()) > client.budget(system, schema) and limit > 25:
            limit //= 2
            for row in payload['messages']:
                if len(row['text']) > limit:
                    row['text'] = row['text'][:limit]
                    row['excerpt_incomplete'] = True
    if len(dump(payload).encode()) > client.budget(system, schema):
        raise ValueError('validation_context_too_large')
    allowed = {m['id'] for m in payload['messages'] + payload['neighbor_context']}
    count = len(original['hypotheses'])
    schema['properties']['assessments'].update(minItems=count, maxItems=count)
    if count:
        schema['$defs']['Assessment']['properties']['hypothesis_index'].update(minimum=0, maximum=count-1)
    payload['hypotheses'] = [dict(h, hypothesis_index=i) for i, h in enumerate(original['hypotheses'])]
    for definition, fields in [('Assessment', ('supporting_ids','contradicting_ids')), ('Observation', ('message_ids',))]:
        for field in fields:
            schema['$defs'][definition]['properties'][field]['items']['enum'] = sorted(allowed)
    if not original['hypotheses'] and not original['observations']:
        note = {'ru': 'Нет наблюдений или гипотез для проверки.', 'uk': 'Немає спостережень або гіпотез для перевірки.', 'en': 'No observations or hypotheses to review.'}[config.analysis_language]
        result, metrics, seconds = {'assessments': [], 'unknowns': [note], 'narrative': note, 'fact_issues': []}, {'language': config.analysis_language}, 0.0
    else:
        result, metrics, seconds, language_warnings = generate(client, system, payload, schema, config, allowed, validation=True, hypothesis_count=len(original['hypotheses']))
        warnings += language_warnings
    return {'result': result, 'metrics': metrics, 'seconds': seconds, 'prompt_version': version,
            'schema_sha256': hashlib.sha256(dump(schema).encode()).hexdigest(),
            'input_bytes': len(dump(payload).encode()), 'message_ids': sorted(allowed), 'warnings': sorted(set(warnings))}
