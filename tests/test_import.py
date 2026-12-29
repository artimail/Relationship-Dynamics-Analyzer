import json
from .common import Fixture
from app.importers.telegram_html import import_export
from app.importers.normalizer import parse_timestamp

class ImportTests(Fixture):
    def test_multiple_files_unicode_joined_reply_idempotence(self):
        first = self.do_import()
        self.assertEqual(first['files'], 2)
        self.assertEqual(first['inserted'], 15)
        self.assertEqual(first['unresolved_replies'], 1)
        self.assertEqual(self.do_import()['duplicates'], 15)
        rows = list(self.repo.db.execute('SELECT * FROM messages ORDER BY id'))
        self.assertIn('😊', rows[0]['text'])
        self.assertIn('\n', rows[2]['text'])
        self.assertEqual(rows[2]['participant_id'], rows[1]['participant_id'])
        self.assertEqual(rows[1]['reply_to'], 1)
        self.assertIsNone(rows[13]['timestamp'])
        self.assertIn('no_text_or_media_only', json.loads(rows[7]['warnings']))

    def test_changed_file_rolls_back(self):
        self.do_import()
        p = self.source / 'messages.html'
        p.write_text(p.read_text(encoding='utf-8').replace('😊', '😔'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'export_file_changed'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 15)

    def test_refuse_unmarked_source_before_reading(self):
        with self.assertRaisesRegex(ValueError, 'synthetic_mode'):
            import_export(self.repo, self.config.data_dir / 'raw' / 'Chat Export', self.config)

    def test_date_uncertainty(self):
        self.assertEqual(parse_timestamp('01.01.2023 10:00:00 UTC+02:00', 'Europe/Kyiv')[0], '2023-01-01T08:00:00+00:00')
        self.assertIn('ambiguous_or_nonexistent_local_time', parse_timestamp('29.10.2023 03:30:00', 'Europe/Kyiv')[2])

    def test_third_sender_rolls_back(self):
        p = self.source / 'messages2.html'
        p.write_text(p.read_text(encoding='utf-8').replace('Борей Вымышленный', 'Третий вымышленный'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'more_than_two'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 0)
