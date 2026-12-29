import hashlib
import json
import time
from app.importers.attribution import POLICY as ATTRIBUTION_POLICY
from app.analysis import episode_analyzer, hypothesis_validator, period_analyzer, global_analyzer
from app.database.repository import dump, now
from app.llm.model_manager import prompt
from app.llm.response_validator import AnalysisResult11, model_schema
from .checkpoint import recover
from app import __version__

SAFE_ERRORS = {'invalid_model_json', 'unavailable_evidence_reference', 'context_only_observation',
               'analysis_language_mismatch', 'context_fact_without_current_evidence',
               'analysis_narrative_incomplete',
               'ollama_wrong_windows_account', 'ollama_owner_not_verified',
               'context_only_hypothesis', 'incomplete_hypothesis_review', 'review_without_support',
               'truncated_model_response', 'ollama_unavailable_or_timeout', 'context_budget_exceeded',
               'context_capacity_not_verified', 'validation_context_too_large', 'model_result_too_large',
               'episode_requires_split'}

def dependencies_ready(repo,job):
    if job['kind'] in ('episode','episode_recheck'):return True
    if job['kind']=='validation':
        key='e:'+job['target'] if job['target'].isdigit() else job['target']
    else:
        spec=repo.get_checkpoint('spec:'+job['target'],{})
        return bool(spec.get('sources')) and all(node_ready(repo,key) for key in spec['sources'])
    return node_ready(repo,key,review=False)

def node_ready(repo,key,review=True,seen=None):
    seen=set() if seen is None else seen
    if key in seen:return False
    seen=seen|{key}
    target=key[2:] if key.startswith('e:') else key
    if key.startswith('e:'):
        exists=repo.db.execute('SELECT 1 FROM episode_results WHERE episode_id=?',(target,)).fetchone()
        bad=repo.db.execute("SELECT 1 FROM analysis_jobs WHERE target=? AND ((kind='episode' AND status!='completed') OR (kind='episode_recheck' AND status IN ('pending','running','failed'))) LIMIT 1",(target,)).fetchone()
    else:
        exists=repo.db.execute('SELECT 1 FROM period_results WHERE result_key=?',(target,)).fetchone()
        bad=repo.db.execute("SELECT 1 FROM analysis_jobs WHERE target=? AND kind IN ('period','global') AND status!='completed' LIMIT 1",(target,)).fetchone()
        spec=repo.get_checkpoint('spec:'+target,{})
        if spec and not all(node_ready(repo,k,seen=seen) for k in spec['sources']):return False
    if review and repo.db.execute("SELECT 1 FROM analysis_jobs WHERE kind='validation' AND target=? AND status!='completed'",(target,)).fetchone():return False
    return bool(exists) and not bad

