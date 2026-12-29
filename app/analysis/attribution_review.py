"""Flag legacy attribution risks; explicit episode-only retries keep old results."""
import json
from contextlib import nullcontext
from app.database.repository import dump, now
from app.importers.attribution import POLICY


def state(repo, kind, target):
    if not repo.db.execute("SELECT 1 FROM sqlite_master WHERE name='attribution_reviews'").fetchone():
        return 'not_audited'
    row = repo.db.execute('SELECT status FROM attribution_reviews WHERE kind=? AND target=?', (kind, str(target))).fetchone()
    return row[0] if row else 'not_flagged'


def audit(repo, transactional=True):
    with (repo.db if transactional else nullcontext()):
        repo.db.execute('''INSERT OR IGNORE INTO message_attribution
            SELECT id,1,NULL,'unknown','legacy_warning' FROM messages
            WHERE instr(warnings,'forwarded_content_not_authored_by_sender')>0''')
        if repo.db.execute("SELECT 1 FROM sqlite_temp_master WHERE name='forward_backfill_changed'").fetchone():
            repo.db.execute('''INSERT INTO attribution_reviews
                SELECT 'episode',cast(r.episode_id AS TEXT),'forwarding_metadata_changed_after_analysis','required'
                FROM episode_results r WHERE
                EXISTS(SELECT 1 FROM episode_messages em JOIN forward_backfill_changed c ON c.id=em.message_id WHERE em.episode_id=r.episode_id)
                OR EXISTS(SELECT 1 FROM json_each(r.message_ids) ids JOIN forward_backfill_changed c ON c.id=ids.value)
                ON CONFLICT(kind,target) DO UPDATE SET status='required',reason=excluded.reason''')
        repo.db.execute('''INSERT INTO attribution_reviews
            SELECT 'episode',cast(r.episode_id AS TEXT),'forwarded_authorship_not_verified','required'
            FROM episode_results r LEFT JOIN model_runs mr ON mr.id=r.run_id
            WHERE coalesce(json_extract(mr.parameters,'$.attribution_policy'),'')!=?
            AND (EXISTS(SELECT 1 FROM episode_messages em JOIN message_attribution a ON a.message_id=em.message_id
                        WHERE em.episode_id=r.episode_id AND a.is_forwarded=1)
              OR EXISTS(SELECT 1 FROM json_each(r.message_ids) ids JOIN message_attribution a ON a.message_id=ids.value WHERE a.is_forwarded=1))
            ON CONFLICT(kind,target) DO NOTHING''', (POLICY,))
        # Preserve summaries, but flag descendants even if compression dropped a quote.
        while True:
            changed = repo.db.execute('''INSERT OR IGNORE INTO attribution_reviews
                SELECT 'period',pr.result_key,'depends_on_forwarded_attribution_review','required' FROM period_results pr
                WHERE EXISTS(SELECT 1 FROM json_each(pr.source_keys) s JOIN attribution_reviews ar
                  ON (ar.kind='episode' AND s.value='e:'||ar.target) OR (ar.kind='period' AND s.value=ar.target))''').rowcount
            if not changed: break
    return summary(repo)


def summary(repo):
    return {'forwarded_messages': repo.db.execute('SELECT count(*) FROM message_attribution WHERE is_forwarded=1').fetchone()[0],
            'episodes_requiring_review': repo.db.execute("SELECT count(*) FROM attribution_reviews WHERE kind='episode' AND status!='resolved'").fetchone()[0],
            'summaries_requiring_review': repo.db.execute("SELECT count(*) FROM attribution_reviews WHERE kind='period' AND status!='resolved'").fetchone()[0],
            'episode_ids': [int(r[0]) for r in repo.db.execute("SELECT target FROM attribution_reviews WHERE kind='episode' AND status!='resolved' ORDER BY cast(target AS INTEGER) LIMIT 2000")],
            'ids_limit': 2000, 'no_reanalysis_started': True}


def queue(repo, episode_ids):
    ids = sorted(set(episode_ids))
    if not ids or len(ids)>100: raise ValueError('select_between_1_and_100_affected_episodes')
    with repo.db:
        for eid in ids:
            if not repo.db.execute('SELECT 1 FROM episode_results WHERE episode_id=?',(eid,)).fetchone():
                raise ValueError('episode_reset_use_normal_analysis_queue')
            status=state(repo,'episode',eid)
            if status in ('not_flagged','not_audited'):
                raise ValueError('episode_not_pending_attribution_review')
            if status in ('resolved','rechecked_pending_validation'): continue
            repo.db.execute("INSERT INTO analysis_jobs(kind,target) VALUES ('episode_recheck',?) ON CONFLICT(kind,target) DO UPDATE SET status='pending',error_code=NULL", (str(eid),))
            repo.db.execute("UPDATE attribution_reviews SET status='queued' WHERE kind='episode' AND target=?", (str(eid),))
    return ids


def archive_before_replace(repo, eid):
    old = repo.db.execute('SELECT * FROM episode_results WHERE episode_id=?', (eid,)).fetchone()
    if not old: raise ValueError('missing_original_episode_result')
    review = repo.db.execute('SELECT * FROM period_results WHERE result_key=?', ('v:'+str(eid),)).fetchone()
    repo.db.execute('INSERT INTO result_revisions(episode_id,run_id,archived_at,payload) VALUES (?,?,?,?)',
                    (eid,old['run_id'],now(),dump({'episode_result':dict(old),'critical_review':dict(review) if review else None,
                                               'reason':'forwarded_authorship_reanalysis'})))
    repo.db.execute('DELETE FROM episode_results WHERE episode_id=?', (eid,))
    repo.db.execute('DELETE FROM period_results WHERE result_key=?', ('v:'+str(eid),))
    # Old model_runs, hypotheses/evidence and context_facts remain for comparison.
    repo.db.execute("UPDATE attribution_reviews SET status='rechecked_pending_validation' WHERE kind='episode' AND target=?", (str(eid),))
