import json
from .common import Fixture
from .test_resume import FakeClient
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run
from app.reporting.report_builder import build_report
from app.reporting.exporter import release
from app.privacy.export_validator import validate_export
from app.privacy.anonymizer import redact_text

class PrivacyTests(Fixture):
    def test_private_report_and_closed_shareable_export(self):
        self.do_import()
        build_episodes(self.repo, self.config)
        run(self.repo, self.config, FakeClient(self.config), 15)
        result = build_report(self.repo, self.config)
        draft = self.config.reports_dir / 'shareable' / 'DRAFT.shareable.json'
        content = draft.read_text(encoding='utf-8')
        for forbidden in ('Астра', 'Борей', 'example.test', '000 00', '2023', 'message_ids', 'source_file', 'statement'):
            self.assertNotIn(forbidden, content)
        with self.assertRaisesRegex(ValueError, 'manual_review'):
            release(draft.parent, result['sha256'], False)
        with self.assertRaisesRegex(ValueError, 'draft_changed'):
            release(draft.parent, 'wrong_hash', True)
        approved = release(draft.parent, result['sha256'], True)
        self.assertFalse(approved['transmitted'])
        evidence = (self.config.reports_dir / 'private' / 'source_evidence.jsonl').read_text(encoding='utf-8')
        self.assertIn('example@example.test', evidence)
        self.assertTrue((self.config.reports_dir / 'private' / 'index.html').is_file())
        data = json.loads(content)
        data['hidden_person'] = 'Secret'
        with self.assertRaisesRegex(ValueError, 'shareable_export_rejected'):
            validate_export(data)
        data.pop('hidden_person')
        data['limitations'].append('Secret name')
        with self.assertRaisesRegex(ValueError, 'shareable_export_rejected'):
            validate_export(data)

    def test_regex_aid_is_not_export_boundary(self):
        text = redact_text('Астра +000 00 000 00 01 test@example.test @somebody 2023-01-01', ['Астра'])
        self.assertNotIn('Астра', text)
        self.assertNotIn('example.test', text)
        self.assertNotIn('@somebody', text)
