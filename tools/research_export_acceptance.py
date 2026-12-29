"""Deployment acceptance on explicitly synthetic storage only. Never calls LLM."""
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile


def compatibility(code,require_schema4=False):
    sys.path.insert(0, str(Path(code).resolve()))
    import inspect
    from app import __version__
    from app.database.repository import Repository
    from app.web.security import LocalSecurity
    from app.desktop.ollama_owner import verify_owner
    from app.llm.response_validator import AnalysisResult, AnalysisResult11
    if require_schema4:
        import re
        from app.database.schema import SCHEMA
        if not re.search(r'PRAGMA\s+user_version\s*=\s*4\b',SCHEMA):
            raise ValueError('hotfix112_existing_schema4_code_required')
    if __version__ not in ('1.1.1','1.1.2') or 'readonly' not in inspect.signature(Repository).parameters:
        raise ValueError('research_incompatible_installation')
    if not all((LocalSecurity, verify_owner, AnalysisResult, AnalysisResult11)):
        raise ValueError('research_incompatible_api')
    import ssl, sqlite3, fastapi, pydantic
    if sys.version_info[:2] != (3, 11) or int(pydantic.__version__.split('.')[0]) != 2:
        raise ValueError('research_incompatible_runtime')
    return {'compatible': True, 'version': __version__, 'python': sys.version.split()[0]}


def synthetic_signature(config):
    if config.mode != 'synthetic': raise ValueError('research_acceptance_must_be_synthetic')
    from app.database.repository import Repository
    repo = Repository(config.db, readonly=True)
    try:
        h = hashlib.sha256()
        for line in repo.db.iterdump(): h.update(line.encode('utf-8'))
        return h.hexdigest()
    finally:
        repo.close()


def prepare(config):
    if config.mode != 'synthetic': raise ValueError('research_acceptance_must_be_synthetic')
    from app.database.repository import Repository, dump, now
    from app.llm.response_validator import AnalysisResult, AnalysisResult11
    from app.web.service import ResearchService
    repo = Repository(config.db)
    try:
        if repo.db.execute("SELECT count(*) FROM messages WHERE kind='message'").fetchone()[0] != 15:
            raise ValueError('research_unexpected_synthetic_fixture')
        episodes = list(repo.db.execute('SELECT id FROM episodes ORDER BY id LIMIT 2'))
        if len(episodes) != 2 or repo.db.execute('SELECT count(*) FROM episode_results').fetchone()[0]:
            raise ValueError('research_fixture_must_be_fresh')
        with repo.db:
            repo.db.execute("UPDATE messages SET text='ну да, опять слона из мухи :)' WHERE kind='message'")
            for index, row in enumerate(episodes):
                eid = row[0]
                mid = repo.db.execute('SELECT min(message_id) FROM episode_messages WHERE episode_id=?', (eid,)).fetchone()[0]
                result = {'observations': [{'dimension':'support','statement':'предложен разговор с учётом отказа','message_ids':[mid]}],
                          'hypotheses': [{'statement':'возможна попытка сохранить контакт','supporting_ids':[mid],
                                          'contradicting_ids':[], 'alternatives':['возможна обычная вежливость'],
                                          'confidence':'low','rationale':'внешний контекст неизвестен'}],
                          'unknowns':['обстоятельства вне чата неизвестны'], 'limitations':['только синтетическая фикстура']}
                version = 'v1' if index == 0 else 'v1.1'
                parameters = {} if index == 0 else {'analysis_language':'ru','application_version':'1.1.1','schema_sha256':'b'*64}
                if index:
                    result.update(narrative='вывод ограничен сохранённым эпизодом', dynamics=[], context_facts=[])
                (AnalysisResult if index == 0 else AnalysisResult11).model_validate(result)
                job = repo.db.execute("SELECT id FROM analysis_jobs WHERE kind='episode' AND target=?", (str(eid),)).fetchone()[0]
                run = repo.db.execute('''INSERT INTO model_runs(job_id,model,digest,prompt_version,parameters,processed_at,status,seconds,input_bytes,metrics)
                    VALUES (?,?,?,?,?,?,'completed',0,0,'{}')''', (job,'synthetic-saved-result','a'*64,version+':synthetic',dump(parameters),now())).lastrowid
                repo.db.execute('INSERT INTO episode_results VALUES (?,?,?,?,?)', (eid,run,dump(result),dump([mid]),'[]'))
                repo.db.execute("UPDATE analysis_jobs SET status='completed' WHERE id=?", (job,))
                h = result['hypotheses'][0]
                hid = repo.db.execute('INSERT INTO hypotheses(run_id,statement,details) VALUES (?,?,?)', (run,h['statement'],dump(h))).lastrowid
                repo.db.execute("INSERT INTO evidence VALUES (?,?,'support')", (hid,mid))
    finally:
        repo.close()
    # Match the normal synthetic startup checkpoint before taking the signature.
    ResearchService(config).initialize()
    return {'prepared': True, 'synthetic_only': True, 'analyzed_episodes': 2,
            'families':['v1','v1.1'], 'llm_calls':0}


