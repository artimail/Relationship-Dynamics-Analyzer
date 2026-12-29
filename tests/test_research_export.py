import hashlib
import json
import time
import tracemalloc
import zipfile
from unittest.mock import patch

from .common import Fixture
from .test_resume import FakeClient
from app.database.repository import dump
from app.reporting.research_export import ResearchExport, ExportOptions, FILES, scratch, sha
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run
from app.scheduler.scope import resolve_scope
from app.web.service import ResearchService
from app.privacy.research_redactor import ResearchRedactor


class ResearchExportTests(Fixture):
    def setUp(self):
        super().setUp()
        self.do_import()
        build_episodes(self.repo, self.config)
        self.export = ResearchExport(ResearchService(self.config))
        # Entirely fictional original wording, including an idiom; no rewriting
        # by the exporter is permitted even when quoting a joke or disagreement.
        with self.repo.db:
            self.repo.db.execute("UPDATE messages SET text='ну да, опять слона из мухи :)' WHERE kind='message'")

    def analyze(self, scope=None):
        return run(self.repo, self.config, FakeClient(self.config), 15, scope=scope)

    def review_all(self, status):
        identifier = status['draft_id']
        for section, count in status['preview_pages'].items():
            for page in range(1, count + 1):
                preview = self.export.preview(identifier, section, page)
                status = self.export.mark_reviewed(identifier, section, page, preview['review_digest'])
        return status

    def test_structure_checksums_source_links_quotes_and_context(self):
        self.analyze()
        with patch('app.llm.ollama_client.OllamaClient.api', side_effect=AssertionError('no_network')):
            status = self.export.create(ExportOptions(quotes=True, mode='extended', anonymization='reviewed_terms'))
            status = self.review_all(status)
            self.export.release(status['draft_id'], status['sha256'], True)
        path = self.export.download(status['draft_id'])
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(set(archive.namelist()), set(FILES))
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['manual_review']['reviewed_draft_sha256'], status['sha256'])
            for name, digest in manifest['checksums'].items():
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)
            evidence = [json.loads(line) for line in archive.read('evidence.jsonl').splitlines()]
            claims = json.loads(archive.read('hypotheses.json'))
            self.assertTrue(evidence)
            ids = {q['id'] for q in evidence}
            self.assertEqual(len(ids), len(evidence))
            for q in evidence:
                mids = self.export.source(status['draft_id'], q['id'])['message_ids']
                self.assertEqual(q['text'], self.repo.db.execute('SELECT text FROM messages WHERE id=?', mids).fetchone()[0])
                self.assertIn(q['author'], ('Р1', 'Р2'))
                if not q['before'] and not q['after']:
                    self.assertTrue(q['context_may_be_incomplete'])
                for m in q['before'] + q['after']:
                    self.assertEqual(m['text'], 'ну да, опять слона из мухи :)')
                self.assertTrue(q['episode_id'].startswith('E'))
                self.assertTrue(q['related_claims'])
            for c in claims:
                self.assertTrue({e['id'] for e in c['evidence']}.issubset(ids))
                self.assertLessEqual(c['quoted_messages'], 3)
            self.assertIn('period', {c['source_level'] for c in claims})
            self.assertIn('global', {c['source_level'] for c in claims})
            self.assertNotIn(b'review.sqlite', archive.read('manifest.json'))

    def test_review_gate_hash_binding_exclusion_and_tamper(self):
        self.analyze()
        status = self.export.create(ExportOptions(quotes=True, anonymization='reviewed_terms'))
        identifier = status['draft_id']
        with self.assertRaisesRegex(ValueError, 'research_not_released'): self.export.download(identifier)
        with self.assertRaisesRegex(ValueError, 'research_review_incomplete'): self.export.release(identifier, status['sha256'], True)
        with self.assertRaisesRegex(ValueError, 'research_confirmation_required'): self.export.release(identifier, status['sha256'], False)
        status = self.review_all(status)
        preview = self.export.preview(identifier, 'evidence', 1)
        old = status['sha256']
        status = self.export.exclude(identifier, preview['data'][0]['id'])
        self.assertNotEqual(old, status['sha256'])
        self.assertEqual(status['reviewed_pages']['summary'],0)
        self.assertEqual(status['quote_review']['unreviewed'],0)
        self.assertGreater(status['quote_review']['reviewed'],0)
        with self.assertRaisesRegex(ValueError, 'research_draft_changed'): self.export.release(identifier, old, True)
        folder = self.export.folder(identifier)
        with (folder / 'hypotheses.json').open('a', encoding='utf-8') as out: out.write(' ')
        with self.assertRaisesRegex(ValueError, 'research_draft_changed'): self.export.preview(identifier, 'claims', 1)

    def test_identifiers_in_context_withhold_entire_verbatim_window(self):
        self.analyze()
        with self.repo.db:
            self.repo.db.execute("UPDATE messages SET text='позвони @fictional_person, +000000000001, ул. Тестовая 5' WHERE kind='message'")
        status = self.export.create(ExportOptions(quotes=True))
        folder = self.export.folder(status['draft_id'])
        self.assertEqual((folder / 'evidence.jsonl').read_text(encoding='utf-8'), '')
        quality = json.loads((folder / 'quality_report.json').read_text(encoding='utf-8'))
        self.assertTrue(quality['withheld_quote_windows']['direct_identifier'])
        for name in FILES:
            text = (folder / name).read_text(encoding='utf-8')
            self.assertNotIn('fictional_person', text)
            self.assertNotIn('000000000001', text)
        redactor = ResearchRedactor([('Вымышленное Имя', 'Р1')], ['секретная история'])
        self.assertEqual(redactor.quote('секретная история без имён'), 'reviewer_sensitive_term')
        self.assertNotIn('Вымышленное Имя', redactor.prose('Вымышленное Имя пишет @person'))

    def test_no_quotes_never_reads_message_text_and_does_not_modify_source(self):
        self.analyze()
        self.repo.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        before = sha(self.config.db)
        original = self.export.service.repo
        # SQLite authorizer proves text is not accessed in no-verbatim mode.
        from contextlib import contextmanager
        import sqlite3
        @contextmanager
        def guarded():
            with original() as repo:
                repo.db.set_authorizer(lambda action, table, column, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'messages' and column == 'text' else sqlite3.SQLITE_OK)
                yield repo
        with patch.object(self.export.service, 'repo', guarded):
            status = self.export.create(ExportOptions())
        self.assertEqual(sha(self.config.db), before)
        folder = self.export.folder(status['draft_id'])
        data = (folder / 'evidence.jsonl').read_text(encoding='utf-8')
        self.assertNotIn('слона', data)
        self.assertIn('no_verbatim_text', data)

    def test_partial_and_empty_coverage_and_no_false_zero_behavior(self):
        empty = self.export.create(ExportOptions(start='1990-01-01', end='1990-01-02'))
        self.assertEqual(empty['manifest']['counts']['claims'], 0)
        self.assertEqual(empty['manifest']['processing_status'], 'partial_or_empty')
        scope = resolve_scope(self.repo, 'first_month')
        self.analyze(scope)
        status = self.export.create(ExportOptions())
        folder = self.export.folder(status['draft_id'])
        overview = json.loads((folder / 'overview.json').read_text(encoding='utf-8'))
        self.assertLess(overview['coverage']['message_percent'], 100)
        timeline = json.loads((folder / 'timeline.json').read_text(encoding='utf-8'))
        last = timeline['months'][-1]
        self.assertTrue(all(n is None for n in last['category_observations'].values()))

    def test_filters_prevent_aggregate_scope_leakage(self):
        self.analyze()
        status = self.export.create(ExportOptions(start='2023-01-01', end='2023-01-31', categories=['support']))
        folder = self.export.folder(status['draft_id'])
        data = json.loads((folder / 'hypotheses.json').read_text(encoding='utf-8'))
        self.assertNotIn('global', {c['source_level'] for c in data})
        self.assertTrue(all(c['category'] in ('support', None) for c in data))
        self.assertEqual(status['manifest']['range']['relative_last_month'], 1)
        with self.assertRaises(ValueError): ExportOptions(start='not-a-date')
        with self.assertRaises(ValueError): self.export.status('../data')

    def test_duplicate_and_fragment_independence_and_unchanged_confidence(self):
        self.analyze()
        with self.repo.db:
            self.repo.db.execute("UPDATE episodes SET parent_key='same-conversation',part=id")
        status = self.export.create(ExportOptions(quotes=True, anonymization='reviewed_terms'))
        folder = self.export.folder(status['draft_id'])
        patterns = json.loads((folder / 'patterns.json').read_text(encoding='utf-8'))
        self.assertTrue(patterns)
        self.assertTrue(all(p['independent_conversations'] == 1 and not p['recurring_category'] for p in patterns))
        claims = json.loads((folder / 'hypotheses.json').read_text(encoding='utf-8'))
        self.assertTrue(all(c['confidence'] == 'low' for c in claims if c['kind'] == 'hypothesis'))

    def test_large_archive_bounded_memory_and_indexed_preview(self):
        self.analyze()
        with self.repo.db:
            self.repo.db.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                ((100000+i, 1, '2023-03-01T12:00:00+00:00', '2023-03-01', 'синтетический объём', 'message', None, 'synthetic.html', 'm'+str(i), '[]', 'synthetic-'+str(i)) for i in range(100000)))
            for i in range(1500):
                eid = mid = 100000 + i
                self.repo.db.execute('INSERT INTO episodes VALUES (?,?,?,?,?,?)', (eid, 'synthetic-parent-'+str(i), 0, '2023-03', 'time_gap', 100))
                self.repo.db.execute('INSERT INTO episode_messages VALUES (?,?,0,20)', (eid, mid))
                result = {'observations': [{'dimension':'support','statement':'синтетическое наблюдение','message_ids':[mid]}],
                          'hypotheses': [], 'unknowns':['внешний контекст неизвестен'], 'limitations':[]}
                self.repo.db.execute('INSERT INTO episode_results VALUES (?,NULL,?,?,?)', (eid, dump(result), dump([mid]), '[]'))
        tracemalloc.start()
        started = time.monotonic()
        status = self.export.create(ExportOptions())
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLess(peak, 32 * 1024 * 1024)
        self.assertEqual(json.loads((self.export.folder(status['draft_id']) / 'overview.json').read_text(encoding='utf-8'))['coverage']['selected_messages'], 100015)
        for page in (1, status['preview_pages']['claims'] // 2, status['preview_pages']['claims']):
            self.assertLessEqual(len(self.export.preview(status['draft_id'], 'claims', page)['data']), 10)
        self.assertGreaterEqual(status['manifest']['counts']['observations'], 1500)
        print('RESEARCH_SYNTHETIC_SCALE ' + json.dumps({'messages':100015,'additional_results':1500,'peak_python_bytes':peak,'seconds':round(time.monotonic()-started,3)}))
        self.assertGreater(time.monotonic() - started, 0)

    def test_participant_filter_keeps_other_speaker_context_and_counterexamples(self):
        self.analyze()
        status = self.export.create(ExportOptions(participants=['P1'], quotes=True, anonymization='reviewed_terms'))
        data = self.export.preview(status['draft_id'], 'evidence', 1)['data']
        self.assertTrue(any(m['author'] == 'Р2' for q in data for m in q.get('before', []) + q.get('after', [])))

    def test_claim_exclusion_and_missing_evidence_diagnostics(self):
        self.analyze()
        status = self.export.create(ExportOptions())
        claim = self.export.preview(status['draft_id'], 'claims', 1)['data'][0]
        original_count = status['manifest']['counts']['claims']
        status = self.export.exclude(status['draft_id'], claim['id'])
        self.assertEqual(status['manifest']['counts']['claims'], original_count - 1)
        quality = json.loads((self.export.folder(status['draft_id']) / 'quality_report.json').read_text(encoding='utf-8'))
        self.assertEqual(quality['manually_excluded_claims'], 1)

    def test_counterexample_from_another_episode_is_not_lost(self):
        self.analyze()
        first = self.repo.db.execute('SELECT * FROM episode_results ORDER BY episode_id LIMIT 1').fetchone()
        other = self.repo.db.execute('SELECT max(message_id) FROM episode_messages WHERE episode_id!=?', (first['episode_id'],)).fetchone()[0]
        result = json.loads(first['result'])
        result['hypotheses'][0]['contradicting_ids'] = [other]
        with self.repo.db:
            self.repo.db.execute('UPDATE episode_results SET result=? WHERE episode_id=?', (dump(result), first['episode_id']))
        status = self.export.create(ExportOptions(quotes=True, anonymization='reviewed_terms'))
        claims = json.loads((self.export.folder(status['draft_id']) / 'hypotheses.json').read_text(encoding='utf-8'))
        refs = [e for c in claims for e in c['evidence'] if e['polarity'] == 'contradiction']
        self.assertTrue(refs)
        self.assertEqual(self.export.source(status['draft_id'], refs[0]['id'])['message_ids'], [other])
