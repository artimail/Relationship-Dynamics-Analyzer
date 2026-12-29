"""Confirmed, transactional reset of derived results. Original tables are read-only.

The private backup contains analytical tables only, not messages or segmentation.
No model is called here. Callers must hold the existing runtime file lock.
"""
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Literal
from pydantic import Field, model_validator
from app.database.repository import dump, now
from app.llm.response_validator import StrictModel

ORIGINALS = {'messages','participants','imports','episodes','episode_messages','message_attribution'}
BACKUP_TABLES = ('analysis_jobs','model_runs','episode_results','period_results','hypotheses',
                 'evidence','context_facts','attribution_reviews','result_revisions')
ERRORS = {'reset_confirmation_required','reset_preview_changed','reset_empty_selection',
          'reset_unknown_episode','reset_cancelled','reset_backup_failed','reset_scope_too_large',
          'no_reset_selection_to_resume','analysis_results_reset_build_new_export','report_outdated_after_reset'}


class ResetSelection(StrictModel):
    mode: Literal['ids','first21','all_processed'] = 'first21'
    episode_ids: list[int] = Field(default_factory=list,max_length=1000)

    @model_validator(mode='after')
    def valid(self):
        if self.mode=='ids' and (not self.episode_ids or any(n<1 or n>2**63-1 for n in self.episode_ids)):
            raise ValueError('reset_unknown_episode')
        if self.mode!='ids' and self.episode_ids: raise ValueError('reset_unknown_episode')
        return self


def _temp(db):
    for sql in ('CREATE TEMP TABLE IF NOT EXISTS reset_episodes(id INTEGER PRIMARY KEY)',
                'CREATE TEMP TABLE IF NOT EXISTS reset_nodes(key TEXT PRIMARY KEY)',
                'CREATE TEMP TABLE IF NOT EXISTS reset_runs(id INTEGER PRIMARY KEY)'):
        db.execute(sql)
    for table in ('reset_episodes','reset_nodes','reset_runs'): db.execute('DELETE FROM '+table)


