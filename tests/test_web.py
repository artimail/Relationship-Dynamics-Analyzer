import asyncio
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from .common import Fixture
from .test_resume import FakeClient
from app.web.server import create_app
from app.web.service import ResearchService
from app.scheduler.job_manager import run
from app.scheduler.scope import resolve_scope, scoped_coverage
from app.segmentation.episode_builder import build_episodes

class InstalledFake(FakeClient):
    def ensure_local_model(self):
        if self.config.model not in ('qwen2.5-coder:7b', 'synthetic-alternative:local'):
            raise ValueError('configured_local_model_not_installed')
        return {'model': self.config.model, 'digest': self.digest}
    def api(self, path, payload=None):
        if path == '/api/version':
            return {'version': 'synthetic-test'}
        if path == '/api/tags':
            return {'models': [{'name': n, 'size': 100000000, 'digest': n} for n in ('qwen2.5-coder:7b', 'synthetic-alternative:local')]}
        return {'model_info': {'test': True}}

class WebTests(Fixture):
    def setUp(self):
        super().setUp()
        self.do_import()
        build_episodes(self.repo, self.config)
        self.service = ResearchService(self.config, InstalledFake)
        self.service.initialize()
        self.addCleanup(self.service.join, 5)
        self.app = create_app(self.config, port=18765, boot_key='synthetic-launch-key', service=self.service, initialize=False)
        self.cookie = ''
        self.csrf = ''

    def request(self, path, method='GET', body=None, headers=None, auth=True, client='127.0.0.1'):
        base = {'host': '127.0.0.1:18765', 'sec-fetch-site': 'same-origin'}
        if auth and self.cookie:
            base['cookie'] = self.cookie
        if method == 'POST':
            base.update({'origin': 'http://127.0.0.1:18765', 'content-type': 'application/json', 'x-rda-csrf': self.csrf})
        base.update(headers or {})
        base = {k: v for k, v in base.items() if v is not None}
        raw = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
        events = []
        async def invoke():
            received = False
            async def receive():
                nonlocal received
                if received:
                    return {'type': 'http.disconnect'}
                received = True
                return {'type': 'http.request', 'body': raw, 'more_body': False}
            async def send(event):
                events.append(event)
            route, _, query = path.partition('?')
            scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'scheme': 'http',
                     'method': method, 'path': route, 'raw_path': route.encode(), 'query_string': query.encode(),
                     'root_path': '', 'headers': [(k.encode(), v.encode()) for k, v in base.items()],
                     'server': ('127.0.0.1', 18765), 'client': (client, 1234)}
            await self.app(scope, receive, send)
        asyncio.run(invoke())
        start = next(e for e in events if e['type'] == 'http.response.start')
        data = b''.join(e.get('body', b'') for e in events if e['type'] == 'http.response.body')
        return start['status'], {k.decode(): v.decode() for k, v in start['headers']}, data

    def unlock(self):
        status, headers, data = self.request('/api/unlock', 'POST', {'key': 'synthetic-launch-key'}, auth=False)
        self.assertEqual(status, 200)
        self.cookie = headers['set-cookie'].split(';')[0]
        self.csrf = json.loads(data)['csrf']
        return headers

    def test_no_auto_analysis_and_no_unauthorized_data(self):
        status, _, data = self.request('/api/dashboard')
        self.assertEqual(status, 403)
        self.assertNotIn('Астра'.encode(), data)
        self.assertEqual(self.repo.counts()['episode_results'], 0)
        self.assertFalse(self.service.snapshot()['active'])
        self.assertEqual(self.service.sessions(), [])
        self.assertEqual(self.request('/health')[0], 200)

    def test_reset_api_csrf_confirmation_selective_resume(self):
        self.assertEqual(self.request('/api/analysis/reset/preview','POST',{})[0],403)
        self.unlock()
        self.assertEqual(self.request('/api/analysis/reset/preview','POST',{},headers={'x-rda-csrf':None})[0],403)
        run(self.repo,self.config,InstalledFake(self.config),15)
        before=[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')]
        status,_,raw=self.request('/api/analysis/reset/preview','POST',{'mode':'ids','episode_ids':[1]})
        self.assertEqual(status,200);plan=json.loads(raw)
        body={'selection':plan['selection'],'sha256':plan['sha256'],'confirmed':False}
        self.assertEqual(self.request('/api/analysis/reset','POST',body)[0],409)
        body['confirmed']=True
        self.assertEqual(self.request('/api/analysis/reset','POST',body)[0],200)
        self.service.thread.join(10)
        self.assertIsNone(self.service.snapshot()['error'])
        self.assertIsNone(self.repo.db.execute('SELECT * FROM episode_results WHERE episode_id=1').fetchone())
        self.service.start({'minutes':15},resume=True)
        self.service.thread.join(15)
        self.assertIsNone(self.service.snapshot()['error'])
        self.assertEqual(self.service.sessions()[0]['scope']['episode_ids'],[1])
        self.assertEqual(self.service.snapshot()['stop_reason'],'selected_episodes_complete')
        self.assertEqual(before,[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')])

    def test_research_export_auth_csrf_review_and_download(self):
        self.assertEqual(self.request('/api/research/drafts', 'POST', {})[0], 403)
        self.unlock()
        self.assertEqual(self.request('/api/research/drafts','POST',{},headers={'x-rda-csrf':None})[0],403)
        self.assertEqual(self.request('/api/research/drafts','POST',{},headers={'origin':'https://foreign.invalid'})[0],403)
        status, _, raw = self.request('/api/research/drafts', 'POST', {'quotes': False})
        self.assertEqual(status, 200)
        result = json.loads(raw)
        prefix = '/api/research/' + result['draft_id']
        self.assertEqual(self.request(prefix + '/download')[0], 409)
        for section, pages in result['preview_pages'].items():
            for page in range(1, pages + 1):
                preview = json.loads(self.request(prefix + f'/preview?section={section}&page={page}')[2])
                self.assertEqual(self.request(prefix + '/review', 'POST', {'section':section, 'page':page, 'digest':preview['review_digest']})[0], 200)
        self.assertEqual(self.request(prefix + '/release','POST',{'sha256':result['sha256'],'confirmed':True})[0],200)
        status, headers, data = self.request(prefix + '/download')
        self.assertEqual(status, 200)
        self.assertEqual(headers['content-type'], 'application/zip')
        self.assertTrue(data.startswith(b'PK'))
        self.assertEqual(self.request(prefix + '/download', auth=False)[0], 403)
        self.assertEqual(self.request('/api/research/not-a-draft')[0], 409)
        self.assertEqual(self.repo.counts()['episode_results'], 0)
        self.assertFalse(self.service.snapshot()['active'])

    def test_quote_review_and_retry_language_keep_auth_and_csrf(self):
        self.assertEqual(self.request('/api/analysis/retry-language','POST',{})[0],403)
        self.unlock();run(self.repo,self.config,InstalledFake(self.config),15)
        status,_,raw=self.request('/api/research/drafts','POST',{'quotes':True,'anonymization':'reviewed_terms'})
        self.assertEqual(status,200);draft=json.loads(raw);prefix='/api/research/'+draft['draft_id']
        self.assertEqual(self.request(prefix+'/quotes',auth=False)[0],403)
        code,_,raw=self.request(prefix+'/quotes');self.assertEqual(code,200)
        quote=json.loads(raw)['data'][0];path=prefix+'/quotes/'+quote['id']+'/review'
        self.assertEqual(self.request(path,'POST',{'digest':quote['review_digest']},headers={'x-rda-csrf':None})[0],403)
        self.assertEqual(self.request(path,'POST',{'digest':'0'*64})[0],409)
        self.assertEqual(self.request(path,'POST',{'digest':quote['review_digest']})[0],200)
        self.assertEqual(self.request('/api/analysis/retry-language','POST',{},headers={'x-rda-csrf':None})[0],403)

    def test_one_time_key_cookie_headers_and_no_cdn_docs(self):
        headers = self.unlock()
        self.assertIn('HttpOnly', headers['set-cookie'])
        self.assertIn('SameSite=strict', headers['set-cookie'])
        self.assertEqual(headers['cache-control'], 'no-store')
        self.assertIn("frame-ancestors 'none'", headers['content-security-policy'])
        self.assertEqual(self.request('/api/unlock', 'POST', {'key': 'synthetic-launch-key'})[0], 403)
        self.assertEqual(self.request('/docs')[0], 404)
        self.assertEqual(self.request('/openapi.json')[0], 404)
        for path in ('/', '/static/app.css', '/static/app.js'):
            status, _, data = self.request(path)
            self.assertEqual(status, 200)
            self.assertNotIn(b'https://', data)

    def test_host_origin_rebinding_forwarded_and_nonlocal_rejected(self):
        self.unlock()
        for headers in ({'host': 'attacker.test:18765'}, {'host': 'localhost:18765'}, {'host': '127.0.0.1:80'},
                        {'origin': 'https://attacker.test'}, {'origin': 'null'}, {'sec-fetch-site': 'cross-site'},
                        {'sec-fetch-site': 'same-site'}, {'x-forwarded-host': '127.0.0.1:18765'},
                        {'forwarded': 'host=127.0.0.1'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request('/api/dashboard', headers=headers)[0], 403)
        self.assertEqual(self.request('/api/dashboard', client='192.0.2.5')[0], 403)

    def test_csrf_content_type_and_origin_required(self):
        self.unlock()
        for headers in ({'x-rda-csrf': None}, {'x-rda-csrf': 'bad'}, {'origin': None},
                        {'origin': 'http://127.0.0.1:9999'}, {'content-type': 'application/x-www-form-urlencoded'}):
            self.assertEqual(self.request('/api/analysis/stop', 'POST', headers=headers)[0], 403)
        self.assertEqual(self.request('/api/analysis/stop', 'POST')[0], 200)

    def test_non_ascii_auth_input_is_rejected_safely(self):
        self.assertEqual(self.request('/api/unlock','POST',{'key':'вымышленный'})[0],403)
        self.unlock()
        self.assertEqual(self.request('/api/analysis/stop','POST',headers={'x-rda-csrf':'неверно'})[0],403)

    def test_planning_failure_keeps_committed_session_progress(self):
        self.unlock()
        with patch('app.scheduler.scope.advance_scoped',side_effect=ValueError('summary_cannot_reduce_in_context_increase_num_ctx')):
            self.request('/api/analysis/start','POST',{'scope':'first_month','minutes':15})
            self.service.thread.join(10)
        row=self.service.sessions()[0]
        self.assertEqual(row['status'],'failed')
        self.assertEqual(row['completed'],4)
        self.assertEqual(self.repo.counts()['episode_results'],2)

    def test_oversize_and_validation_errors_do_not_echo_values(self):
        self.unlock()
        self.assertEqual(self.request('/api/analysis/start', 'POST', b'x'*17000)[0], 413)
        canary = 'fictional-' + 'input-only'
        status, _, data = self.request('/api/analysis/start', 'POST', {'private_secret': canary})
        self.assertEqual(status, 422)
        self.assertNotIn(canary.encode(), data)

    def test_dashboard_models_settings_and_paths_read_only(self):
        self.unlock()
        data = json.loads(self.request('/api/dashboard')[2])
        self.assertEqual(data['messages'], 15)
        self.assertEqual(data['message_days']['start'], '2023-01-01')
        options = json.loads(self.request('/api/settings')[2])
        values = {k: options[k] for k in ('model','num_ctx','num_predict','temperature','seed','request_timeout','overlap_messages')}
        values['model'] = 'synthetic-alternative:local'
        self.assertEqual(self.request('/api/settings', 'POST', values)[0], 200)
        self.assertEqual(self.service.effective_config().model, 'synthetic-alternative:local')
        self.assertEqual(self.request('/api/settings', 'POST', {**values,'data_dir':'outside'})[0], 422)
        self.assertEqual(self.config.model, 'qwen2.5-coder:7b')  # CLI configuration unchanged.

    def test_first_month_history_evidence_and_no_global_claim(self):
        self.unlock()
        self.assertEqual(self.request('/api/analysis/start', 'POST', {'scope':'first_month','minutes':15})[0], 200)
        self.service.thread.join(10)
        self.assertFalse(self.service.snapshot()['active'])
        self.assertIsNone(self.service.snapshot()['error'])
        self.assertEqual(self.service.snapshot()['stop_reason'], 'scope_complete')
        self.assertIsNone(self.repo.get_checkpoint('global_root'))
        self.assertEqual(self.repo.counts()['episode_results'], 2)
        periods = json.loads(self.request('/api/periods')[2])
        self.assertEqual(periods['items'][0]['coverage']['scope']['kind'], 'first_month')
        self.assertTrue(json.loads(self.request('/api/hypotheses')[2])['items'])
        self.assertTrue(json.loads(self.request('/api/episodes/1')[2])['result'])
        self.assertEqual(json.loads(self.request('/api/evidence?ids=1,2')[2])[0]['id'], 1)
        self.assertEqual(len(self.service.sessions()), 1)
        self.assertEqual(self.request('/api/analysis/resume','POST',{})[0], 200)
        self.service.thread.join(10)
        self.assertEqual(self.service.sessions()[0]['completed'], 0)
        self.assertEqual(self.repo.counts()['episode_results'], 2)

    def test_soft_stop_commits_inflight_result_and_resume(self):
        entered, finish = threading.Event(), threading.Event()
        class Blocking(InstalledFake):
            def chat(self, *args):
                entered.set()
                finish.wait(8)
                return super().chat(*args)
        self.service.client_factory = Blocking
        self.unlock()
        self.request('/api/analysis/start', 'POST', {'scope':'first_month','minutes':15})
        self.assertTrue(entered.wait(5))
        self.assertEqual(self.request('/api/analysis/start', 'POST', {})[0], 409)
        self.request('/api/analysis/stop', 'POST')
        self.assertTrue(self.service.snapshot()['stopping'])
        finish.set()
        self.service.thread.join(10)
        self.assertEqual(self.repo.counts()['episode_results'], 1)
        self.assertEqual(self.service.sessions()[0]['stop_reason'], 'stopped_by_user')
        self.service.client_factory = InstalledFake
        self.request('/api/analysis/resume','POST',{})
        self.service.thread.join(10)
        self.assertEqual(self.repo.counts()['episode_results'], 2)

    def test_ollama_error_is_visible_and_not_private(self):
        class Offline(InstalledFake):
            def api(self, *args):
                raise ValueError('ollama_unavailable_or_timeout')
            def ensure_local_model(self):
                raise ValueError('ollama_unavailable_or_timeout')
        self.service.client_factory = Offline
        self.unlock()
        self.assertFalse(json.loads(self.request('/api/ollama')[2])['available'])
        self.request('/api/analysis/start', 'POST', {'scope':'first_month','minutes':15})
        self.service.thread.join(10)
        self.assertEqual(self.service.sessions()[0]['error_code'], 'ollama_unavailable_or_timeout')
        self.assertEqual(self.repo.counts()['episode_results'], 0)

    def test_recovery_marks_interrupted_session_and_preserves_work(self):
        with self.repo.db:
            self.repo.db.execute("INSERT INTO research_sessions(started_at,status,model,minutes,scope,parameters) VALUES ('2023-01-01','running','qwen2.5-coder:7b',15,'{}','{}')")
            self.repo.db.execute("UPDATE analysis_jobs SET status='running' WHERE id=1")
        self.service.initialize()
        self.assertEqual(self.service.sessions()[0]['status'], 'interrupted')
        self.assertNotIn('running', self.repo.counts()['jobs'])

    def test_reports_authenticated_and_path_traversal_rejected(self):
        self.unlock()
        self.request('/api/reports/build', 'POST')
        self.service.thread.join(10)
        reports = json.loads(self.request('/api/reports')[2])
        self.assertTrue(reports['files'])
        status, headers, _ = self.request('/files/private/index.html')
        self.assertEqual(status, 200)
        self.assertIn('sandbox allow-same-origin', headers['content-security-policy'])
        self.assertEqual(self.request('/files/private/index.html', auth=False)[0], 403)
        for path in ('/files/private/../../rda.py','/files/private/rda.sqlite3','/files/raw/messages.html','/static/../../config.yaml'):
            self.assertIn(self.request(path)[0], (403,404))
        self.assertEqual(self.request('/api/reports/release','POST',{'sha256':reports['draft_sha256'],'confirmed':False})[0], 200)
        self.service.thread.join(10)
        self.assertEqual(self.service.snapshot()['error'],'manual_review_confirmation_required')

    def test_weekly_and_arbitrary_scopes_use_existing_engine(self):
        scope = resolve_scope(self.repo, 'range', '2023-02-01', '2023-02-03', 'week')
        result = run(self.repo, self.config, InstalledFake(self.config), 15, scope=scope)
        self.assertEqual(result['stop_reason'], 'scope_complete')
        keys = [r[0] for r in self.repo.db.execute('SELECT period_key FROM period_results WHERE level>=0')]
        self.assertEqual(keys, ['2023-W05'])
        self.assertEqual(self.repo.counts()['episode_results'], 2)
        self.assertIsNone(self.repo.get_checkpoint('global_root'))
