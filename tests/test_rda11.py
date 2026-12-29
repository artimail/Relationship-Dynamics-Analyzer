import json
import os
import secrets
import sqlite3
import threading
import unittest
from contextlib import closing
from unittest.mock import patch
from unittest.mock import Mock
from dataclasses import replace
from .common import Fixture
from .test_resume import FakeClient
from app.analysis.language import check_language, generate
from app.analysis.context_memory import recall
from app.database.repository import Repository, dump
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run
from app.llm.model_manager import prompt
from app.llm.response_validator import AnalysisResult11, model_schema
from app.desktop.broker import Tickets, Broker, verify
from app.desktop.winpipe import process_sid, exchange
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class RDA11Tests(Fixture):
    def test_language_mismatch_and_unchanged_quoted_evidence(self):
        for language,text in [('ru','The participant says that the relationship is uncertain.'),('uk','Участник сказал, что это его просьба, однако данных нет.'),('en','Участник просит поддержку, однако мотив неизвестен.')]:
            with self.subTest(language=language), self.assertRaisesRegex(ValueError,'analysis_language_mismatch'):
                check_language({'narrative':text},language)
        value={'narrative':'Участник сказал «I need space», однако мотив неизвестен.'}
        before=dump(value); check_language(value,'ru'); self.assertEqual(dump(value),before)
        check_language({'narrative':'Учасник говорить, що це прохання, однак мотив невідомий.'},'uk')
        check_language({'narrative':'The participant asks for support; the reason is unknown.'},'en')

    def test_prompts_language_and_hash_differ_for_every_level(self):
        for kind in ('episode','period','global','validation'):
            versions=[prompt(kind,l)[1] for l in ('ru','uk','en')]
            self.assertEqual(len(set(versions)),3)
            self.assertTrue(all(v.startswith('v1.1:') for v in versions))

    def test_metadata_and_completed_results_not_rewritten(self):
        self.do_import();build_episodes(self.repo,self.config)
        run(self.repo,self.config,FakeClient(self.config),15)
        old=[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')]
        params=json.loads(self.repo.db.execute('SELECT parameters FROM model_runs LIMIT 1').fetchone()[0])
        self.assertEqual(params['analysis_language'],'ru')
        cfg=replace(self.config,analysis_language='uk')
        result=run(self.repo,cfg,FakeClient(cfg),15)
        self.assertEqual(result['completed'],0)
        self.assertEqual(old,[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')])

    def test_additive_migration_preserves_rows_and_backup(self):
        self.do_import();build_episodes(self.repo,self.config)
        run(self.repo,self.config,FakeClient(self.config),15)
        tables=('messages','participants','episodes','episode_messages','model_runs','episode_results','period_results','hypotheses','evidence')
        old={t:[tuple(r) for r in self.repo.db.execute('SELECT * FROM '+t)] for t in tables}
        self.repo.db.execute('DROP TABLE context_facts')
        self.repo.db.execute('PRAGMA user_version=2');self.repo.db.commit();self.repo.close()
        migrated=Repository(self.config.db)
        try:
            self.assertEqual(migrated.db.execute('PRAGMA user_version').fetchone()[0],4)
            self.assertEqual(old,{t:[tuple(r) for r in migrated.db.execute('SELECT * FROM '+t)] for t in tables})
            with closing(sqlite3.connect(self.config.db.with_name(self.config.db.name+'.before-1.1.bak'))) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],2)
                self.assertEqual(backup.execute('SELECT count(*) FROM messages').fetchone()[0],15)
        finally:migrated.close()

    def test_context_is_transactional_bounded_and_excludes_future(self):
        self.do_import();build_episodes(self.repo,self.config)
        class MemoryFake(FakeClient):
            def chat(self,system,payload,schema):
                content,metrics,seconds=super().chat(system,payload,schema)
                value=json.loads(content)
                if 'context_facts' in value and 'messages' in payload:
                    message=payload['messages'][0]
                    value['context_facts']=[{'kind':'participant','label':message['speaker'],'statement':message['text'][:100],'message_ids':[message['id']]}]
                return dump(value),metrics,seconds
        client=MemoryFake(self.config)
        run(self.repo,self.config,client,15)
        self.assertGreater(self.repo.db.execute('SELECT count(*) FROM context_facts').fetchone()[0],0)
        self.assertEqual(recall(self.repo,1),[])
        memory=recall(self.repo,2)
        self.assertTrue(memory)
        self.assertLessEqual(len(dump(memory).encode()),900)
        self.assertTrue(all(item['source_episode']==1 for item in memory))
        self.assertEqual(recall(self.repo,2,max_bytes=1),[])

    def test_ticket_reopen_expiry_single_use_and_signed_nonce(self):
        tickets=Tickets(ttl=60)
        first=tickets.issue(); second=tickets.issue()
        self.assertTrue(tickets.consume(first)); self.assertFalse(tickets.consume(first))
        self.assertTrue(tickets.consume(second))
        expired=Tickets(ttl=-1); self.assertFalse(expired.consume(expired.issue()))
        key=Ed25519PrivateKey.generate()
        broker=object.__new__(Broker);broker.key=key;broker.tickets=tickets;broker.port=8766;broker.settings={'processor_sid':'S-1-5-21-100'}
        nonce=secrets.token_hex(32)
        public={'public_key':key.public_key().public_bytes_raw().hex(),'port':8766,'processor_sid':'S-1-5-21-100'}
        reply=broker.reply({'nonce':nonce})
        self.assertTrue(verify(reply,public,nonce).startswith('http://127.0.0.1:8766/'))
        with self.assertRaises(ValueError): verify(reply,public,secrets.token_hex(32))
        reply['value']['url']='http://attacker.invalid/'
        with self.assertRaises(ValueError): verify(reply,public,nonce)
        with self.assertRaises(ValueError): broker.reply(None)

    def test_desktop_helper_reuses_instance_without_starting_task_or_printing_secret(self):
        import desktop_launcher
        import io
        import contextlib
        key=Ed25519PrivateKey.generate()
        broker=object.__new__(Broker);broker.key=key;broker.tickets=Tickets();broker.port=8766;broker.settings={'processor_sid':'S-1-5-21-100'}
        public={'public_key':key.public_key().public_bytes_raw().hex(),'port':8766,'processor_sid':'S-1-5-21-100','pipe':'RDA-'+secrets.token_hex(16),'task':'RDA-Synthetic-Test'}
        with patch.object(desktop_launcher,'Path') as path, patch('app.desktop.winpipe.exchange',side_effect=lambda name,request:broker.reply(request)), patch.object(desktop_launcher.subprocess,'run') as task, patch.object(desktop_launcher.webbrowser,'open',return_value=True) as browser:
            path.return_value.with_name.return_value.read_text.return_value=json.dumps(public)
            stream=io.StringIO()
            with contextlib.redirect_stdout(stream):
                desktop_launcher.main();desktop_launcher.main()
            self.assertEqual(stream.getvalue(),'')
            self.assertEqual(browser.call_count,2);task.assert_not_called()

    def test_private_client_rejects_wrong_runtime_owner_before_network_io(self):
        from app.llm.ollama_client import OllamaClient
        client=OllamaClient(replace(self.config,mode='private'))
        with patch('app.desktop.ollama_owner.verify_owner',side_effect=ValueError('ollama_wrong_windows_account')), patch.object(client.opener,'open') as connection:
            with self.assertRaisesRegex(ValueError,'ollama_wrong_windows_account'):client.api('/api/tags')
            connection.assert_not_called()

    @unittest.skipUnless(os.name=='nt','Windows local pipe integration')
    def test_windows_pipe_actual_sid_and_repeated_launch(self):
        key=Ed25519PrivateKey.generate();sid=process_sid(os.getpid())
        settings={'processor_sid':sid,'viewer_sid':sid,'pipe':'RDA-'+secrets.token_hex(16),'private_key':key.private_bytes_raw().hex()}
        public={**settings,'port':18766,'public_key':key.public_key().public_bytes_raw().hex()}
        tickets=Tickets();broker=Broker(settings,tickets,18766);broker.start()
        try:
            for _ in range(2):
                nonce=secrets.token_hex(32)
                response=exchange(settings['pipe'],{'nonce':nonce})
                url=verify(response,public,nonce)
                self.assertTrue(tickets.consume(url.split('#key=')[1]))
            with self.assertRaises(OSError):
                Broker(settings,tickets,18766)  # First-instance ownership enforced.
        finally:broker.close()

    @unittest.skipUnless(os.name=='nt','Windows local pipe integration')
    def test_windows_pipe_rejects_wrong_viewer_sid(self):
        key=Ed25519PrivateKey.generate();sid=process_sid(os.getpid())
        settings={'processor_sid':sid,'viewer_sid':'S-1-5-21-100-100-100-100','pipe':'RDA-'+secrets.token_hex(16),'private_key':key.private_bytes_raw().hex()}
        broker=Broker(settings,Tickets(),18766);broker.start()
        try:
            with self.assertRaises(OSError): exchange(settings['pipe'],{'nonce':secrets.token_hex(32)})
        finally:broker.close()