def _plan(repo, selection, config):
    db=repo.db
    _temp(db)
    if selection.mode=='ids':
        for eid in sorted(set(selection.episode_ids)):
            if not db.execute('SELECT 1 FROM episodes WHERE id=?',(eid,)).fetchone(): raise ValueError('reset_unknown_episode')
            db.execute('INSERT INTO reset_episodes VALUES (?)',(eid,))
    elif selection.mode=='all_processed':
        db.execute('INSERT INTO reset_episodes SELECT episode_id FROM episode_results')
    else:
        # Chronological episodes, not arbitrary IDs assigned by later splitting.
        db.execute('''INSERT INTO reset_episodes SELECT e.id FROM episodes e JOIN episode_messages em ON em.episode_id=e.id
            JOIN messages m ON m.id=em.message_id GROUP BY e.id
            ORDER BY min(m.timestamp) IS NULL,min(m.timestamp),min(m.id),min(em.span_start),e.id LIMIT 21''')
    selected=db.execute('SELECT count(*) FROM reset_episodes').fetchone()[0]
    if not selected: raise ValueError('reset_empty_selection')
    # Both saved and planned hierarchy nodes can depend on the selected leaves.
    while True:
        changed=db.execute('''INSERT OR IGNORE INTO reset_nodes SELECT pr.result_key FROM period_results pr
            WHERE EXISTS(SELECT 1 FROM json_each(pr.source_keys) s WHERE
                s.value IN (SELECT 'e:'||id FROM reset_episodes) OR s.value IN (SELECT key FROM reset_nodes))
            OR pr.result_key IN (SELECT 'v:'||id FROM reset_episodes)''').rowcount
        changed+=db.execute('''INSERT OR IGNORE INTO reset_nodes SELECT substr(c.key,6) FROM checkpoints c
            WHERE c.key LIKE 'spec:%' AND EXISTS(SELECT 1 FROM json_each(c.value,'$.sources') s
                WHERE s.value IN (SELECT 'e:'||id FROM reset_episodes) OR s.value IN (SELECT key FROM reset_nodes))''').rowcount
        if not changed: break
    db.execute('''INSERT OR IGNORE INTO reset_runs SELECT mr.id FROM model_runs mr JOIN analysis_jobs j ON j.id=mr.job_id
        WHERE (j.kind IN ('episode','episode_recheck','validation') AND j.target IN (SELECT cast(id AS TEXT) FROM reset_episodes))
        OR (j.kind IN ('period','global','validation') AND j.target IN (SELECT key FROM reset_nodes))''')
    db.execute('INSERT OR IGNORE INTO reset_runs SELECT run_id FROM episode_results WHERE episode_id IN (SELECT id FROM reset_episodes) AND run_id IS NOT NULL')
    db.execute('INSERT OR IGNORE INTO reset_runs SELECT run_id FROM period_results WHERE result_key IN (SELECT key FROM reset_nodes) AND run_id IS NOT NULL')
    direct=db.execute('''SELECT count(*),coalesce(sum(json_array_length(result,'$.observations')),0),
        coalesce(sum(json_array_length(result,'$.hypotheses')),0) FROM episode_results WHERE episode_id IN (SELECT id FROM reset_episodes)''').fetchone()
    depend=db.execute('''SELECT count(*),coalesce(sum(coalesce(json_array_length(result,'$.observations'),0)+coalesce(json_array_length(result,'$.fact_issues'),0)),0),
        coalesce(sum(json_array_length(result,'$.hypotheses')),0) FROM period_results WHERE result_key IN (SELECT key FROM reset_nodes)''').fetchone()
    value={'selection':selection.model_dump(),'selected_episodes':selected,'processed_episodes':direct[0],
           'observations':direct[1]+depend[1],'hypotheses':direct[2]+depend[2],
           'direct_observations':direct[1],'direct_hypotheses':direct[2],
           'dependent_results':depend[0],
           'hypothesis_records':db.execute('SELECT count(*) FROM hypotheses WHERE run_id IN (SELECT id FROM reset_runs)').fetchone()[0],
           'original_messages':db.execute('SELECT count(*) FROM messages').fetchone()[0],
           'episode_ids': [r[0] for r in db.execute('SELECT id FROM reset_episodes ORDER BY id LIMIT 100')],
           'can_analyze_selected':selected<=100,'model':config.model,
           'analysis_language':config.analysis_language,'originals_will_not_be_modified':True}
    h=hashlib.sha256(dump(value).encode())
    # Bind confirmation to actual current results and generation settings.
    h.update(dump({k:getattr(config,k) for k in ('num_ctx','num_predict','temperature','seed')}).encode())
    for sql in ('SELECT * FROM episode_results WHERE episode_id IN (SELECT id FROM reset_episodes) ORDER BY episode_id',
                'SELECT * FROM period_results WHERE result_key IN (SELECT key FROM reset_nodes) ORDER BY result_key',
                'SELECT * FROM hypotheses WHERE run_id IN (SELECT id FROM reset_runs) ORDER BY id',
                'SELECT key,value FROM checkpoints WHERE key="analysis_reset_generation"',
                'SELECT id FROM reset_episodes ORDER BY id','SELECT key FROM reset_nodes ORDER BY key'):
        for row in db.execute(sql): h.update(dump(tuple(row)).encode())
    value['sha256']=h.hexdigest()
    return value


def preview(repo, config, selection):
    repo.db.execute('BEGIN')
    try: return _plan(repo,selection,config)
    finally: repo.db.rollback()


def _backup(repo, folder, plan, should_stop):
    folder.mkdir(parents=True,exist_ok=True)
    file=folder/(uuid.uuid4().hex+'.sqlite3')
    temporary=file.with_suffix('.tmp')
    target=sqlite3.connect(temporary)
    try:
        target.execute('PRAGMA synchronous=FULL')
        with target:
            target.execute('CREATE TABLE backup_manifest(key TEXT PRIMARY KEY,value TEXT)')
            target.execute('INSERT INTO backup_manifest VALUES (?,?)',('metadata',dump({'format':'rda-derived-backup-v1','created_at':now(),'plan':plan,'original_tables_included':False})))
            for table in BACKUP_TABLES:
                if should_stop(): raise ValueError('reset_cancelled')
                schema=repo.db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                if not schema: continue
                target.execute(schema[0])
                columns=repo.db.execute('PRAGMA table_info('+table+')').fetchall()
                marks=','.join('?' for _ in columns)
                cursor=repo.db.execute('SELECT * FROM '+table)
                while True:
                    rows=cursor.fetchmany(256)
                    if not rows: break
                    if should_stop(): raise ValueError('reset_cancelled')
                    target.executemany('INSERT INTO '+table+' VALUES ('+marks+')',(tuple(r) for r in rows))
            target.execute('CREATE TABLE checkpoints(key TEXT PRIMARY KEY,value TEXT)')
            target.executemany('INSERT INTO checkpoints VALUES (?,?)',
                (tuple(r) for r in repo.db.execute("SELECT key,value FROM checkpoints WHERE key='global_root' OR key LIKE 'period_root:%' OR key LIKE 'scope_root:%' OR key LIKE 'spec:%'")))
        if target.execute('PRAGMA quick_check').fetchone()[0]!='ok': raise ValueError('reset_backup_failed')
        target.close()
        temporary.replace(file)
        h=hashlib.sha256()
        with file.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b''): h.update(chunk)
        return {'name':file.name,'sha256':h.hexdigest(),'bytes':file.stat().st_size,'contains_original_messages':False}
    finally:
        target.close()
        temporary.unlink(missing_ok=True)


