import json
import subprocess
import sys
from unittest.mock import patch
from .common import Fixture
from .test_analysis import answer
from app.llm.ollama_client import OllamaClient
from app.llm.response_validator import references
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run, coverage
from app.scheduler.checkpoint import exclusive_lock

class FakeClient(OllamaClient):
    def __init__(self, config, fail=False):
        super().__init__(config)
        self.digest = 'synthetic-fake-digest'
        self.fail = fail
        self.calls = 0

    def chat(self, system, payload, schema):
        self.calls += 1
        if self.fail:
            raise ValueError('ollama_unavailable_or_timeout')
        if 'hypotheses' in payload:
            result = {'assessments': [{'hypothesis_index': i, 'verdict': 'supported_with_limits',
                       'supporting_ids': h['supporting_ids'], 'contradicting_ids': [], 'alternatives': ['Иной контекст.'],
                       'confidence': 'low', 'rationale': 'Ограниченные данные.'} for i, h in enumerate(payload['hypotheses'])],
                       'unknowns': ['Вне чата неизвестно.']}
        elif 'messages' in payload:
            result = answer(payload['messages'][0]['id'])
        else:
            allowed = set()
            for child in payload['children']:
                allowed.update(references(child['result']))
            result = answer(min(allowed))
        result['narrative'] = 'Наблюдения ограничены перепиской. Неизвестно, что происходило вне чата.'
        if 'assessments' in result:
            result['fact_issues'] = []
        else:
            result['dynamics'] = []
            result['context_facts'] = []
        return json.dumps(result, ensure_ascii=False), {'eval_count': 50}, 1.0

class ResumeTests(Fixture):
    def setUp(self):
        super().setUp()
        self.do_import()
        build_episodes(self.repo, self.config)

    def test_failure_then_resume_all_levels(self):
        result = run(self.repo, self.config, FakeClient(self.config, True), 15)
        self.assertEqual(result['completed'], 0)
        self.assertEqual(self.repo.counts()['jobs']['failed'], 1)
        result = run(self.repo, self.config, FakeClient(self.config), 15)
        self.assertEqual(result['stop_reason'], 'complete')
        self.assertEqual(coverage(self.repo)['fully_analyzed_messages'], 15)
        self.assertIsNotNone(self.repo.get_checkpoint('global_root'))
        before = self.repo.counts()
        again = run(self.repo, self.config, FakeClient(self.config), 15)
        self.assertEqual(again['completed'], 0)
        self.assertEqual(before, self.repo.counts())

    def test_recover_dead_process_and_preserve_completed(self):
        with self.repo.db:
            self.repo.db.execute("UPDATE analysis_jobs SET status='running' WHERE id=1")
        result = run(self.repo, self.config, FakeClient(self.config), 15)
        self.assertEqual(result['stop_reason'], 'complete')
        self.assertEqual(self.repo.counts()['episode_results'], self.repo.counts()['episodes'])

    def test_no_request_after_deadline(self):
        ticks = iter([0, 0, 61])
        client = FakeClient(self.config)
        result = run(self.repo, self.config, client, 1, clock=lambda: next(ticks))
        self.assertEqual(client.calls, 0)
        self.assertEqual(result['completed'], 0)

    def test_finish_inflight_then_stop(self):
        ticks = iter([0, 0, 0, 0, 61])
        client = FakeClient(self.config)
        result = run(self.repo, self.config, client, 1, clock=lambda: next(ticks))
        self.assertEqual(client.calls, 1)
        self.assertEqual(result['completed'], 1)
        self.assertEqual(self.repo.counts()['episode_results'], 1)

    def test_keyboard_interrupt_returns_to_pending(self):
        with patch('app.analysis.episode_analyzer.analyze', side_effect=KeyboardInterrupt):
            result = run(self.repo, self.config, FakeClient(self.config), 1)
        self.assertEqual(result['stop_reason'], 'interrupted')
        self.assertNotIn('running', self.repo.counts()['jobs'])

    def test_os_lock_prevents_second_writer(self):
        path = self.config.data_dir / 'database' / '.runtime.lock'
        with exclusive_lock(path):
            with self.assertRaisesRegex(ValueError, 'another_rda'):
                with exclusive_lock(path):
                    pass

    def test_actual_process_crash_during_uncommitted_write(self):
        program = '''import sqlite3,sys,os
c=sqlite3.connect(sys.argv[1])
c.execute("UPDATE analysis_jobs SET status='running' WHERE id=1")
c.commit()
c.execute("INSERT INTO checkpoints VALUES ('must_rollback','123')")
os._exit(9)
'''
        proc = subprocess.run([sys.executable, '-c', program, str(self.config.db)], capture_output=True)
        self.assertEqual(proc.returncode, 9)
        self.assertIsNone(self.repo.get_checkpoint('must_rollback'))
        self.assertEqual(self.repo.counts()['integrity'], 'ok')
        result = run(self.repo, self.config, FakeClient(self.config), 15)
        self.assertEqual(result['stop_reason'], 'complete')