def split_episode(repo, eid):
    rows = list(repo.db.execute('SELECT em.*,m.text FROM episode_messages em JOIN messages m ON m.id=em.message_id WHERE episode_id=? ORDER BY m.timestamp IS NULL,m.timestamp,m.id,span_start', (eid,)))
    if len(rows) == 1 and rows[0]['span_end'] - rows[0]['span_start'] <= 32:
        return False
    old = repo.db.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
    with repo.db:
        part = repo.db.execute('SELECT max(part)+1 FROM episodes WHERE parent_key=?', (old['parent_key'],)).fetchone()[0]
        new_id = repo.db.execute('INSERT INTO episodes(parent_key,part,period_key,reason,byte_size) VALUES (?,?,?,?,0)',
                                (old['parent_key'], part, old['period_key'], 'adaptive_context_split')).lastrowid
        if len(rows) > 1:
            for row in rows[len(rows) // 2:]:
                repo.db.execute('UPDATE episode_messages SET episode_id=? WHERE episode_id=? AND message_id=? AND span_start=?',
                                (new_id, eid, row['message_id'], row['span_start']))
        else:
            row = rows[0]
            mid = (row['span_start'] + row['span_end']) // 2
            repo.db.execute('UPDATE episode_messages SET span_end=? WHERE episode_id=?', (mid, eid))
            repo.db.execute('INSERT INTO episode_messages VALUES (?,?,?,?)', (new_id, row['message_id'], mid, row['span_end']))
        for target in (eid, new_id):
            size = sum(len(r['text'][r['span_start']:r['span_end']].encode()) + 120 for r in repo.db.execute('SELECT em.*,m.text FROM episode_messages em JOIN messages m ON m.id=em.message_id WHERE episode_id=?', (target,)))
            repo.db.execute('UPDATE episodes SET byte_size=? WHERE id=?', (size, target))
        repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('episode',?)", (str(new_id),))
    return True

def coverage(repo, period=None):
    where, args = ('WHERE e.period_key=?', (period,)) if period else ('', ())
    total = repo.db.execute('SELECT count(*) FROM episodes e ' + where, args).fetchone()[0]
    complete = repo.db.execute('SELECT count(*) FROM episodes e JOIN episode_results r ON r.episode_id=e.id ' + where, args).fetchone()[0]
    owned = repo.db.execute('SELECT count(DISTINCT em.message_id) FROM episodes e JOIN episode_messages em ON em.episode_id=e.id ' + where, args).fetchone()[0]
    # A message split across fragments is complete only after ALL owning episodes succeed.
    incomplete = repo.db.execute('SELECT count(DISTINCT em.message_id) FROM episodes e JOIN episode_messages em ON em.episode_id=e.id LEFT JOIN episode_results r ON r.episode_id=e.id ' + (where + ' AND ' if where else 'WHERE ') + 'r.episode_id IS NULL', args).fetchone()[0]
    return {'total_episodes': total, 'analyzed_episodes': complete, 'total_messages': owned,
            'fully_analyzed_messages': owned - incomplete, 'scope': period or 'whole_archive',
            'representativeness': 'coverage_is_not_quality_or_representativeness'}

def _plan_level(repo, keys, period, kind, level, config, client, scope=None):
    system, _ = prompt(kind, config.analysis_language)
    budget = client.budget(system, model_schema(AnalysisResult11))
    base_coverage = coverage(repo, period if kind == 'period' else None)
    if scope:
        from .scope import scoped_coverage
        base_coverage = scoped_coverage(repo, scope)
        base_coverage['summary_period'] = period
        base_coverage['period_grouping'] = 'episode_start_date'
    groups = []
    group = []
    def fits(items):
        trial = {'period': period, 'sources': items,
                 'coverage': {**base_coverage, 'node_sources': len(items), 'available_sources_this_level': len(keys),
                              'entire_scope_at_this_level': len(items) == len(keys)}}
        try:
            period_analyzer.fit_payload(period_analyzer.payload_for(repo, trial), budget)
            return True
        except ValueError:
            return False
    for key in keys:
        if not fits(group + [key]) and group:
            groups.append(group)
            group = []
        group.append(key)
        if not fits(group):
            raise ValueError('summary_node_exceeds_context_increase_num_ctx')
    if group:
        groups.append(group)
    if len(keys) > 1 and len(groups) == len(keys):
        raise ValueError('summary_cannot_reduce_in_context_increase_num_ctx')
    result_keys = []
    with repo.db:
        for group in groups:
            key = f'{kind}:{period}:L{level}:' + hashlib.sha256(dump(group).encode()).hexdigest()[:16]
            if scope:
                key = 'scope:' + scope['id'] + ':' + key
            spec = {'key': key, 'period': period, 'sources': group, 'level': level,
                    'coverage': {**base_coverage, 'node_sources': len(group), 'available_sources_this_level': len(keys),
                                 'entire_scope_at_this_level': len(group) == len(keys)}}
            repo.checkpoint('spec:' + key, spec)
            repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES (?,?) ON CONFLICT(kind,target) DO UPDATE SET status='pending',error_code=NULL WHERE analysis_jobs.status='stale'", (kind, key))
            result_keys.append(key)
    return result_keys

def advance_hierarchy(repo, config, client):
    """Plan a level only after every dependency is committed. No silently skipped leaves."""
    if repo.db.execute("SELECT count(*) FROM analysis_jobs WHERE kind IN ('episode','validation') AND status!='completed'").fetchone()[0]:
        return False
    if not repo.counts()['episode_results']:
        return False
    roots = []
    periods = [r[0] for r in repo.db.execute('SELECT DISTINCT period_key FROM episodes ORDER BY period_key')]
    for period in periods:
        keys = ['e:' + str(r[0]) for r in repo.db.execute('SELECT e.id FROM episodes e JOIN episode_messages em ON em.episode_id=e.id JOIN messages m ON m.id=em.message_id WHERE period_key=? GROUP BY e.id ORDER BY min(m.timestamp),min(m.id),min(em.span_start)', (period,))]
        level = 0
        while True:
            planned = _plan_level(repo, keys, period, 'period', level, config, client)
            if any(not repo.db.execute('SELECT 1 FROM period_results WHERE result_key=?', (k,)).fetchone() for k in planned):
                return True
            if len(planned) == 1:
                roots.append(planned[0])
                with repo.db:
                    repo.checkpoint('period_root:' + period, planned[0])
                break
            keys, level = planned, level + 1
    keys, level = roots, 0
    while True:
        planned = _plan_level(repo, keys, 'all', 'global', level, config, client)
        if any(not repo.db.execute('SELECT 1 FROM period_results WHERE result_key=?', (k,)).fetchone() for k in planned):
            return True
        if len(planned) == 1:
            with repo.db:
                repo.checkpoint('global_root', planned[0])
            return False
        keys, level = planned, level + 1

def save_success(repo, job, result, config, client):
    # The run, structured result, evidence, checkpoint and completed status commit together.
    with repo.db:
        rid = repo.db.execute('INSERT INTO model_runs(job_id,model,digest,prompt_version,parameters,processed_at,status,seconds,input_bytes,metrics) VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (job['id'], config.model, client.digest or 'no_model_call', result['prompt_version'], dump({**client.parameters(), 'analysis_language': config.analysis_language, 'application_version': __version__, 'schema_sha256': result.get('schema_sha256'), 'attribution_policy': ATTRIBUTION_POLICY}), now(), 'completed', result['seconds'], result['input_bytes'], dump(result['metrics']))).lastrowid
        if job['kind'] in ('episode','episode_recheck'):
            eid = int(job['target'])
            if job['kind']=='episode_recheck':
                from app.analysis.attribution_review import archive_before_replace
                archive_before_replace(repo,eid)
            repo.db.execute('INSERT INTO episode_results VALUES (?,?,?,?,?)', (eid, rid, dump(result['result']), dump(result['message_ids']), dump(result['warnings'])))
            from app.analysis.context_memory import save as save_context
            save_context(repo, rid, eid, result['result'], config.analysis_language)
            repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('validation',?) ON CONFLICT(kind,target) DO UPDATE SET status='pending',error_code=NULL WHERE analysis_jobs.status='stale'", (job['target'],))
            repo.db.execute("UPDATE attribution_reviews SET status='rechecked_pending_validation' WHERE kind='episode' AND target=? AND reason='analysis_reset_pending'",(job['target'],))
            if job['kind']=='episode_recheck':
                repo.db.execute("UPDATE analysis_jobs SET status='pending',error_code=NULL WHERE kind='validation' AND target=?",(job['target'],))
        else:
            if job['kind'] == 'validation':
                key, level = 'v:' + job['target'], -1
                if job['target'].isdigit():
                    period = repo.db.execute('SELECT period_key FROM episodes WHERE id=?', (int(job['target']),)).fetchone()[0]
                    sources, cov = ['e:' + job['target']], coverage(repo, period)
                else:
                    parent = repo.db.execute('SELECT period_key,coverage FROM period_results WHERE result_key=?', (job['target'],)).fetchone()
                    period, sources, cov = parent['period_key'], [job['target']], json.loads(parent['coverage'])
            else:
                spec = repo.get_checkpoint('spec:' + job['target'])
                key, level, period, sources, cov = spec['key'], spec['level'], spec['period'], spec['sources'], spec['coverage']
            repo.db.execute('INSERT INTO period_results VALUES (?,?,?,?,?,?,?,?)', (key, level, period, rid, dump(result['result']), dump(sources), dump(cov), dump(result['warnings'])))
            if job['kind']=='validation' and job['target'].isdigit():
                # A completed critical pass is recorded, not a guarantee of truth.
                repo.db.execute("UPDATE attribution_reviews SET status='resolved' WHERE kind='episode' AND target=? AND status='rechecked_pending_validation'",(job['target'],))
            if job['kind']=='validation':
                repo.db.execute("UPDATE attribution_reviews SET status='resolved' WHERE kind='period' AND target=?",(key,))
            if job['kind'] != 'validation':
                repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('validation',?) ON CONFLICT(kind,target) DO UPDATE SET status='pending',error_code=NULL WHERE analysis_jobs.status='stale'", (key,))
        for h in result['result'].get('hypotheses', []):
            hid = repo.db.execute('INSERT INTO hypotheses(run_id,statement,details) VALUES (?,?,?)', (rid, h['statement'], dump(h))).lastrowid
            for polarity, field in (('support', 'supporting_ids'), ('contradiction', 'contradicting_ids')):
                repo.db.executemany('INSERT OR IGNORE INTO evidence VALUES (?,?,?)', [(hid, mid, polarity) for mid in h[field]])
        repo.db.execute("UPDATE analysis_jobs SET status='completed',finished_at=?,error_code=NULL WHERE id=?", (now(), job['id']))
        repo.checkpoint('last_completed_job', job['id'])
        rate = repo.get_checkpoint('speed', {})
        if result['seconds'] > 0:
            old = rate.get(job['kind'], {'seconds': result['seconds'], 'bytes': result['input_bytes']})
            rate[job['kind']] = {'seconds': 0.7 * old['seconds'] + 0.3 * result['seconds'],
                                 'bytes': 0.7 * old['bytes'] + 0.3 * result['input_bytes']}
            repo.checkpoint('speed', rate)

def run(repo, config, client, minutes, clock=time.monotonic, on_progress=None, should_stop=None, scope=None, only_episode_ids=None, selected_kind='episode_recheck'):
    if not 0 < minutes <= 1440:
        raise ValueError('minutes_must_be_positive_and_at_most_1440')
    if only_episode_ids is not None:
        if scope or not only_episode_ids or len(only_episode_ids)>100 or selected_kind not in ('episode','episode_recheck'):
            raise ValueError('select_between_1_and_100_affected_episodes')
        only_episode_ids=sorted(set(int(e) for e in only_episode_ids))
    deadline = clock() + minutes * 60
    recover(repo)
    if scope:
        from .scope import install_scope, job_filter, advance_scoped, scoped_coverage
        install_scope(repo, scope)
    with repo.db:
        repo.checkpoint('last_session_minutes', minutes)
        # One controlled retry of pre-hotfix failures; future resumes never spin on them.
        if repo.get_checkpoint('language_queue_policy')!='v1.1.2':
            repo.db.execute("UPDATE analysis_jobs SET status='pending' WHERE status='failed' AND error_code='analysis_language_mismatch'")
            repo.checkpoint('language_queue_policy','v1.1.2')
        # One new attempt per invocation; repeated failures cannot spin indefinitely.
        if only_episode_ids:
            marks=','.join('?' for _ in only_episode_ids)
            repo.db.execute("UPDATE analysis_jobs SET status='pending' WHERE status='failed' AND coalesce(error_code,'')!='analysis_language_mismatch' AND kind IN (?,'validation') AND target IN ("+marks+')',(selected_kind,*tuple(str(e) for e in only_episode_ids)))
        elif scope:
            for kind in ('episode', 'validation', 'period'):
                extra, args = job_filter(kind, scope)
                repo.db.execute("UPDATE analysis_jobs SET status='pending' WHERE status='failed' AND coalesce(error_code,'')!='analysis_language_mismatch' AND kind=?" + extra, (kind, *args))
        else:
            repo.db.execute("UPDATE analysis_jobs SET status='pending' WHERE status='failed' AND coalesce(error_code,'')!='analysis_language_mismatch'")
    completed = 0
    stopped = 'deadline'
    while clock() < deadline:
        if should_stop and should_stop():
            stopped = 'stopped_by_user'
            break
        if scope:
            install_scope(repo, scope)  # Includes children created by adaptive splitting.
        job = None
        for kind in ((selected_kind,'validation') if only_episode_ids else ('episode', 'validation', 'period', 'global')):
            extra, args = (' AND target IN ('+','.join('?' for _ in only_episode_ids)+')',tuple(str(e) for e in only_episode_ids)) if only_episode_ids else (job_filter(kind, scope) if scope else ('', ()))
            job = next((candidate for candidate in repo.db.execute("SELECT * FROM analysis_jobs WHERE status='pending' AND kind=?" + extra + ' ORDER BY id', (kind, *args)) if dependencies_ready(repo,candidate)),None)
            if job:
                break
        if not job:
            if repo.db.execute("SELECT 1 FROM analysis_jobs WHERE status='failed' AND error_code='analysis_language_mismatch' LIMIT 1").fetchone():
                stopped='language_jobs_need_review'
                break
            if only_episode_ids:
                stopped='selected_episodes_complete'
                break
            if scope:
                if advance_scoped(repo, config, client, scope):
                    continue
                stopped = 'scope_complete' if repo.db.execute('SELECT count(*) FROM selected_episodes').fetchone()[0] else 'no_episodes'
                break
            if repo.db.execute("SELECT count(*) FROM analysis_jobs WHERE status='failed'").fetchone()[0]:
                stopped = 'failed_jobs_need_resume'
                break
            if not advance_hierarchy(repo, config, client):
                stopped = 'complete' if repo.get_checkpoint('global_root') else 'no_episodes'
                break
            continue
        remaining = deadline - clock()
        speed = repo.get_checkpoint('speed', {}).get(job['kind'])
        estimated = speed['seconds'] if speed else 30.0
        if job['kind'] == 'episode':
            size = repo.db.execute('SELECT byte_size FROM episodes WHERE id=?', (int(job['target']),)).fetchone()[0]
            if speed:
                estimated *= 0.65 + 0.35 * size / max(1, speed['bytes'])
            # Adapt the next unfinished episode to measured throughput and remaining time.
            if not only_episode_ids and remaining < estimated * 1.15 and remaining > max(8, estimated * 0.65) and split_episode(repo, int(job['target'])):
                continue
        if remaining < max(1, estimated * 1.15):
            stopped = 'insufficient_time_for_next_job'
            break
        if clock() >= deadline or (should_stop and should_stop()):
            if should_stop and should_stop():
                stopped = 'stopped_by_user'
            break
        with repo.db:
            repo.db.execute("UPDATE analysis_jobs SET status='running',attempts=attempts+1,started_at=? WHERE id=?", (now(), job['id']))
        try:
            client.retry_allowed=lambda: clock()<deadline and not (should_stop and should_stop())
            if job['kind'] in ('episode','episode_recheck'):
                result = episode_analyzer.analyze(repo, int(job['target']), config, client)
            elif job['kind'] == 'validation':
                result = hypothesis_validator.analyze(repo, job['target'], config, client)
            else:
                spec = repo.get_checkpoint('spec:' + job['target'])
                result = (period_analyzer if job['kind'] == 'period' else global_analyzer).analyze(repo, spec, config, client)
            save_success(repo, job, result, config, client)
            completed += 1
            if on_progress:
                on_progress({'completed_in_session': completed, 'kind': job['kind'], 'job_id': job['id']})
        except (KeyboardInterrupt, SystemExit):
            with repo.db:
                repo.db.execute("UPDATE analysis_jobs SET status='pending',error_code='interrupted' WHERE id=?", (job['id'],))
            stopped = 'interrupted'
            break
        except Exception as error:
            if type(error) is ValueError and str(error)=='session_deadline_before_retry':
                with repo.db:repo.db.execute("UPDATE analysis_jobs SET status='pending',error_code='retry_deferred_by_deadline' WHERE id=?",(job['id'],))
                stopped='deadline'
                break
            code = str(error) if type(error) is ValueError and str(error) in SAFE_ERRORS else 'analysis_failed_safely'
            if code == 'episode_requires_split' and not only_episode_ids and split_episode(repo, int(job['target'])):
                with repo.db:
                    repo.db.execute("UPDATE analysis_jobs SET status='pending' WHERE id=?", (job['id'],))
                continue
            with repo.db:
                repo.db.execute("UPDATE analysis_jobs SET status='failed',error_code=?,finished_at=? WHERE id=?", (code, now(), job['id']))
                version = prompt('episode' if job['kind']=='episode_recheck' else job['kind'], config.analysis_language)[1]
                repo.db.execute('INSERT INTO model_runs(job_id,model,digest,prompt_version,parameters,processed_at,status,seconds,input_bytes,metrics,error_code) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                                (job['id'], config.model, client.digest or 'unverified', version, dump({**client.parameters(), 'analysis_language': config.analysis_language, 'application_version': __version__}), now(), 'failed', getattr(error,'language_seconds',0), 0, dump(getattr(error,'language_metrics',{})), code))
            if code=='analysis_language_mismatch':
                if on_progress:on_progress({'completed_in_session':completed,'kind':job['kind'],'job_id':job['id'],'skipped_language':True})
                continue
            stopped = code
            break
    with repo.db:
        repo.checkpoint('last_session', {'completed': completed, 'stop_reason': stopped})
    return {'completed': completed, 'stop_reason': stopped, 'coverage': scoped_coverage(repo, scope) if scope else coverage(repo)}
