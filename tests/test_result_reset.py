import hashlib
import sqlite3
from contextlib import closing
from unittest.mock import patch
from .common import Fixture
from .test_resume import FakeClient
from app.analysis.result_reset import ResetSelection, preview, perform, ORIGINALS
from app.segmentation.episode_builder import build_episodes
from app.scheduler.job_manager import run


class ResetTests(Fixture):
    def setUp(self):
        super().setUp()
        self.do_import()
        build_episodes(self.repo,self.config)
        run(self.repo,self.config,FakeClient(self.config),15)
        # Expand only this disposable synthetic fixture to 30 independent episodes.
        template=self.repo.db.execute('SELECT * FROM episode_results LIMIT 1').fetchone()
        with self.repo.db:
            for eid in range(8,31):
                self.repo.db.execute('INSERT OR IGNORE INTO episodes VALUES (?,?,1,?,?,1)',(eid,'fake-'+str(eid),'2023-01','synthetic'))
                self.repo.db.execute('INSERT OR IGNORE INTO episode_messages VALUES (?,1,0,1)',(eid,))
                self.repo.db.execute("INSERT OR IGNORE INTO analysis_jobs(kind,target,status) VALUES ('episode',?,'completed')",(str(eid),))
                self.repo.db.execute('INSERT OR IGNORE INTO episode_results VALUES (?,?,?,?,?)',(eid,*tuple(template)[1:]))
        self.original={t:[tuple(r) for r in self.repo.db.execute('SELECT * FROM '+t)] for t in ORIGINALS}

    def check_original(self):
        for t,rows in self.original.items():
            self.assertEqual(rows,[tuple(r) for r in self.repo.db.execute('SELECT * FROM '+t)],t)

    def test_first21_backup_and_selective_reanalysis(self):
        selection=ResetSelection()
        p=preview(self.repo,self.config,selection)
        self.assertEqual(p['selected_episodes'],21)
        unaffected=dict(self.repo.db.execute('SELECT episode_id,result FROM episode_results WHERE episode_id NOT IN ('+','.join('?' for _ in p['episode_ids'])+')',p['episode_ids']))
        receipt=perform(self.repo,self.config,selection,p['sha256'],True)
        backup=self.config.data_dir/'processed'/'analysis_backups'/receipt['backup']['name']
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(),receipt['backup']['sha256'])
        with closing(sqlite3.connect(backup)) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse(tables & ORIGINALS)
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')
            self.assertEqual(db.execute('SELECT count(*) FROM episode_results').fetchone()[0],30)
        self.assertEqual(self.repo.counts()['episode_results'],9)
        self.assertIsNone(self.repo.get_checkpoint('global_root'))
        fake=FakeClient(self.config)
        out=run(self.repo,self.config,fake,15,only_episode_ids=p['episode_ids'],selected_kind='episode')
        self.assertEqual(out['stop_reason'],'selected_episodes_complete')
        self.assertEqual(fake.calls,42)
        for eid,result in unaffected.items():
            self.assertEqual(self.repo.db.execute('SELECT result FROM episode_results WHERE episode_id=?',(eid,)).fetchone()[0],result)
        self.check_original()

    def test_confirmation_hash_and_rollback_after_backup(self):
        s=ResetSelection(mode='ids',episode_ids=[1])
        p=preview(self.repo,self.config,s)
        for confirmed,digest,reason in ((False,p['sha256'],'confirmation'),(True,'0'*64,'preview_changed')):
            with self.assertRaisesRegex(ValueError,reason): perform(self.repo,self.config,s,digest,confirmed)
        before=[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')]
        def fail(_): raise RuntimeError('synthetic_failure_after_backup')
        with self.assertRaisesRegex(RuntimeError,'synthetic_failure'):
            perform(self.repo,self.config,s,p['sha256'],True,on_backup=fail)
        self.assertEqual(before,[tuple(r) for r in self.repo.db.execute('SELECT * FROM episode_results')])
        self.assertEqual(len(list((self.config.data_dir/'processed'/'analysis_backups').glob('*.sqlite3'))),1)
        self.check_original()

    def test_all_processed_and_cancel_atomic(self):
        s=ResetSelection(mode='all_processed');p=preview(self.repo,self.config,s)
        self.assertEqual(p['selected_episodes'],30)
        with self.assertRaisesRegex(ValueError,'reset_cancelled'):
            perform(self.repo,self.config,s,p['sha256'],True,should_stop=lambda:True)
        self.assertEqual(self.repo.counts()['episode_results'],30)
        self.check_original()

    def test_old_research_draft_is_blocked_after_reset(self):
        from app.reporting.research_export import ResearchExport, ExportOptions
        from app.web.service import ResearchService
        export=ResearchExport(ResearchService(self.config))
        status=export.create(ExportOptions(quotes=False))
        selection=ResetSelection(mode='ids',episode_ids=[1])
        plan=preview(self.repo,self.config,selection)
        perform(self.repo,self.config,selection,plan['sha256'],True)
        with self.assertRaisesRegex(ValueError,'analysis_results_reset_build_new_export'):
            export.preview(status['draft_id'],'summary',1)

    def test_mutation_failure_rolls_back_all_derived_deletions(self):
        selection=ResetSelection(mode='ids',episode_ids=[1])
        plan=preview(self.repo,self.config,selection)
        before=[tuple(r) for r in self.repo.db.execute('SELECT * FROM hypotheses')]
        self.repo.db.execute("CREATE TEMP TRIGGER fail_reset BEFORE DELETE ON episode_results BEGIN SELECT RAISE(ABORT,'synthetic_mutation_failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'synthetic_mutation_failure'):
            perform(self.repo,self.config,selection,plan['sha256'],True)
        self.assertEqual(before,[tuple(r) for r in self.repo.db.execute('SELECT * FROM hypotheses')])
        self.assertEqual(self.repo.counts()['episode_results'],30)
        self.assertIsNone(self.repo.get_checkpoint('analysis_reset_last'))
        self.check_original()