def verify_api(request, fetch_zip):
    """Callbacks use only the authenticated local synthetic server."""
    status = request('/api/research/drafts', {'quotes':True,'mode':'extended','anonymization':'reviewed_terms'})
    prefix = '/api/research/' + status['draft_id']
    manifest = status['manifest']
    if manifest['processing_status'] != 'partial_or_empty' or not manifest['mixed_schema_warning']:
        raise ValueError('research_partial_or_mixed_metadata_missing')
    if set(manifest['schema_families']) != {'v1','v1.1'}: raise ValueError('research_schema_versions_lost')
    claims, evidence = [], []
    for section, pages in status['preview_pages'].items():
        for page in range(1, pages + 1):
            p = request(prefix + f'/preview?section={section}&page={page}')
            if section == 'claims': claims.extend(p['data'])
            if section == 'evidence': evidence.extend(p['data'])
            request(prefix + '/review', {'section':section,'page':page,'digest':p['review_digest']})
    versions = {c['provenance']['prompt_version'] for c in claims}
    if versions != {'v1:synthetic','v1.1:synthetic'}: raise ValueError('research_prompt_metadata_lost')
    for c in claims:
        p = c['provenance']
        if p['schema_family']=='v1' and (p['language']!='unknown' or p['application_version']!='not_recorded'):
            raise ValueError('research_legacy_metadata_invented')
        if p['schema_family']=='v1.1' and (p['language']!='ru' or p['schema_sha256']!='b'*64):
            raise ValueError('research_v1_1_metadata_lost')
    if not evidence: raise ValueError('research_missing_synthetic_quotes')
    for q in evidence:
        if q['text'] != 'ну да, опять слона из мухи :)': raise ValueError('research_quote_mismatch')
        if not request(prefix + '/source/' + q['id'])['message_ids']: raise ValueError('research_local_source_failed')
    quotes=request(prefix+'/quotes?page=1&status=all')
    if not quotes['data']:raise ValueError('research_quote_review_missing')
    for quote in quotes['data']:
        request(prefix+'/quotes/'+quote['id']+'/review',{'digest':quote['review_digest']})
    request(prefix + '/release', {'sha256':status['sha256'],'confirmed':True})
    payload = fetch_zip(prefix + '/download')
    from app.reporting.research_export import FILES
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if set(archive.namelist()) != set(FILES) or archive.testzip() is not None:
            raise ValueError('research_zip_allowlist_failed')
        final = json.loads(archive.read('manifest.json'))
        for name, expected in final['checksums'].items():
            if hashlib.sha256(archive.read(name)).hexdigest() != expected: raise ValueError('research_zip_checksum_failed')
        for q in [json.loads(line) for line in archive.read('evidence.jsonl').splitlines()]:
            if q.get('quote_policy') != 'verbatim_unchanged' or not q['source_ref'].startswith('rda-local:'):
                raise ValueError('research_quote_provenance_failed')
    return {'passed':True,'synthetic_only':True,'mixed_versions_preserved':True,
            'partial_coverage_labeled':True,'local_sources_resolved':True,
            'zip_allowlist_and_checksums':True,'llm_calls':0}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--compat-code', required=True)
    parser.add_argument('--require-schema4-code',action='store_true')
    args = parser.parse_args()
    try:
        print(json.dumps(compatibility(args.compat_code,args.require_schema4_code)))
    except Exception:
        print(json.dumps({'compatible':False,'error':'research_incompatible_installation'}))
        raise SystemExit(1)
