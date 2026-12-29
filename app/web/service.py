import json
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from app.config import Config
from app.database.repository import Repository, dump, now
from app.privacy.runtime_guard import authorize_runtime
from app.scheduler.checkpoint import exclusive_lock, recover
from app.scheduler.job_manager import run, coverage, SAFE_ERRORS
from app.scheduler.scope import resolve_scope, scoped_coverage
from app.segmentation.episode_builder import build_episodes
from app.llm.ollama_client import OllamaClient
from app.importers.sender_mapping import HINTS as MAPPING_HINTS
from app.reporting.research_export import ERRORS as RESEARCH_ERRORS
from app.analysis.attribution_review import summary as attribution_summary
from app.analysis import result_reset

EDITABLE = ('analysis_language', 'model', 'num_ctx', 'num_predict', 'temperature', 'seed', 'request_timeout', 'overlap_messages')
SAFE = SAFE_ERRORS | RESEARCH_ERRORS | result_reset.ERRORS | set(MAPPING_HINTS) | {'another_rda_process_is_running', 'configured_local_model_not_installed',
    'remote_model_forbidden', 'local_weights_not_verified', 'invalid_context_configuration',
    'invalid_episode_size', 'invalid_scope', 'invalid_date_range', 'no_dated_messages',
    'no_episodes', 'summary_node_exceeds_context_increase_num_ctx', 'summary_cannot_reduce_in_context_increase_num_ctx',
    'no_previous_session', 'analysis_already_running', 'settings_locked_while_running',
    'manual_review_confirmation_required', 'draft_changed_review_again', 'shareable_export_rejected'}

def safe_error(error):
    return str(error) if type(error) is ValueError and str(error) in SAFE else 'operation_failed_no_private_details_logged'

