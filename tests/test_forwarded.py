import json
from unittest.mock import patch
from .common import Fixture
from .test_resume import FakeClient
from app.database.repository import Repository, dump
from app.importers.telegram_html import import_export, MessageParser
from app.importers.attribution import extract
from app.importers.forwarded_backfill import enrich
from app.importers.attribution import for_message
from app.analysis.attribution_review import audit, queue, state
from app.segmentation.episode_builder import build_episodes
from app.analysis import episode_analyzer, period_analyzer, hypothesis_validator, global_analyzer
from app.scheduler.job_manager import run, save_success, coverage
from app.llm.ollama_client import OllamaClient
from app.reporting.research_export import ResearchExport, ExportOptions
from app.web.service import ResearchService


class ForwardedTests(Fixture):
    def setUp(self):
        super().setUp()
        (self.source / 'messages2.html').unlink()  # Only this disposable synthetic fixture.
        self.author='Вигаданий організатор'
        self.seats='вибачай, але кількість місць обмежена: вільних місць на вигадану подію вже немає'
        html='<html><body>'
        def message(mid, body, joined=False, name=None):
            return f'<div class="message default {"joined" if joined else ""}" id="message{mid}"><div class="body"><div class="date details" title="01.01.2023 10:0{mid}:00 UTC+02:00">time</div>'+ (f'<div class="from_name">{name}</div>' if name else '') + body+'</div></div>'
        html += message(1,'<div class="text">передаю відповідь організатора</div>',name='Астра Тестовая')
        html += message(2,f'<div class="forwarded body"><div class="from_name">{self.author}<span class="date details" title="31.12.2022 10:00:00">old date</span></div><div class="text">{self.seats}</div></div>',True)
        html += message(3,'<div class="forwarded body"><div class="text">можу повідомити, якщо щось зміниться</div></div>',True)
        html += message(4,'<div class="reply_to"><a href="#go_to_message2">reply</a></div><div class="text">зрозуміло, тоді іншим разом</div>',name='Борей Вымышленный')
        html += message(5,'<div class="text">це звичайне повідомлення зі словом forwarded<blockquote>вкладена цитата без метаданих</blockquote></div>',True)
        (self.source / 'messages.html').write_text(html+'</body></html>',encoding='utf-8')
        import_export(self.repo,self.source,self.config)
        build_episodes(self.repo,self.config)
        self.eid=self.repo.db.execute('SELECT episode_id FROM episode_messages WHERE message_id=2 LIMIT 1').fetchone()[0]

    def row(self,mid):
        return self.repo.db.execute('SELECT m.*,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id=?',(mid,)).fetchone()

    def make_legacy(self):
        run(self.repo,self.config,FakeClient(self.config),15)
        with self.repo.db:
            for r in list(self.repo.db.execute('SELECT id,parameters FROM model_runs')):
                params=json.loads(r['parameters']);params.pop('attribution_policy',None)
                self.repo.db.execute('UPDATE model_runs SET parameters=? WHERE id=?',(dump(params),r['id']))
        return audit(self.repo)

    def test_sender_author_joined_group_unknown_and_nested_quote(self):
        f=for_message(self.repo,self.row(2))
        self.assertEqual(f['sender'],'P1');self.assertEqual(f['original_author'],self.author)
        self.assertTrue(f['is_forwarded']);self.assertEqual(f['attribution_status'],'established')
        self.assertEqual(self.row(2)['text'],self.seats)
        self.assertTrue(self.row(2)['local_date'].startswith('2023-01-01'))
        unknown=for_message(self.repo,self.row(3))
        self.assertTrue(unknown['is_forwarded']);self.assertIsNone(unknown['original_author'])
        self.assertEqual(unknown['attribution_status'],'unknown')
        self.assertFalse(for_message(self.repo,self.row(5))['is_forwarded'])
        self.assertEqual(self.repo.counts()['participants'],2)

    def test_actual_Ollama_request_body_all_analysis_levels(self):
        client=OllamaClient(self.config);client.digest='synthetic'
        captured=[]
        def api(path,body=None):
            self.assertEqual(path,'/api/chat');captured.append(body)
            if 'assessments' in body['format']['properties']:
                result={'assessments':[],'unknowns':['обстоятельства неизвестны'],'narrative':'Пересланные слова не являются собственным отказом отправителя.','fact_issues':[]}
            else:
                result={'observations':[{'dimension':'initiative','statement':'Р1 пересылает информацию об отсутствии мест; собственный отказ Р1 не установлен.','message_ids':[2]}],
                        'hypotheses':[],'unknowns':['цель пересылки неизвестна'],'limitations':['только текстовый контекст'],
                        'narrative':'Р1 передаёт информацию, Р2 отвечает на неё. Автор исходного отказа отделён от отправителя.',
                        'dynamics':[],'context_facts':[]}
            return {'done':True,'done_reason':'stop','message':{'content':dump(result)},'eval_count':20}
        with patch.object(client,'api',side_effect=api):
            result=episode_analyzer.analyze(self.repo,self.eid,self.config,client)
            job=self.repo.db.execute("SELECT * FROM analysis_jobs WHERE kind='episode' AND target=?",(str(self.eid),)).fetchone()
            save_success(self.repo,job,result,self.config,client)
            hypothesis_validator.analyze(self.repo,str(self.eid),self.config,client)
            spec={'period':'2023-01','sources':['e:'+str(self.eid)],'coverage':coverage(self.repo)}
            period_analyzer.analyze(self.repo,spec,self.config,client)
            global_analyzer.analyze(self.repo,spec,self.config,client)
        self.assertEqual(len(captured),4)
        for body in captured:
            system=body['messages'][0]['content']
            self.assertIn('FORWARDED MESSAGE ATTRIBUTION',system)
            self.assertIn('NOT the sender',system)
            payload=json.loads(body['messages'][1]['content'])
            messages=payload.get('messages') or payload['children'][0]['original_evidence']
            forwarded=next(m for m in messages if m['id']==2)
            self.assertTrue(forwarded['is_forwarded'])
            self.assertEqual(forwarded['sender'],'P1')
            self.assertEqual(forwarded['original_author'],self.author)
            self.assertEqual(forwarded['attribution_status'],'established')

    def test_metadata_only_backfill_and_source_change_refusal(self):
        self.make_legacy()
        before=[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')]
        results=[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')]
        with self.repo.db:self.repo.db.execute('DELETE FROM message_attribution')
        out=enrich(self.repo,self.source,self.config)
        self.assertEqual(out['forwarded_messages'],2)
        self.assertEqual(before,[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')])
        self.assertEqual(results,[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')])
        self.assertEqual(for_message(self.repo,self.row(2))['original_author'],self.author)
        with (self.source / 'messages.html').open('a',encoding='utf-8') as stream:stream.write(' ')
        with self.assertRaisesRegex(ValueError,'unchanged_imported_html'):enrich(self.repo,self.source,self.config)

    def test_version3_migration_retains_results_flags_and_backup(self):
        self.make_legacy()
        old=self.repo.db.execute('SELECT result FROM episode_results WHERE episode_id=?',(self.eid,)).fetchone()[0]
        with self.repo.db:
            self.repo.db.execute('DELETE FROM message_attribution');self.repo.db.execute('DELETE FROM attribution_reviews')
            self.repo.db.execute('PRAGMA user_version=3')
        self.repo.close()
        migrated=Repository(self.config.db)
        try:
            self.assertEqual(migrated.db.execute('PRAGMA user_version').fetchone()[0],4)
            self.assertEqual(migrated.db.execute('SELECT result FROM episode_results WHERE episode_id=?',(self.eid,)).fetchone()[0],old)
            self.assertEqual(state(migrated,'episode',self.eid),'required')
            self.assertTrue(self.config.db.with_name(self.config.db.name+'.before-forwarding-v4.bak').exists())
        finally:migrated.close()

    def test_migration_failure_rolls_back_and_rejects_wrong_backup(self):
        from app.database.migrations import migrate
        from contextlib import closing
        import sqlite3
        original=[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')]
        self.repo.db.execute('PRAGMA user_version=3')
        with patch('app.analysis.attribution_review.audit',side_effect=ValueError('synthetic_audit_failure')):
            with self.assertRaisesRegex(ValueError,'synthetic_audit_failure'):
                migrate(self.repo.db,self.config.db)
        self.assertEqual(self.repo.db.execute('PRAGMA user_version').fetchone()[0],3)
        self.assertEqual(original,[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages ORDER BY id')])
        saved=self.config.db.with_name(self.config.db.name+'.before-forwarding-v4.bak')
        with closing(sqlite3.connect(saved)) as backup:
            with backup:backup.execute("UPDATE messages SET text='synthetic altered backup' WHERE id=1")
        with self.assertRaisesRegex(ValueError,'migration_backup_not_matching_source'):
            migrate(self.repo.db,self.config.db)
        self.assertEqual(self.repo.db.execute('PRAGMA user_version').fetchone()[0],3)

    def test_selective_reanalysis_archives_results_and_never_rebuilds_summaries(self):
        info=self.make_legacy()
        self.assertGreater(info['episodes_requiring_review'],0)
        before=dict(self.repo.db.execute('SELECT episode_id,result FROM episode_results'))
        periods=list(self.repo.db.execute('SELECT result_key,result FROM period_results WHERE level>=0'))
        ids=queue(self.repo,[self.eid])
        fake=FakeClient(self.config)
        out=run(self.repo,self.config,fake,15,only_episode_ids=ids)
        self.assertEqual(out['stop_reason'],'selected_episodes_complete')
        self.assertEqual(fake.calls,2)
        archive=json.loads(self.repo.db.execute('SELECT payload FROM result_revisions WHERE episode_id=?',(self.eid,)).fetchone()[0])
        self.assertEqual(archive['episode_result']['result'],before[self.eid])
        self.assertEqual(state(self.repo,'episode',self.eid),'resolved')
        self.assertEqual([tuple(r) for r in periods],[tuple(r) for r in self.repo.db.execute('SELECT result_key,result FROM period_results WHERE level>=0')])
        for eid,result in before.items():
            if eid!=self.eid:self.assertEqual(self.repo.db.execute('SELECT result FROM episode_results WHERE episode_id=?',(eid,)).fetchone()[0],result)
        with self.assertRaises(ValueError):run(self.repo,self.config,fake,15,only_episode_ids=[])

    def test_export_keeps_forward_marker_but_never_original_author_name(self):
        self.make_legacy()
        export=ResearchExport(ResearchService(self.config))
        status=export.create(ExportOptions(quotes=True,mode='extended',anonymization='reviewed_terms'))
        folder=export.folder(status['draft_id'])
        records=[json.loads(line) for line in (folder/'evidence.jsonl').read_text(encoding='utf-8').splitlines()]
        messages=[m for q in records for m in [q,*q.get('before',[]),*q.get('after',[])]]
        forwarded=[m for m in messages if m.get('is_forwarded') and m.get('original_author')]
        self.assertTrue(forwarded)
        self.assertEqual(forwarded[0]['original_author'],'source_author_anonymized')
        self.assertNotIn(self.author,(folder/'evidence.jsonl').read_text(encoding='utf-8'))
        self.assertGreater(json.loads((folder/'quality_report.json').read_text(encoding='utf-8'))['claims_pending_attribution_review'],0)

    def test_nested_forwarding_is_ambiguous_and_quoted_markup_is_not_metadata(self):
        nodes=[];parser=MessageParser(nodes.append)
        parser.feed('<div class="message" id="message9"><div class="forwarded"><div class="from_name">Первый источник</div><div class="forwarded"><div class="from_name">Второй источник</div><div class="text">слова</div></div></div></div>')
        self.assertEqual(extract(nodes[0])['attribution_status'],'ambiguous')
        self.assertIsNone(extract(nodes[0])['original_author'])
        nodes=[];parser=MessageParser(nodes.append)
        parser.feed('<div class="message" id="message9"><div class="text"><blockquote><div class="forwarded">только цитата</div></blockquote></div></div>')
        self.assertFalse(extract(nodes[0])['is_forwarded'])

    def test_failed_retry_keeps_original_and_resumes_only_selected_jobs(self):
        self.make_legacy()
        original=tuple(self.repo.db.execute('SELECT * FROM episode_results WHERE episode_id=?',(self.eid,)).fetchone())
        ids=queue(self.repo,[self.eid])
        run(self.repo,self.config,FakeClient(self.config,True),15,only_episode_ids=ids)
        self.assertEqual(tuple(self.repo.db.execute('SELECT * FROM episode_results WHERE episode_id=?',(self.eid,)).fetchone()),original)
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM result_revisions').fetchone()[0],0)
        out=run(self.repo,self.config,FakeClient(self.config),15,only_episode_ids=ids)
        self.assertEqual(out['stop_reason'],'selected_episodes_complete')
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM result_revisions').fetchone()[0],1)

    def test_newly_recovered_author_marks_even_new_policy_results(self):
        with self.repo.db:self.repo.db.execute("UPDATE message_attribution SET original_author=NULL,attribution_status='unknown' WHERE message_id=2")
        run(self.repo,self.config,FakeClient(self.config),15)
        self.assertEqual(state(self.repo,'episode',self.eid),'not_flagged')
        out=enrich(self.repo,self.source,self.config)
        self.assertGreater(out['episodes_requiring_review'],0)
        self.assertEqual(state(self.repo,'episode',self.eid),'required')

    def test_selective_CLI_uses_existing_engine(self):
        from app.cli import main
        self.make_legacy()
        config=self.config.data_dir.parent/'synthetic-config.yaml'
        config.write_text(dump({'mode':'synthetic','data_dir':str(self.config.data_dir),'reports_dir':str(self.config.reports_dir)}),encoding='utf-8')
        class SyntheticCLIClient(FakeClient):
            def ensure_local_model(self):
                return {'model':self.config.model,'digest':self.digest}
            def api(self,*args,**kwargs):
                raise AssertionError('synthetic_CLI_must_not_access_network')
        with patch('app.cli.emit') as emit,patch('app.llm.ollama_client.OllamaClient',side_effect=SyntheticCLIClient):
            self.assertEqual(main(['--config',str(config),'forwarded-audit']),0)
            self.assertGreater(emit.call_args.args[0]['episodes_requiring_review'],0)
            self.assertEqual(main(['--config',str(config),'reanalyze-forwarded','--ids',str(self.eid),'--minutes','15']),0)
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM result_revisions').fetchone()[0],1)
