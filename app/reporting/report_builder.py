"""Static local HTML and JSONL. No web server, scripts, remote fonts or images."""
import html
import json
import os
from pathlib import Path
from urllib.parse import quote
from app.database.repository import dump
from app.privacy.anonymizer import shareable
from app.llm.response_validator import references
from .statistics import statistics
from .exporter import atomic_json, write_draft
from app.importers.attribution import for_message
from app.analysis.attribution_review import summary as attribution_summary

HEADER = '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'"><title>RDA — private local report</title><style>body{font:16px system-ui;max-width:1100px;margin:2rem auto;padding:1rem;line-height:1.5}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f5f6;padding:1rem}a{color:#205aa0}section{border-top:1px solid #ccc;margin:2rem 0}h1,h2{line-height:1.2}</style><body>'

def pretty(value):
    return '<pre>' + html.escape(json.dumps(value, ensure_ascii=False, indent=2)) + '</pre>'

def evidence_file(mid):
    return f'evidence-{mid // 500}.html'

def evidence_links(ids):
    return ' '.join(f'<a href="{evidence_file(mid)}#message{mid}">#{mid}</a>' for mid in sorted(ids))

def build_report(repo, config):
    config.setup()
    directory = config.reports_dir / 'private'
    stats = statistics(repo, config.gap_hours)
    root_key = repo.get_checkpoint('global_root')
    root = repo.db.execute('SELECT * FROM period_results WHERE result_key=?', (root_key,)).fetchone() if root_key else None
    summary = {'format': 'rda-private-v1', 'statistics': stats, 'global_root': root_key,
               'forwarded_attribution_review':attribution_summary(repo),
               'global_result': json.loads(root['result']) if root else None,
               'status': repo.counts(), 'privacy': 'PRIVATE: contains personal data and unverified model inferences',
               'interpretation': 'Retrospective research aid; no diagnosis or proof of intentions. Read counterevidence and reviews.'}
    atomic_json(directory / 'summary.json', summary)
    for table in ('episode_results', 'period_results', 'model_runs', 'hypotheses', 'evidence'):
        temp = directory / (table + '.jsonl.tmp')
        with temp.open('w', encoding='utf-8') as out:
            for row in repo.db.execute('SELECT * FROM ' + table):
                record = dict(row)
                for field in ('result', 'message_ids', 'warnings', 'parameters', 'metrics', 'coverage', 'source_keys', 'details'):
                    if field in record:
                        record[field] = json.loads(record[field])
                out.write(dump(record) + '\n')
        os.replace(temp, directory / (table + '.jsonl'))
    # Deduplicate evidence IDs once, avoiding an archive-sized Python object.
    repo.db.execute('CREATE TEMP TABLE IF NOT EXISTS report_ids(id INTEGER PRIMARY KEY)')
    repo.db.execute('DELETE FROM report_ids')
    repo.db.execute('INSERT OR IGNORE INTO report_ids SELECT value FROM episode_results,json_each(episode_results.message_ids)')
    evidence_handle = None
    current_file = None
    with (directory / 'source_evidence.jsonl.tmp').open('w', encoding='utf-8') as jsonout:
        try:
            for row in repo.db.execute('SELECT m.*,p.alias FROM report_ids i JOIN messages m ON m.id=i.id LEFT JOIN participants p ON p.id=m.participant_id ORDER BY m.id'):
                filename = evidence_file(row['id'])
                if filename != current_file:
                    if evidence_handle:
                        evidence_handle.write('</body></html>')
                        evidence_handle.close()
                        os.replace(directory / (current_file + '.tmp'), directory / current_file)
                    current_file = filename
                    evidence_handle = (directory / (filename + '.tmp')).open('w', encoding='utf-8')
                    evidence_handle.write(HEADER)
                record = {k: row[k] for k in ('id', 'alias', 'timestamp', 'text', 'source_file', 'source_anchor', 'reply_to')}
                record.update(for_message(repo,row))
                source_root = config.data_dir / ('synthetic/export' if config.mode == 'synthetic' else 'raw/Chat Export')
                url = (source_root / row['source_file']).resolve().as_uri() + '#' + row['source_anchor']
                record['local_source'] = url
                jsonout.write(dump(record) + '\n')
                forwarded_note=' [пересланное сообщение — слова исходного автора]' if record['is_forwarded'] else ''
                evidence_handle.write(f'<section id="message{row["id"]}"><h2>#{row["id"]} {html.escape(row["alias"] or "unknown")}{forwarded_note}</h2><a href="{html.escape(url, quote=True)}">Исходный HTML</a>' + pretty(record) + '</section>')
        finally:
            if evidence_handle and not evidence_handle.closed:
                evidence_handle.write('</body></html>')
                evidence_handle.close()
                os.replace(directory / (current_file + '.tmp'), directory / current_file)
    os.replace(directory / 'source_evidence.jsonl.tmp', directory / 'source_evidence.jsonl')
    for period_row in repo.db.execute('SELECT DISTINCT period_key FROM episodes ORDER BY period_key'):
        period = period_row[0]
        filename = f'episodes-{period}.html'
        with (directory / (filename + '.tmp')).open('w', encoding='utf-8') as out:
            out.write(HEADER + '<h1>Эпизоды: ' + html.escape(period) + '</h1>')
            for row in repo.db.execute('SELECT e.*,r.result,r.message_ids,r.run_id FROM episodes e LEFT JOIN episode_results r ON r.episode_id=e.id WHERE e.period_key=? ORDER BY e.id', (period,)):
                record = dict(row)
                if record['result']:
                    record['result'] = json.loads(record['result'])
                    record['message_ids'] = json.loads(record['message_ids'])
                out.write(f'<section id="episode{row["id"]}"><h2>Эпизод {row["id"]}</h2>' + pretty(record))
                if row['result']:
                    out.write(evidence_links(json.loads(row['message_ids'])))
                    review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + str(row['id']),)).fetchone()
                    out.write('<h3>Критическая проверка</h3>' + pretty(json.loads(review[0]) if review else {'status': 'pending'}))
                out.write('</section>')
            out.write('</body></html>')
        os.replace(directory / (filename + '.tmp'), directory / filename)
    with (directory / 'index.html.tmp').open('w', encoding='utf-8') as out:
        out.write(HEADER + '<h1>Relationship Dynamics Analyzer — приватный отчёт</h1><p>Содержит личные данные. Наблюдения, гипотезы и неизвестные обстоятельства разделены. Выводы модели требуют проверки; это не клиническая оценка.</p>')
        out.write(pretty(summary))
        for row in repo.db.execute('SELECT * FROM period_results WHERE level>=0 ORDER BY period_key,level,result_key'):
            result = json.loads(row['result'])
            out.write('<section><h2>' + html.escape(row['result_key']) + '</h2>' + pretty({'coverage': json.loads(row['coverage']), 'result': result, 'run_id': row['run_id'], 'sources': json.loads(row['source_keys'])}))
            out.write(evidence_links(references(result)))
            review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + row['result_key'],)).fetchone()
            out.write('<h3>Критическая проверка</h3>' + pretty(json.loads(review[0]) if review else {'status': 'pending'}))
            out.write('</section>')
        for row in repo.db.execute('SELECT DISTINCT period_key FROM episodes ORDER BY period_key'):
            out.write(f'<p><a href="episodes-{row[0]}.html">Эпизоды {html.escape(row[0])}</a></p>')
        out.write('</body></html>')
    os.replace(directory / 'index.html.tmp', directory / 'index.html')
    repo.db.commit()
    draft = write_draft(config.reports_dir / 'shareable', shareable(repo, stats))
    return {'private_report': str(directory / 'index.html'), **draft}
