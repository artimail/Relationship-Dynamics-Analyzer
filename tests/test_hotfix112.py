import json
import unittest
from unittest.mock import patch
from .common import Fixture
from .test_analysis import answer
from .test_resume import FakeClient
from app.analysis.language import check_language,generate
from app.llm.model_manager import prompt
from app.llm.response_validator import AnalysisResult11,model_schema
from app.config import Config
from app.database.repository import dump,Repository
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run
from app.scheduler.job_manager import coverage
from app.reporting.research_export import ResearchExport,ExportOptions,scratch
from app.web.service import ResearchService

RU='Участник предлагает поддержку, однако мотив и внешние обстоятельства неизвестны.'
EN='The participant says that the relationship is uncertain and the evidence is limited.'
def result(text=RU):
    value=answer(1);value.update(narrative=text,dynamics=[],context_facts=[])
    return value

class LanguageHotfixTests(unittest.TestCase):
    def test_only_prose_technical_values_short_shared_and_quotes(self):
        value={'narrative':RU+' «'+EN+'»','model':'english-model-long-name',
               'dimension':'emotional_availability','unknowns':['—','Telegram Qwen3 8B'],
               'context_facts':[{'statement':EN,'label':EN}],'quote':EN,'id':'The participant is not known'}
        before=dump(value);check_language(value,'ru');self.assertEqual(before,dump(value))
        check_language({'narrative':RU+' '+EN},'ru',[EN])
        with self.assertRaisesRegex(ValueError,'analysis_language_mismatch'):check_language({'narrative':EN},'ru')
    def test_successful_retry_and_two_exhausted_retries(self):
        class Client:
            def __init__(self,texts):self.texts=iter(texts);self.systems=[]
            def chat(self,system,payload,schema):
                self.systems.append(system)
                return dump(result(next(self.texts))),{'eval_count':10},1
        cfg=Config();system=prompt('episode','ru')[0]
        good=Client([EN,RU])
        value,metrics,seconds,warnings=generate(good,system,{},model_schema(AnalysisResult11),cfg,[1])
        self.assertEqual(metrics['language_attempts'],2);self.assertEqual(seconds,2)
        self.assertTrue(good.systems[1].startswith('Пиши'))
        bad=Client([EN]*3)
        with self.assertRaisesRegex(ValueError,'analysis_language_mismatch') as err:
            generate(bad,system,{},model_schema(AnalysisResult11),cfg,[1])
        self.assertEqual(len(bad.systems),3)
        self.assertEqual(err.exception.language_metrics['language_attempts'],3)

class QueueHotfixTests(Fixture):
    def test_independent_jobs_continue_and_restart_never_retries_failed_language(self):
        self.do_import();build_episodes(self.repo,self.config)
        original=[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages')]
        with self.repo.db:
            self.repo.checkpoint('spec:test-dependent',{'key':'test-dependent','period':'2023-01','level':0,'sources':['e:1'],'coverage':coverage(self.repo)})
            self.repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('period','test-dependent')")
        class BadFirst(FakeClient):
            def chat(self,system,payload,schema):
                if payload.get('episode_id')==1:
                    self.calls+=1
                    return dump(result(EN)),{'eval_count':10},1
                return super().chat(system,payload,schema)
        out=run(self.repo,self.config,BadFirst(self.config),15)
        self.assertGreater(out['completed'],0);self.assertEqual(out['stop_reason'],'language_jobs_need_review')
        self.assertIsNone(self.repo.db.execute('SELECT * FROM episode_results WHERE episode_id=1').fetchone())
        self.assertIsNone(self.repo.get_checkpoint('global_root'))
        self.assertEqual(tuple(self.repo.db.execute("SELECT status,attempts FROM analysis_jobs WHERE target='test-dependent'").fetchone()),('pending',0))
        failed=json.loads(self.repo.db.execute("SELECT metrics FROM model_runs WHERE error_code='analysis_language_mismatch'").fetchone()[0])
        self.assertEqual(failed['language_attempts'],3)
        runs=self.repo.db.execute('SELECT count(*) FROM model_runs').fetchone()[0]
        self.repo.close();self.repo=Repository(self.config.db);self.addCleanup(self.repo.close)
        fake=FakeClient(self.config);again=run(self.repo,self.config,fake,15)
        self.assertEqual(fake.calls,0);self.assertEqual(again['completed'],0)
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM model_runs').fetchone()[0],runs)
        self.assertEqual(original,[tuple(r) for r in self.repo.db.execute('SELECT * FROM messages')])
        service=ResearchService(self.config)
        self.assertEqual(service.retry_language()['queued'],1)
        run(self.repo,self.config,FakeClient(self.config),15)
        self.assertIsNotNone(self.repo.get_checkpoint('global_root'))

class QuoteHotfixTests(Fixture):
    def setUp(self):
        super().setUp();self.do_import();build_episodes(self.repo,self.config)
        run(self.repo,self.config,FakeClient(self.config),15)
        self.export=ResearchExport(ResearchService(self.config))
        self.d=self.export.create(ExportOptions(quotes=True,anonymization='reviewed_terms'))
    def test_actual_quotes_search_hash_approval_and_preservation_after_exclusion(self):
        ident=self.d['draft_id'];page=self.export.quotes(ident)
        self.assertTrue(page['data']);self.assertLessEqual(len(page['data']),5)
        q=page['data'][0]
        actual=[]
        for n in range(1,self.d['preview_pages']['evidence']+1):actual.extend(self.export.preview(ident,'evidence',n)['data'])
        self.assertEqual(q['text'],next(x['text'] for x in actual if x['id']==q['id']))
        with self.assertRaisesRegex(ValueError,'research_draft_changed'):self.export.mark_quote(ident,q['id'],'0'*64)
        self.export.mark_quote(ident,q['id'],q['review_digest'])
        self.assertEqual(self.export.quotes(ident,status='reviewed')['total'],1)
        self.assertTrue(self.export.quotes(ident,query=q['text'][:6].upper())['total'])
        other=next(x for x in actual if x['id']!=q['id'])
        new=self.export.exclude(ident,other['id'])
        reviewed=self.export.quotes(ident,status='reviewed')['data']
        self.assertIn(q['id'],[x['id'] for x in reviewed])
        self.assertEqual(self.export.quotes(ident,status='excluded')['data'][0]['id'],other['id'])
        self.assertNotEqual(new['sha256'],self.d['sha256'])
        with self.assertRaisesRegex(ValueError,'research_draft_changed'):self.export.release(ident,self.d['sha256'],True)
    def test_all_page_approvals_confirm_actual_quotes_and_release_zip(self):
        ident=self.d['draft_id']
        for section,pages in self.d['preview_pages'].items():
            for page in range(1,pages+1):
                p=self.export.preview(ident,section,page);self.export.mark_reviewed(ident,section,page,p['review_digest'])
        status=self.export.status(ident)
        self.assertEqual(status['quote_review']['unreviewed'],0)
        self.export.release(ident,status['sha256'],True)
        self.assertTrue(self.export.download(ident).is_file())