def perform(repo,config,selection,expected_sha256,confirmed,should_stop=lambda:False,on_backup=None):
    if not confirmed: raise ValueError('reset_confirmation_required')
    db=repo.db
    def guard(action,table,*args):
        if action in (sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE,sqlite3.SQLITE_DELETE) and (table or '').lower() in ORIGINALS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    db.set_authorizer(guard)
    try:
        db.execute('BEGIN IMMEDIATE')
        plan=_plan(repo,selection,config)
        if plan['sha256']!=expected_sha256: raise ValueError('reset_preview_changed')
        backup=_backup(repo,config.data_dir/'processed'/'analysis_backups',plan,should_stop)
        if on_backup: on_backup(backup)
        if should_stop(): raise ValueError('reset_cancelled')
        # All mutations below are in the same transaction as the checked plan.
        db.execute('DELETE FROM evidence WHERE hypothesis_id IN (SELECT id FROM hypotheses WHERE run_id IN (SELECT id FROM reset_runs))')
        db.execute('DELETE FROM hypotheses WHERE run_id IN (SELECT id FROM reset_runs)')
        db.execute('DELETE FROM context_facts WHERE episode_id IN (SELECT id FROM reset_episodes) OR run_id IN (SELECT id FROM reset_runs)')
        db.execute('DELETE FROM episode_results WHERE episode_id IN (SELECT id FROM reset_episodes)')
        db.execute('DELETE FROM period_results WHERE result_key IN (SELECT key FROM reset_nodes)')
        db.execute("UPDATE analysis_jobs SET status='stale',error_code='invalidated_by_result_reset' WHERE kind IN ('period','global','validation') AND target IN (SELECT key FROM reset_nodes)")
        db.execute("UPDATE analysis_jobs SET status='stale',error_code='invalidated_by_result_reset' WHERE kind IN ('validation','episode_recheck') AND target IN (SELECT cast(id AS TEXT) FROM reset_episodes)")
        db.execute("INSERT INTO analysis_jobs(kind,target,status) SELECT 'episode',cast(id AS TEXT),'pending' FROM reset_episodes WHERE 1 ON CONFLICT(kind,target) DO UPDATE SET status='pending',attempts=0,error_code=NULL,started_at=NULL,finished_at=NULL")
        db.execute("UPDATE attribution_reviews SET status='required',reason='analysis_reset_pending' WHERE kind='episode' AND target IN (SELECT cast(id AS TEXT) FROM reset_episodes)")
        db.execute("UPDATE attribution_reviews SET status='required',reason='analysis_reset_invalidated' WHERE kind='period' AND target IN (SELECT key FROM reset_nodes)")
        db.execute("DELETE FROM checkpoints WHERE key IN ('global_root','last_session','last_completed_job') OR key LIKE 'period_root:%' OR key LIKE 'scope_root:%'")
        db.execute("DELETE FROM checkpoints WHERE key IN (SELECT 'spec:'||key FROM reset_nodes)")
        generation=repo.get_checkpoint('analysis_reset_generation',0)+1
        receipt={'id':uuid.uuid4().hex,'created_at':now(),'generation':generation,'plan':plan,'backup':backup,
                 'status':'reset_complete','analysis_started':False,'originals_unchanged':True}
        repo.checkpoint('analysis_reset_generation',generation)
        repo.checkpoint('analysis_reset_last',receipt)
        if plan['can_analyze_selected']:
            repo.checkpoint('analysis_reset_reanalysis',{'created_at':receipt['created_at'],'episode_ids':plan['episode_ids'],
                'status':'pending','parameters':{k:getattr(config,k) for k in ('model','analysis_language','num_ctx','num_predict','temperature','seed','request_timeout','overlap_messages')}})
        else: db.execute("DELETE FROM checkpoints WHERE key='analysis_reset_reanalysis'")
        if should_stop(): raise ValueError('reset_cancelled')
        db.commit()
        return receipt
    except BaseException:
        db.rollback()
        raise
    finally:
        db.set_authorizer(None)