class ResearchService:
    def __init__(self, config, client_factory=OllamaClient):
        self.config = config
        self.client_factory = client_factory
        self.mutex = threading.RLock()
        self.thread = None
        self.stop_event = threading.Event()
        self.state = {'active': False, 'stopping': False, 'completed': 0, 'error': None, 'operation': None}
        self.started = None

    @contextmanager
    def repo(self, readonly=True):
        authorize_runtime(self.config)
        repo = Repository(self.config.db, readonly=readonly)
        try:
            yield repo
        finally:
            repo.close()

    def initialize(self):
        authorize_runtime(self.config)
        self.config.validate().setup()
        with exclusive_lock(self.config.db.parent / '.runtime.lock'), self.repo(False) as repo:
            mode = repo.get_checkpoint('dataset_mode')
            if mode and mode != self.config.mode:
                raise ValueError('cannot_mix_private_and_synthetic_database')
            with repo.db:
                repo.checkpoint('dataset_mode', self.config.mode)
                repo.db.execute("UPDATE research_sessions SET status='interrupted',finished_at=?,stop_reason='process_interrupted' WHERE status='running'", (now(),))
            recover(repo)

    def effective_config(self):
        with self.repo() as repo:
            values = repo.get_checkpoint('web_settings', {})
        return replace(self.config, **{k: v for k, v in values.items() if k in EDITABLE}).validate()

    def snapshot(self):
        with self.mutex:
            value = dict(self.state)
            value['elapsed_seconds'] = round(time.monotonic() - self.started, 1) if self.started and value['active'] else value.get('elapsed_seconds', 0)
            return value

    def ollama(self):
        config = replace(self.effective_config(), request_timeout=4)
        client = self.client_factory(config)
        try:
            version = client.api('/api/version')['version']
            models = []
            for item in client.api('/api/tags').get('models', []):
                name = item.get('name', '')
                if item.get('size', 0) >= 1024 * 1024 and not item.get('remote_host') and not any(s in name.lower() for s in ('cloud', '://', '@')):
                    models.append({'name': name, 'size': item.get('size'), 'digest': item.get('digest')})
            return {'available': True, 'version': version, 'models': models, 'current_model': config.model}
        except Exception as error:
            return {'available': False, 'models': [], 'current_model': config.model, 'error': safe_error(error)}

    def settings(self):
        config = self.effective_config()
        return {**{k: getattr(config, k) for k in EDITABLE}, 'data_dir': str(config.data_dir),
                'reports_dir': str(config.reports_dir), 'mode': config.mode, 'period': config.period,
                'paths_read_only': True, 'privacy_authorized': True}

    def save_settings(self, values):
        with self.mutex:
            if self.state['active']:
                raise ValueError('settings_locked_while_running')
            config = replace(self.effective_config(), **values).validate()
            self.client_factory(replace(config, request_timeout=5)).ensure_local_model()
            with exclusive_lock(config.db.parent / '.runtime.lock'), self.repo(False) as repo, repo.db:
                repo.checkpoint('web_settings', {k: getattr(config, k) for k in EDITABLE})
        return self.settings()

    def start(self, request, resume=False):
        with self.mutex:
            if self.state['active']:
                raise ValueError('analysis_already_running')
            config = self.effective_config()
            with self.repo() as repo:
                if resume:
                    row = repo.db.execute('SELECT * FROM research_sessions ORDER BY id DESC LIMIT 1').fetchone()
                    reset=repo.get_checkpoint('analysis_reset_reanalysis')
                    if reset and reset['status']=='pending' and (not row or row['started_at']<=reset['created_at'] or json.loads(row['scope']).get('kind')=='episodes'):
                        scope=self._episode_scope(reset['episode_ids'],config.period)
                        minutes=request.get('minutes') or 15
                        config=replace(config,**reset['parameters']).validate()
                    elif not row:
                        raise ValueError('no_previous_session')
                    else:
                        scope = json.loads(row['scope'])
                        minutes = request.get('minutes') or row['minutes']
                        # Resume preserves the scope and model of the interrupted session.
                        config = replace(config, **json.loads(row['parameters'])).validate()
                else:
                    scope = resolve_scope(repo, request['scope'], request.get('start'), request.get('end'), request['aggregation'])
                    minutes = request['minutes']
            self.stop_event.clear()
            self.started = time.monotonic()
            self.state = {'active': True, 'stopping': False, 'completed': 0, 'error': None,
                          'operation': 'analysis', 'scope': scope, 'minutes': minutes, 'model': config.model}
            self.thread = threading.Thread(target=self._analyze, args=(config, scope, minutes), daemon=True, name='rda-research')
            self.thread.start()
            return self.snapshot()

    @staticmethod
    def _episode_scope(ids,aggregation):
        return {'kind':'episodes','episode_ids':ids,'start':None,'end':None,'aggregation':aggregation,
                'id':'reset-selection','boundary_policy':'explicit_ids_no_hierarchy_no_resegmentation'}

    def preview_reset(self,selection):
        with self.mutex:
            if self.state['active']: raise ValueError('analysis_already_running')
            config=self.effective_config()
            with self.repo() as repo:return result_reset.preview(repo,config,selection)

    def start_reset(self,selection,expected,confirmed,analyze_after=False,minutes=15):
        if not confirmed: raise ValueError('reset_confirmation_required')
        with self.mutex:
            if self.state['active']: raise ValueError('analysis_already_running')
            config=self.effective_config()
            self.stop_event.clear();self.started=time.monotonic()
            self.state={'active':True,'stopping':False,'completed':0,'error':None,'operation':'reset',
                        'phase':'preparing_backup','model':config.model}
            self.thread=threading.Thread(target=self._reset,args=(config,selection,expected,analyze_after,minutes),daemon=True,name='rda-reset')
            self.thread.start()
            return self.snapshot()

    def _reset(self,config,selection,expected,analyze_after,minutes):
        receipt=None;error=None
        try:
            with exclusive_lock(config.db.parent/'.runtime.lock'),self.repo(False) as repo:
                plan=result_reset.preview(repo,config,selection)
                if analyze_after and not plan['can_analyze_selected']: raise ValueError('reset_scope_too_large')
                def backed_up(backup):
                    with self.mutex:self.state.update(backup=backup,phase='resetting_derived_results')
                receipt=result_reset.perform(repo,config,selection,expected,True,self.stop_event.is_set,backed_up)
                with self.mutex:self.state.update(reset=receipt,phase='reset_complete')
            if analyze_after and not self.stop_event.is_set():
                scope=self._episode_scope(receipt['plan']['episode_ids'],config.period)
                with self.mutex:self.state.update(operation='analysis',scope=scope,minutes=minutes)
                self._analyze(config,scope,minutes)
                return
        except Exception as exc:error=safe_error(exc)
        with self.mutex:
            self.state.update(active=False,stopping=False,error=error,reset=receipt,
                elapsed_seconds=round(time.monotonic()-self.started,1),
                stop_reason=error or ('stopped_by_user' if self.stop_event.is_set() else 'reset_complete'))

    def _analyze(self, config, scope, minutes):
        sid = None
        final = {'stop_reason': 'operation_failed_no_private_details_logged', 'completed': 0}
        error_code = None
        try:
            with exclusive_lock(config.db.parent / '.runtime.lock'), self.repo(False) as repo:
                with repo.db:
                    sid = repo.db.execute("INSERT INTO research_sessions(started_at,status,model,minutes,scope,parameters) VALUES (?,'running',?,?,?,?)", (now(), config.model, minutes, dump(scope), dump({k: getattr(config, k) for k in EDITABLE}))).lastrowid
                try:
                    if scope['kind']!='episodes':build_episodes(repo, config)
                    if self.stop_event.is_set():
                        final = {'stop_reason': 'stopped_by_user', 'completed': 0}
                    else:
                        client = self.client_factory(config)
                        client.ensure_local_model()
                        # All/month uses the original global pipeline; ranged or weekly
                        # requests use its scoped variant and never claim a global conclusion.
                        engine_scope = None if scope['kind']=='episodes' or scope['kind'] == 'all' and scope['aggregation'] == config.period else scope
                        def progress(event):
                            elapsed = time.monotonic() - self.started
                            with repo.db:
                                repo.db.execute('UPDATE research_sessions SET completed=?,elapsed_seconds=? WHERE id=?', (event['completed_in_session'], elapsed, sid))
                            with self.mutex:
                                self.state.update(completed=event['completed_in_session'], current_kind=event['kind'], session_id=sid)
                        final = run(repo, config, client, minutes, on_progress=progress, should_stop=self.stop_event.is_set, scope=engine_scope,
                                    only_episode_ids=scope['episode_ids'] if scope['kind']=='episodes' else None,selected_kind='episode')
                        if final['stop_reason']=='selected_episodes_complete':
                            with repo.db:
                                reset=repo.get_checkpoint('analysis_reset_reanalysis')
                                if reset and reset['episode_ids']==scope['episode_ids']:
                                    reset['status']='complete';repo.checkpoint('analysis_reset_reanalysis',reset)
                        if final['stop_reason'] not in ('complete', 'scope_complete','selected_episodes_complete', 'deadline', 'insufficient_time_for_next_job', 'stopped_by_user', 'no_episodes'):
                            error_code = final['stop_reason']
                except Exception as error:
                    error_code = safe_error(error)
                finally:
                    elapsed = time.monotonic() - self.started
                    if error_code:
                        final['stop_reason'] = error_code
                        saved = repo.db.execute('SELECT completed FROM research_sessions WHERE id=?', (sid,)).fetchone()[0]
                        final['completed'] = max(final['completed'], saved)
                    with repo.db:
                        repo.db.execute('UPDATE research_sessions SET status=?,finished_at=?,elapsed_seconds=?,completed=?,stop_reason=?,error_code=? WHERE id=?',
                                        ('failed' if error_code else 'finished', now(), elapsed, final['completed'], final['stop_reason'], error_code, sid))
        except Exception as error:
            error_code = safe_error(error)
        finally:
            with self.mutex:
                self.state.update(active=False, stopping=False, error=error_code, elapsed_seconds=round(time.monotonic() - self.started, 1),
                                  completed=final['completed'], stop_reason=final['stop_reason'], session_id=sid)

    def stop(self):
        with self.mutex:
            self.stop_event.set()
            if self.state['active']:
                self.state['stopping'] = True
            return self.snapshot()

    def retry_language(self):
        with self.mutex:
            if self.state['active']:raise ValueError('analysis_already_running')
            config=self.effective_config()
            with exclusive_lock(config.db.parent/'.runtime.lock'),self.repo(False) as repo,repo.db:
                count=repo.db.execute("UPDATE analysis_jobs SET status='pending',error_code=NULL WHERE status='failed' AND error_code='analysis_language_mismatch'").rowcount
            return {'queued':count,'analysis_started':False}

    def join(self, timeout=310):
        self.stop()
        if self.thread:
            self.thread.join(timeout)

    def run_maintenance(self, kind, args=None):
        with self.mutex:
            if self.state['active']:
                raise ValueError('analysis_already_running')
            self.started = time.monotonic()
            self.state = {'active': True, 'stopping': False, 'completed': 0, 'error': None, 'operation': kind}
            self.thread = threading.Thread(target=self._maintenance, args=(kind, args or {}), daemon=True)
            self.thread.start()
            return self.snapshot()

    def _maintenance(self, kind, args):
        error_code = None
        try:
            config = self.effective_config()
            with exclusive_lock(config.db.parent / '.runtime.lock'), self.repo(False) as repo:
                if kind == 'import':
                    from app.importers.telegram_html import import_export
                    path = config.data_dir / ('synthetic/export' if config.mode == 'synthetic' else 'raw/Chat Export')
                    import_export(repo, path, config)
                    build_episodes(repo, config)
                elif kind == 'report':
                    from app.reporting.report_builder import build_report
                    build_report(repo, config)
                elif kind == 'release':
                    from app.reporting.exporter import release
                    latest=repo.get_checkpoint('analysis_reset_last')
                    draft=config.reports_dir/'shareable'/'DRAFT.shareable.json'
                    if latest and draft.is_file() and draft.stat().st_mtime<datetime.fromisoformat(latest['created_at']).timestamp():
                        raise ValueError('report_outdated_after_reset')
                    release(config.reports_dir / 'shareable', args['sha256'], args['confirmed'])
                else:
                    raise ValueError('invalid_operation')
        except Exception as error:
            error_code = safe_error(error)
        finally:
            with self.mutex:
                self.state.update(active=False, error=error_code, elapsed_seconds=round(time.monotonic() - self.started, 1))

    def dashboard(self):
        state = self.snapshot()
        config = self.effective_config()
        with self.repo() as repo:
            bounds = repo.db.execute("SELECT min(local_date),max(local_date),count(*) FROM messages WHERE kind='message'").fetchone()
            cov = coverage(repo)
            total = bounds[2]
            source_gaps = repo.db.execute("SELECT sum(timestamp IS NULL),sum(participant_id IS NULL) FROM messages WHERE kind='message'").fetchone()
            months = [dict(r) for r in repo.db.execute("SELECT substr(m.local_date,1,7) AS month,p.alias,count(*) AS count FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE kind='message' GROUP BY month,p.alias ORDER BY month")]
            errors = [dict(r) for r in repo.db.execute("SELECT id,kind,error_code FROM analysis_jobs WHERE status='failed' ORDER BY id DESC LIMIT 20")]
            speed = repo.get_checkpoint('speed', {})
            scoped = scoped_coverage(repo, state['scope']) if state.get('scope') else None
            estimate_cov = scoped or cov
            pending = estimate_cov['total_episodes'] - estimate_cov['analyzed_episodes']
            eta = round(pending * (speed['episode']['seconds'] + speed.get('validation', {}).get('seconds', 0))) if 'episode' in speed else None
            root = repo.get_checkpoint('global_root')
            global_row = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', (root,)).fetchone() if root else None
            recent = [dict(r) for r in repo.db.execute('SELECT id,started_at,status,completed,stop_reason,error_code,model,elapsed_seconds FROM research_sessions ORDER BY id DESC LIMIT 5')]
            attribution=attribution_summary(repo)
            last_reset=repo.get_checkpoint('analysis_reset_last')
            job_statistics=dict(repo.db.execute("SELECT coalesce(sum(status='completed'),0) successful,coalesce(sum(status='failed' AND error_code='analysis_language_mismatch'),0) skipped,coalesce(sum(status='failed'),0) requires_retry FROM analysis_jobs").fetchone())
            return {'job_statistics':job_statistics,'schema_version':repo.db.execute('PRAGMA user_version').fetchone()[0],
                    'mode': config.mode, 'messages': total, 'message_days': {'start': bounds[0], 'end': bounds[1]},
                    'coverage': cov, 'selected_coverage': scoped, 'months': months, 'state': state, 'model': state.get('model') if state.get('active') else config.model,
                    'eta_seconds': eta, 'eta_label': 'Remaining episodes and reviews only; summaries and retries add time.',
                    'errors': errors, 'warnings': repo.get_checkpoint('import', {}).get('warnings', []),
                    'missing_dates': source_gaps[0] or 0, 'unknown_senders': source_gaps[1] or 0,
                    'global_complete': bool(root) and cov['analyzed_episodes'] == cov['total_episodes'] and not attribution['episodes_requiring_review'] and not attribution['summaries_requiring_review'],
                    'attribution_review':attribution,
                    'last_reset':last_reset,
                    'global_result': json.loads(global_row[0]) if global_row else None, 'recent_sessions': recent}

    def sessions(self):
        with self.repo() as repo:
            rows = [dict(r) for r in repo.db.execute('SELECT * FROM research_sessions ORDER BY id DESC LIMIT 100')]
        for row in rows:
            row['scope'] = json.loads(row['scope'])
            row['parameters'] = json.loads(row['parameters'])
        return rows
