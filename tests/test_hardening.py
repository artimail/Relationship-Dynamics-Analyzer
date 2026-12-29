import json
from unittest.mock import patch
from pathlib import Path
from .common import Fixture
from .test_resume import FakeClient
from app.importers.telegram_html import import_export
from app.segmentation.episode_builder import build_episodes
from app.analysis.episode_analyzer import prepare
from app.scheduler.job_manager import run, coverage, split_episode
from app.reporting.report_builder import build_report
from app.privacy.runtime_guard import authorize_runtime
from app.llm.ollama_client import OllamaClient, NoRedirect

class HardeningTests(Fixture):
    def test_large_message_fragments_reassemble_and_count_once(self):
        p = self.source / 'messages.html'
        original = p.read_text(encoding='utf-8')
        text = 'Абв😊\n' * 5000
        p.write_text(original.replace('Рада знакомству! Как прошёл день? 😊', text), encoding='utf-8')
        self.do_import()
        build_episodes(self.repo, self.config)
        row = self.repo.db.execute('SELECT text FROM messages WHERE id=1').fetchone()
        spans = list(self.repo.db.execute('SELECT span_start,span_end FROM episode_messages WHERE message_id=1 ORDER BY span_start'))
        self.assertGreater(len(spans), 10)
        self.assertEqual(''.join(row[0][a:b] for a, b in spans), row[0])
        self.assertEqual(coverage(self.repo)['total_messages'], 15)
        client = FakeClient(self.config)
        first = self.repo.db.execute('SELECT min(episode_id) FROM episode_messages WHERE message_id=1').fetchone()[0]
        system, _, schema, payload, _, _, _ = prepare(self.repo, first, self.config, client)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()), client.budget(system, schema))

    def test_source_order_and_missing_file_warning(self):
        p = self.source / 'messages.html'
        p.write_text(p.read_text(encoding='utf-8').replace('01.01.2023 10:00:00', '05.01.2023 10:00:00'), encoding='utf-8')
        result = self.do_import()
        self.assertIn('source_not_chronological_sorted_in_database', result['warnings'])
        # Rename only a synthetic fixture; do not touch raw/.
        (self.source / 'messages2.html').rename(self.source / 'messages3.html')
        result = self.do_import()
        self.assertIn('missing_export_file_sequence', result['warnings'])
        self.assertIn('previously_imported_file_absent_from_current_input_database_retains_it', result['warnings'])

    def test_private_same_account_refused(self):
        self.config.mode = 'private'
        marker = self.config.data_dir.parent / '.rda-isolation.json'
        marker.write_text(json.dumps({'agent_sid': 'same', 'processor_sid': 'same'}), encoding='utf-8')
        with patch('app.privacy.runtime_guard.windows_sid', return_value='same'):
            with self.assertRaisesRegex(ValueError, 'separate_processor_account'):
                authorize_runtime(self.config)

    def test_private_reports_cannot_escape_isolated_root(self):
        self.config.mode = 'private'
        self.config.reports_dir = self.config.data_dir.parent.parent / 'unprotected-reports'
        with self.assertRaisesRegex(ValueError, 'inside_isolated_root'):
            authorize_runtime(self.config)

    def test_cloud_model_and_redirect_rejected(self):
        client = OllamaClient(self.config)
        def api(path, payload=None):
            if path == '/api/tags':
                return {'models': [{'name': self.config.model, 'size': 1000000000, 'digest': 'x'}]}
            return {'remote_host': 'example.test', 'model_info': {'test': 1}}
        with patch.object(client, 'api', side_effect=api):
            with self.assertRaisesRegex(ValueError, 'remote_model_forbidden'):
                client.ensure_local_model()
        with self.assertRaisesRegex(ValueError, 'redirect_forbidden'):
            NoRedirect().redirect_request(None, None, 302, None, None, 'https://example.test')

    def test_html_is_escaped_and_no_double_count_after_split(self):
        p = self.source / 'messages.html'
        p.write_text(p.read_text(encoding='utf-8').replace('Рада знакомству!', '&lt;script&gt;attack()&lt;/script&gt; Рада знакомству!'), encoding='utf-8')
        self.do_import()
        build_episodes(self.repo, self.config)
        self.assertTrue(split_episode(self.repo, 1))
        result = run(self.repo, self.config, FakeClient(self.config), 15)
        self.assertEqual(result['stop_reason'], 'complete')
        build_report(self.repo, self.config)
        contents = (self.config.reports_dir / 'private' / 'evidence-0.html').read_text(encoding='utf-8')
        self.assertNotIn('<script>', contents)
        self.assertIn('&lt;script&gt;', contents)
        self.assertEqual(coverage(self.repo)['fully_analyzed_messages'], 15)

    def test_truncated_import_rolls_back(self):
        p = self.source / 'messages2.html'
        p.write_text(p.read_text(encoding='utf-8')[:-80], encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'truncated_html_message'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 0)
