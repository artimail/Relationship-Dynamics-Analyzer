import contextlib
import io
import json
from pathlib import Path
from .common import Fixture
from app.config import Config, load
from app.cli import main
from app.importers.telegram_html import inspect_sender_names

A = 'Астра Тестовая'
B = 'Борей Вымышленный'
A2 = 'Астра Новое Имя'
B2 = 'Борей Другое Имя'


class SenderMappingTests(Fixture):
    def variants(self):
        path = self.source / 'messages2.html'
        path.write_text(path.read_text(encoding='utf-8').replace(A, A2).replace(B, B2), encoding='utf-8')

    def configure(self):
        # Deliberately invert first appearance: explicit identity must win.
        self.config.sender_aliases = {A: 'P2', A2: 'P2', B: 'P1', B2: 'P1'}

    def test_four_names_two_stable_participants_joined_and_idempotence(self):
        self.variants()
        self.configure()
        self.assertEqual(self.do_import()['inserted'], 15)
        self.assertEqual(self.do_import()['duplicates'], 15)
        self.assertEqual(self.repo.counts()['participants'], 2)
        self.assertEqual(self.repo.db.execute('SELECT p.alias FROM messages m JOIN participants p ON p.id=m.participant_id WHERE m.id=1').fetchone()[0], 'P2')
        self.assertEqual(self.repo.db.execute('SELECT participant_id FROM messages WHERE id=2').fetchone()[0], self.repo.db.execute('SELECT participant_id FROM messages WHERE id=3').fetchone()[0])
        self.assertEqual(set(r[0] for r in self.repo.db.execute('SELECT name FROM participants')), {'P1', 'P2'})

    def test_unknown_name_rolls_back_and_retry_after_explicit_mapping(self):
        self.variants()
        self.config.sender_aliases = {A: 'P1', B: 'P2'}
        with self.assertRaisesRegex(ValueError, '^unknown_sender_name_explicit_mapping_required$'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 0)
        self.assertEqual(self.repo.counts()['participants'], 0)
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM imports').fetchone()[0], 0)
        self.assertIsNone(self.repo.get_checkpoint('sender_mapping_signature'))
        self.configure()
        self.assertEqual(self.do_import()['inserted'], 15)

    def test_no_implicit_fallback_even_for_two_unmapped_names(self):
        self.config.sender_aliases = {A2: 'P1', B2: 'P2'}
        with self.assertRaisesRegex(ValueError, 'unknown_sender_name'):
            self.do_import()

    def test_mapping_cannot_change_after_success_or_be_removed(self):
        self.configure()
        self.do_import()
        self.config.sender_aliases = {A: 'P1', B: 'P2'}
        with self.assertRaisesRegex(ValueError, 'sender_mapping_changed'):
            self.do_import()
        self.config.sender_aliases = {}
        with self.assertRaisesRegex(ValueError, 'sender_mapping_changed'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 15)

    def test_legacy_nonempty_database_requires_new_store_for_new_mapping(self):
        self.do_import()
        with self.repo.db:
            self.repo.db.execute("DELETE FROM checkpoints WHERE key='sender_mapping_signature'")
        self.configure()
        with self.assertRaisesRegex(ValueError, 'legacy_sender_mapping_unverified'):
            self.do_import()
        self.assertEqual(self.repo.counts()['messages'], 15)

    def test_mapping_types_targets_both_identities_and_unicode_collision(self):
        cases = [(None, 'must_be_mapping'), ([], 'must_be_mapping'), ({'': 'P1'}, 'invalid_name'),
                 ({12: 'P1'}, 'invalid_name'), ({A: 'P3', B: 'P2'}, 'invalid_target'),
                 ({A: 'P1', B: 'P1'}, 'requires_both'),
                 ({'é': 'P1', 'e\u0301': 'P2'}, 'normalized_name_collision'),
                 ({' Name ': 'P1', 'Name': 'P2'}, 'normalized_name_collision')]
        for mapping, code in cases:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                Config(sender_aliases=mapping).validate()
        cfg = Config(sender_aliases={' e\u0301 ': 'P1', B: 'P2'}).validate()
        self.assertEqual(cfg.sender_aliases['é'], 'P1')

    def test_yaml_duplicate_keys_and_invalid_syntax_never_echo_values(self):
        file = Path(self.tmp.name) / 'mapping.yaml'
        for text, code in [('sender_aliases:\n  SecretFake: P1\n  SecretFake: P2\n', 'duplicate_yaml_key'),
                           ('sender_aliases: [SecretFake', 'invalid_yaml_configuration')]:
            file.write_text(text, encoding='utf-8')
            with self.assertRaises(ValueError) as raised:
                load(file)
            self.assertEqual(str(raised.exception), code)

    def test_inventory_contains_only_headers_not_messages_or_forwarded_names(self):
        self.variants()
        self.configure()
        path = self.source / 'messages.html'
        text = path.read_text(encoding='utf-8')
        text = text.replace('<div class="from_name">' + A + '</div>', '<div class="forwarded"><div class="from_name">Forwarded secret</div></div><div class="from_name">' + A + '</div>', 1)
        path.write_text(text, encoding='utf-8')
        result = inspect_sender_names(self.source, self.config)
        self.assertTrue(result['ready_for_import'])
        self.assertEqual(result['distinct_sender_names'], 4)
        report = (self.config.data_dir / 'processed/sender_names.private.json').read_text(encoding='utf-8')
        self.assertNotIn('Forwarded secret', report)
        self.assertNotIn('Рада знакомству', report)
        self.assertEqual({v['name'] for v in json.loads(report)['names']}, {A, A2, B, B2})
        self.assertNotIn(A, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.repo.counts()['messages'], 0)

    def test_cli_diagnostics_no_names_or_message_text_and_inventory_exit_code(self):
        self.variants()
        file = Path(self.tmp.name) / 'mapping.yaml'
        import yaml
        file.write_text(yaml.safe_dump({'data_dir': str(self.config.data_dir), 'reports_dir': str(self.config.reports_dir),
            'mode': 'synthetic', 'sender_aliases': {A: 'P1', B: 'P2'}}, allow_unicode=True), encoding='utf-8')
        for command in ('import', 'sender-names'):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                code = main(['--config', str(file), command])
            self.assertEqual(code, 2)
            result = json.loads(stream.getvalue())
            if command == 'import':
                self.assertEqual(result['error'], 'unknown_sender_name_explicit_mapping_required')
                self.assertIn('sender-names', result['hint'])
                self.assertIn('В экспорте', stream.getvalue())
            self.assertNotIn(A, json.dumps(result, ensure_ascii=False))
            self.assertNotIn(A2, json.dumps(result, ensure_ascii=False))
            self.assertNotIn('Рада знакомству', json.dumps(result, ensure_ascii=False))

    def test_web_import_preserves_safe_mapping_error_and_empty_database(self):
        from app.web.service import ResearchService
        self.variants()
        self.config.sender_aliases = {A: 'P1', B: 'P2'}
        service = ResearchService(self.config)
        service.initialize()
        service.run_maintenance('import')
        service.join(5)
        self.assertEqual(service.snapshot()['error'], 'unknown_sender_name_explicit_mapping_required')
        self.assertEqual(self.repo.counts()['messages'], 0)
