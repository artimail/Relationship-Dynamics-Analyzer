"""Read-only, disk-backed export of existing results. No inference or networking.

Only nine allowlisted files can enter a package. Private review.sqlite retains
local record mappings and is deliberately never downloadable or archived.
"""
import hashlib
import json
import math
import re
import sqlite3
import threading
import uuid
import zipfile
from collections import Counter
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import Field, model_validator
from app import __version__
from app.database.repository import dump, now
from app.llm.response_validator import StrictModel, Dimension, references
from app.importers.attribution import for_message
from app.analysis.attribution_review import state as attribution_state
from app.privacy.research_redactor import ResearchRedactor
from app.reporting.exporter import atomic_json

FILES = ('manifest.json', 'overview.json', 'timeline.json', 'patterns.json',
         'hypotheses.json', 'evidence.jsonl', 'quality_report.json', 'limitations.md', 'README.md')
ERRORS = {'research_export_busy', 'research_draft_not_found', 'research_invalid_filter',
          'research_review_incomplete', 'research_draft_changed', 'research_confirmation_required',
          'research_not_released', 'research_invalid_page'}
LIMITATIONS = '''# Ограничения исследования

Это экспорт ранее сохранённых выводов локальной модели, а не новая экспертиза.
Наблюдения, психологические гипотезы и неизвестные обстоятельства различаются.
Нет невербального контекста, личных встреч и телефонных разговоров. Внутренние
мотивы и диагнозы достоверно не устанавливаются по переписке.
Покрытие не означает репрезентативность или достоверность. Отсутствующее
наблюдение не означает отсутствия поведения. Категории не являются словарём
значений слов. Группы категорий не доказывают общий психологический механизм.
Части одного разговора объединены по parent_key, а повторения вывода модели
не повышают уверенность. Ошибки исходной сегментации могут сохраниться.
Вторая проверка той же моделью не является независимой экспертной оценкой.
Число цитат ограничено существующими ссылками; выборка не статистическая.
Цитаты дословны: рискованные фрагменты исключены целиком, не переписаны.
Контекст ограничен соседями внутри исходного разговора и выбранного диапазона;
он может быть неполным. Ирония, идиомы и шутки требуют прочтения контекста.
Периоды обозначены относительно первого месяца архива; точные даты исключены.
Автоматическое обезличивание и ручная проверка не гарантируют анонимность:
уникальные обстоятельства и косвенные идентификаторы могут быть не обнаружены.
Перед внешней передачей проверьте весь пакет, в том числе свободный текст модели.
Никакая внешняя передача автоматически не выполняется.
'''
README = '''# RDA Research Export, формат 1.0

Пакет содержит существующие результаты, без нового вызова LLM. hypotheses.json
содержит observations, hypotheses и сохранённые критические проверки. Это
предположения модели, не доказанные мотивы. Уверенность сохранена без повышения.
patterns.json группирует одинаковые категории по независимым разговорам;
она не объединяет разные гипотезы в один вывод. timeline.json содержит месяцы,
кварталы и годы, относительные началу архива. null означает «не наблюдалось в
результатах / неизвестно», а не нулевую частоту поведения.
evidence.jsonl: одна строка — одно сообщение с дословным соседним контекстом.
author/sender Р1/Р2 — участник, доставивший запись в чат. При is_forwarded=true
это не автор пересланных слов: его эмоции, позицию и отказ нельзя автоматически
приписывать отправителю. original_author обезличен либо неизвестен;
attribution_status описывает доступность метки автора, а не проверенную личность.
Выводы с attribution_review=required/queued требуют повторной проверки.
Локальные source_ref — непрозрачные ссылки. Их соответствия базе
остались только в защищённом локальном черновике. Оригинальные Telegram ID,
пути и имена файлов не экспортируются. Контекст не дополнен моделью.
Каждый claim содержит модель, digest, язык и версию промпта, если сохранены.
manifest.json содержит SHA-256 остальных восьми файлов; сам себя не хеширует.
Ручное подтверждение относится к конкретному набору хешей. Оно не является
гарантией анонимности. Передайте архив вручную только после собственной проверки.
'''


class ExportOptions(StrictModel):
    mode: Literal['compact', 'extended', 'custom'] = 'compact'
    start: str | None = None
    end: str | None = None
    participants: list[Literal['P1', 'P2']] = Field(default_factory=lambda: ['P1', 'P2'], min_length=1, max_length=2)
    categories: list[Dimension] = Field(default_factory=list, max_length=10)
    hypothesis_ids: list[int] = Field(default_factory=list, max_length=100)
    evidence_count: int = Field(default=3, ge=2, le=5)
    context_depth: int = Field(default=2, ge=1, le=5)
    quotes: bool = False
    anonymization: Literal['strict', 'reviewed_terms'] = 'strict'
    sensitive_terms: list[str] = Field(default_factory=list, max_length=150)

    @model_validator(mode='after')
    def validate_filters(self):
        try:
            if self.start: date.fromisoformat(self.start)
            if self.end: date.fromisoformat(self.end)
            if self.start and self.end and self.start > self.end: raise ValueError()
            if any(not 1 <= len(t) <= 120 for t in self.sensitive_terms): raise ValueError()
        except ValueError:
            raise ValueError('research_invalid_filter') from None
        return self


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''): h.update(block)
    return h.hexdigest()


def rows_json(path, rows, jsonl=False):
    with path.open('w', encoding='utf-8', newline='\n') as out:
        if not jsonl: out.write('[')
        first = True
        for value in rows:
            if not first and not jsonl: out.write(',\n')
            out.write(dump(value))
            if jsonl: out.write('\n')
            first = False
        if not jsonl: out.write(']\n')


@contextmanager
def scratch(folder):
    db = sqlite3.connect(folder / 'review.sqlite')
    db.row_factory = sqlite3.Row
    db.create_function('casefold',1,lambda value:(value or '').casefold())
    db.execute('CREATE TABLE IF NOT EXISTS quote_content(token TEXT PRIMARY KEY,data TEXT,digest TEXT,excluded INTEGER DEFAULT 0)')
    db.execute('CREATE TABLE IF NOT EXISTS quote_reviews(token TEXT PRIMARY KEY,digest TEXT)')
    db.execute('CREATE INDEX IF NOT EXISTS quotes_active ON quote_content(excluded,token,digest)')
    try:
        with db:
            yield db
    finally:
        db.close()


class ResearchExport:
    def __init__(self, service):
        self.service = service
        self.lock = threading.Lock()

    def folder(self, identifier):
        if not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise ValueError('research_draft_not_found')
        root = self.service.config.reports_dir / 'private' / 'research'
        folder = root / identifier
        if not folder.is_dir() or folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
            raise ValueError('research_draft_not_found')
        return folder

    def create(self, options):
        if not self.lock.acquire(blocking=False): raise ValueError('research_export_busy')
        try:
            identifier = uuid.uuid4().hex
            folder = self.service.config.reports_dir / 'private' / 'research' / identifier
            folder.mkdir(parents=True)
            with scratch(folder) as temp, self.service.repo() as repo:
                repo.db.execute('BEGIN')  # Consistent read-only snapshot, never migrations.
                self._collect(repo.db, temp, options)
                self._render(folder, temp)
            return self.status(identifier)
        finally:
            self.lock.release()

    def _collect(self, db, temp, opt):
        temp.executescript('''
          CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
          CREATE TABLE episodes(id INTEGER PRIMARY KEY,parent TEXT,token TEXT,month INTEGER,analyzed INTEGER);
          CREATE TABLE claims(id TEXT PRIMARY KEY,episode INTEGER,category TEXT,kind TEXT,data TEXT);
          CREATE TABLE links(claim TEXT,message INTEGER,polarity TEXT,selected INTEGER DEFAULT 0,PRIMARY KEY(claim,message,polarity));
          CREATE TABLE sources(key TEXT PRIMARY KEY,token TEXT,episode INTEGER);
          CREATE TABLE source_members(key TEXT,episode INTEGER,PRIMARY KEY(key,episode));
          CREATE TABLE local_origins(claim TEXT PRIMARY KEY,run INTEGER,item_index INTEGER,kind TEXT);
          CREATE TABLE page_offsets(section TEXT,page INTEGER,offset INTEGER,PRIMARY KEY(section,page));
          CREATE TABLE evidence(message INTEGER PRIMARY KEY,token TEXT,data TEXT,excluded INTEGER DEFAULT 0);
          CREATE TABLE omissions(message INTEGER PRIMARY KEY,reason TEXT);
          CREATE TABLE reviewed(section TEXT,page INTEGER,digest TEXT,PRIMARY KEY(section,page));
          CREATE INDEX claims_episode ON claims(episode);
          CREATE INDEX links_message ON links(message);
          CREATE INDEX episodes_parent ON episodes(parent);
        ''')
        quality = Counter()
        alias = {'P1': 'Р1', 'P2': 'Р2'}
        names = [(r['name'], alias.get(r['alias'], '[УЧАСТНИК]')) for r in db.execute('SELECT * FROM participants')]
        names += [(name, alias.get(participant, '[УЧАСТНИК]')) for name, participant in self.service.config.sender_aliases.items()]
        redactor = ResearchRedactor(names, opt.sensitive_terms, opt.anonymization)
        source_repo=SimpleNamespace(db=db)
        has_attribution=db.execute("SELECT 1 FROM sqlite_master WHERE name='message_attribution'").fetchone() is not None
        def clean(value):
            if isinstance(value, str): return redactor.prose(value)
            if isinstance(value, list): return [clean(v) for v in value]
            if isinstance(value, dict): return {k: clean(v) for k, v in value.items()}
            return value
        conditions = ["m.kind='message'"]
        params = []
        for field, operation in (('start', '>='), ('end', '<=')):
            if getattr(opt, field):
                conditions.append('m.local_date' + operation + '?')
                params.append(getattr(opt, field))
        conditions.append('p.alias IN (' + ','.join('?' for _ in opt.participants) + ')')
        params.extend(opt.participants)
        where = ' AND '.join(conditions)
        context_where = ' AND '.join(conditions[:-1]) + " AND p.alias IN ('P1','P2')"
        context_params = params[:-len(opt.participants)]
        earliest = db.execute("SELECT min(local_date) FROM messages WHERE kind='message'").fetchone()[0]
        base = date.fromisoformat(earliest[:10]) if earliest else date(2000, 1, 1)
        def month(value):
            if not value: return None
            try: return (int(value[:4]) - base.year) * 12 + int(value[5:7]) - base.month + 1
            except (ValueError, TypeError): return None
        months = {}
        for r in db.execute('SELECT substr(m.local_date,1,7) month,p.alias,count(*) n FROM messages m JOIN participants p ON p.id=m.participant_id WHERE ' + where + ' GROUP BY month,p.alias', params):
            key = month(r['month'])
            months.setdefault(key, {'period': key, 'messages': {'Р1': 0, 'Р2': 0}, 'categories': {}})['messages'][alias[r['alias']]] = r['n']
        # Include zero-activity months between bounds; behavioral observations stay null.
        known = [k for k in months if k is not None]
        if known:
            for k in range(min(known), max(known) + 1): months.setdefault(k, {'period': k, 'messages': {'Р1': 0, 'Р2': 0}, 'categories': {}})
        sql = '''SELECT e.id,e.parent_key,min(m.local_date) first_date,r.result,r.run_id,r.warnings,
                 mr.model,mr.digest,mr.prompt_version,mr.parameters
                 FROM episodes e JOIN episode_messages em ON em.episode_id=e.id
                 JOIN messages m ON m.id=em.message_id JOIN participants p ON p.id=m.participant_id
                 LEFT JOIN episode_results r ON r.episode_id=e.id LEFT JOIN model_runs mr ON mr.id=r.run_id
                 WHERE ''' + context_where + ' GROUP BY e.id ORDER BY e.id'
        def sources():
            for r in db.execute(sql, context_params):
                yield dict(r, source_kind='episode', source_key='e:' + str(r['id']))
            # Existing hierarchy is exported only when ALL dependencies belong to
            # this selection, preventing a first-month export leaking other months.
            pending = True
            while pending:
                pending = False
                for row in db.execute('''SELECT pr.*,mr.model,mr.digest,mr.prompt_version,mr.parameters
                    FROM period_results pr LEFT JOIN model_runs mr ON mr.id=pr.run_id WHERE pr.level>=0 ORDER BY pr.level,pr.result_key'''):
                    if temp.execute('SELECT 1 FROM sources WHERE key=?', (row['result_key'],)).fetchone(): continue
                    keys = json.loads(row['source_keys'])
                    if not keys or not all(temp.execute('SELECT 1 FROM sources WHERE key=?', (k,)).fetchone() for k in keys): continue
                    pending = True
                    yield {'id': None, 'parent_key': None, 'first_date': None, 'result': row['result'], 'run_id': row['run_id'],
                           'warnings': row['warnings'], 'model': row['model'], 'digest': row['digest'], 'prompt_version': row['prompt_version'],
                           'parameters': row['parameters'], 'source_kind': 'global' if row['period_key'] == 'all' else 'period', 'source_key': row['result_key']}
        for r in sources():
            eid = r['id']
            token = 'E' + uuid.uuid4().hex[:16]
            period = month(r['first_date'])
            if eid is not None:
                temp.execute('INSERT INTO episodes VALUES (?,?,?,?,?)', (eid, r['parent_key'], token, period, int(r['result'] is not None)))
                full = db.execute('SELECT count(DISTINCT message_id) FROM episode_messages WHERE episode_id=?', (eid,)).fetchone()[0]
                selected = db.execute('SELECT count(DISTINCT m.id) FROM episode_messages em JOIN messages m ON m.id=em.message_id JOIN participants p ON p.id=m.participant_id WHERE em.episode_id=? AND ' + context_where, (eid, *context_params)).fetchone()[0]
                if full == selected and r['result'] is not None:
                    temp.execute('INSERT INTO sources VALUES (?,?,?)', (r['source_key'], token, eid))
                    temp.execute('INSERT INTO source_members VALUES (?,?)', (r['source_key'], eid))
                elif full != selected:
                    quality['episodes_crossing_selected_scope'] += 1
                    continue  # Do not export prose about messages outside the date range.
            else:
                temp.execute('INSERT INTO sources VALUES (?,?,NULL)', (r['source_key'], token))
                original_keys = json.loads(db.execute('SELECT source_keys FROM period_results WHERE result_key=?', (r['source_key'],)).fetchone()[0])
                for original_key in original_keys:
                    temp.execute('INSERT OR IGNORE INTO source_members SELECT ?,episode FROM source_members WHERE key=?', (r['source_key'], original_key))
            if r['result'] is None: continue
            try: result = json.loads(r['result'])
            except (ValueError, TypeError):
                quality['invalid_result_json'] += 1
                continue
            # Author labels can occur in model prose; redact only labels linked to
            # this source result, without loading all third parties into memory.
            redactor.names=list(names)
            ids=sorted(references(result))
            if has_attribution and ids:
                redactor.names += [(a[0],'[ИСХОДНЫЙ АВТОР]') for a in db.execute('SELECT DISTINCT original_author FROM message_attribution WHERE original_author IS NOT NULL AND message_id IN ('+','.join('?' for _ in ids)+')',ids)]
            parameters = json.loads(r['parameters'] or '{}')
            family = 'v1.1' if all(k in result for k in ('narrative', 'dynamics', 'context_facts')) else ('v1' if not any(k in result for k in ('narrative', 'dynamics', 'context_facts')) else 'unknown_mixed_shape')
            quality['schema_family:' + family] += 1
            metadata = {'model': redactor.prose(r['model'] or 'unknown'), 'digest': r['digest'],
                        'prompt_version': r['prompt_version'],
                        'schema_family': family, 'schema_sha256': parameters.get('schema_sha256'),
                        'application_version': parameters.get('application_version', 'not_recorded'),
                        'attribution_policy': parameters.get('attribution_policy','not_recorded'),
                        'language': parameters.get('analysis_language', 'unknown')}
            reviewrow = db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + (str(eid) if eid is not None else r['source_key']),)).fetchone()
            review = json.loads(reviewrow[0]) if reviewrow else {}
            for kind, items in (('observation', result.get('observations', [])), ('hypothesis', result.get('hypotheses', []))):
                for index, item in enumerate(items):
                    primary_ids = item.get('message_ids', []) if kind == 'observation' else item.get('supporting_ids', [])
                    if not any(db.execute('SELECT 1 FROM messages m JOIN participants p ON p.id=m.participant_id WHERE m.id=? AND ' + where, (mid, *params)).fetchone() for mid in primary_ids):
                        continue
                    category = item.get('dimension') if kind == 'observation' else None
                    # A hypothesis has no category in the source schema: never infer one.
                    if opt.categories and kind == 'observation' and category not in opt.categories: continue
                    if opt.categories and kind == 'hypothesis':
                        wanted_ids = {mid for o in result.get('observations', []) if o.get('dimension') in opt.categories for mid in o.get('message_ids', [])}
                        if not wanted_ids.intersection(item.get('supporting_ids', [])): continue
                    if kind == 'hypothesis' and opt.hypothesis_ids:
                        hrow = db.execute('SELECT id FROM hypotheses WHERE run_id=? AND statement=?', (r['run_id'], item['statement'])).fetchone()
                        if not hrow or hrow[0] not in opt.hypothesis_ids: continue
                    if kind == 'observation' and opt.hypothesis_ids: continue
                    cid = ('O' if kind == 'observation' else 'H') + uuid.uuid4().hex[:16]
                    assessment = next((a for a in review.get('assessments', []) if a.get('hypothesis_index') == index), None) if kind == 'hypothesis' else None
                    data = {'id': cid, 'kind': kind, 'episode_id': token if eid is not None else None, 'source_result_id': token,
                            'source_level': r['source_kind'], 'period': period, 'category': category,
                            'attribution_review': attribution_state(source_repo,'episode' if eid is not None else 'period',eid if eid is not None else r['source_key']),
                            'statement': redactor.prose(item.get('statement', '')),
                            'confidence': item.get('confidence', 'not_assigned_in_source'),
                            'rationale': redactor.prose(item.get('rationale', '')),
                            'alternatives': clean(item.get('alternatives', [])),
                            'unknowns': clean(result.get('unknowns', [])), 'limitations': clean(result.get('limitations', [])),
                            'narrative': redactor.prose(result.get('narrative', '')) if opt.mode != 'compact' else None,
                            'dynamics': [{'statement': redactor.prose(d.get('statement', '')), 'evidence_scope': 'see_original_result_locally'} for d in result.get('dynamics', [])] if opt.mode != 'compact' else [],
                            'critical_review': clean({k: v for k, v in assessment.items() if k not in ('hypothesis_index', 'supporting_ids', 'contradicting_ids')}) if assessment else None,
                            'provenance': metadata, 'source_ref': 'rda-local:' + cid}
                    if kind == 'hypothesis' and not assessment: quality['hypotheses_without_critical_review'] += 1
                    temp.execute('INSERT INTO claims VALUES (?,?,?,?,?)', (cid, eid, category, kind, dump(data)))
                    temp.execute('INSERT INTO local_origins VALUES (?,?,?,?)', (cid, r['run_id'], index, kind))
                    sets = [('observation', item.get('message_ids', []))] if kind == 'observation' else [('support', item.get('supporting_ids', [])), ('contradiction', item.get('contradicting_ids', []))]
                    if assessment: sets += [('review_support', assessment.get('supporting_ids', [])), ('review_contradiction', assessment.get('contradicting_ids', []))]
                    for polarity, ids in sets:
                        for mid in ids:
                            belongs = db.execute('SELECT 1 FROM episode_messages WHERE episode_id=? AND message_id=?', (eid, mid)).fetchone() if eid is not None else False
                            if eid is None:
                                owners = db.execute('SELECT episode_id FROM episode_messages WHERE message_id=?', (mid,))
                                belongs = any(temp.execute('SELECT 1 FROM source_members WHERE key=? AND episode=?', (r['source_key'], o[0])).fetchone() for o in owners)
                            elif polarity in ('contradiction', 'review_support', 'review_contradiction'):
                                # Valid source reviews can cite neighboring/earlier episodes.
                                # Some neighbors occur later in the collection cursor;
                                # validate against the immutable source, not partial TEMP state.
                                belongs = db.execute('SELECT 1 FROM episode_messages WHERE message_id=?', (mid,)).fetchone()
                            exists = db.execute('SELECT 1 FROM messages m JOIN participants p ON p.id=m.participant_id WHERE m.id=? AND ' + context_where, (mid, *context_params)).fetchone()
                            if not exists or not belongs:
                                quality['unavailable_or_neighbor_only_reference'] += 1
                                continue
                            changed = temp.execute('INSERT OR IGNORE INTO links(claim,message,polarity) VALUES (?,?,?)', (cid, mid, polarity)).rowcount
                            if not changed: quality['duplicate_evidence_links'] += 1
                    if category and eid is not None:
                        months.setdefault(period, {'period': period, 'messages': {'Р1': 0, 'Р2': 0}, 'categories': {}})['categories'][category] = True
            if r['warnings'] and r['warnings'] != '[]': quality['episodes_with_source_warnings'] += 1
        # Quote sampling uses only referenced, existing messages. Never invent a quote.
        for claim in temp.execute('SELECT id,episode FROM claims ORDER BY id'):
            selected = 0
            # Counterexamples get a place before repetitive supporting evidence.
            for link in temp.execute("SELECT message FROM links WHERE claim=? GROUP BY message ORDER BY max(polarity LIKE '%contradiction') DESC,message", (claim['id'],)):
                mid = link[0]
                if temp.execute('SELECT 1 FROM evidence WHERE message=?', (mid,)).fetchone():
                    selected += 1
                elif not temp.execute('SELECT 1 FROM omissions WHERE message=?', (mid,)).fetchone():
                    eid = claim['episode']
                    if eid is None or not db.execute('SELECT 1 FROM episode_messages WHERE episode_id=? AND message_id=?', (eid, mid)).fetchone():
                        eid = next((o[0] for o in db.execute('SELECT episode_id FROM episode_messages WHERE message_id=? ORDER BY episode_id', (mid,)) if temp.execute('SELECT 1 FROM episodes WHERE id=?', (o[0],)).fetchone()), None)
                    if opt.quotes:
                        quote, reason = self._quote(db, temp, mid, eid, opt, context_where, context_params, redactor, alias)
                    else:
                        ep = temp.execute('SELECT token FROM episodes WHERE id=?', (eid,)).fetchone()
                        author = db.execute('SELECT m.id,m.warnings,p.alias FROM messages m JOIN participants p ON p.id=m.participant_id WHERE m.id=?', (mid,)).fetchone()
                        token = 'Q' + uuid.uuid4().hex[:16]
                        quote, reason = {'id': token, 'episode_id': ep[0], 'author': alias[author['alias']], **for_message(source_repo,author,external=True), 'source_ref': 'rda-local:' + token, 'quote_policy': 'no_verbatim_text', 'before': [], 'after': []}, None
                    if reason:
                        temp.execute('INSERT OR IGNORE INTO omissions VALUES (?,?)', (mid, reason))
                    else:
                        temp.execute('INSERT INTO evidence(message,token,data) VALUES (?,?,?)', (mid, quote['id'], dump(quote)))
                        selected += 1
                if temp.execute('SELECT 1 FROM evidence WHERE message=?', (mid,)).fetchone():
                    temp.execute('UPDATE links SET selected=1 WHERE claim=? AND message=?', (claim['id'], mid))
                if selected >= opt.evidence_count: break
            if opt.quotes and selected < 2: quality['claims_with_fewer_than_two_safe_quotes'] += 1
        total = sum(sum(v['messages'].values()) for v in months.values())
        # Coverage counts all owners, including fragments outside the chosen filter.
        fully = db.execute('''SELECT count(*) FROM messages m JOIN participants p ON p.id=m.participant_id
          WHERE ''' + where + ''' AND EXISTS(SELECT 1 FROM episode_messages x WHERE x.message_id=m.id)
          AND NOT EXISTS(SELECT 1 FROM episode_messages x LEFT JOIN episode_results er ON er.episode_id=x.episode_id
                         WHERE x.message_id=m.id AND er.episode_id IS NULL)''', params).fetchone()[0]
        archive = db.execute("SELECT count(*) FROM messages WHERE kind='message'").fetchone()[0]
        missing = db.execute("SELECT count(*) FROM messages WHERE kind='message' AND (timestamp IS NULL OR participant_id IS NULL)").fetchone()[0]
        quality['archive_missing_time_or_author'] = missing
        quality['potential_duplicate_fingerprints_archive'] = db.execute('SELECT coalesce(sum(n-1),0) FROM (SELECT count(*) n FROM messages GROUP BY fingerprint HAVING count(*)>1)').fetchone()[0]
        quality['fragmented_conversations'] = temp.execute('SELECT count(*) FROM (SELECT parent FROM episodes GROUP BY parent HAVING count(*)>1)').fetchone()[0]
        quality['messages_in_multiple_parent_conversations_archive'] = db.execute('SELECT count(*) FROM (SELECT em.message_id FROM episode_messages em JOIN episodes e ON e.id=em.episode_id GROUP BY em.message_id HAVING count(DISTINCT e.parent_key)>1)').fetchone()[0]
        # Persist only relative periods/settings. Never store sensitive review terms in package.
        gen=db.execute("SELECT value FROM checkpoints WHERE key='analysis_reset_generation'").fetchone()
        meta = {'source_reset_generation': json.loads(gen[0]) if gen else 0,
                'options': {k: v for k, v in opt.model_dump().items() if k not in ('start', 'end', 'sensitive_terms', 'hypothesis_ids')},
                'created_at': now(), 'quality': dict(quality), 'months': list(months.values()), 'base_month': base.month,
                'coverage': {'archive_messages': archive, 'selected_messages': total, 'fully_analyzed_messages': fully,
                             'message_percent': round(fully / total * 100, 2) if total else 0,
                             'scope_is_whole_archive': total == archive and archive > 0,
                             'coverage_is_not_representativeness': True}}
        for key, value in meta.items(): temp.execute('INSERT INTO meta VALUES (?,?)', (key, dump(value)))

    def _quote(self, db, temp, mid, eid, opt, where, params, redactor, alias):
        parent = temp.execute('SELECT parent,token FROM episodes WHERE id=?', (eid,)).fetchone()
        # Neighbor messages from the same original conversation, never fragment-only context.
        sql = '''SELECT m.id,m.text,m.timestamp,m.warnings,p.alias FROM messages m JOIN participants p ON p.id=m.participant_id
                 WHERE ''' + where + ''' AND EXISTS(SELECT 1 FROM episode_messages em JOIN episodes e ON e.id=em.episode_id
                 WHERE em.message_id=m.id AND e.parent_key=?)'''
        target = db.execute('SELECT timestamp FROM messages WHERE id=?', (mid,)).fetchone()
        if not target or not target[0]: return None, 'missing_timestamp'
        before = list(db.execute(sql + ' AND (m.timestamp<? OR (m.timestamp=? AND m.id<?)) ORDER BY m.timestamp DESC,m.id DESC LIMIT ?', (*params, parent['parent'], target[0], target[0], mid, opt.context_depth)))
        current = db.execute(sql + ' AND m.id=?', (*params, parent['parent'], mid)).fetchone()
        after = list(db.execute(sql + ' AND (m.timestamp>? OR (m.timestamp=? AND m.id>?)) ORDER BY m.timestamp,m.id LIMIT ?', (*params, parent['parent'], target[0], target[0], mid, opt.context_depth)))
        if current is None: return None, 'unavailable_message'
        window = [*reversed(before), current, *after]
        for r in window:
            private_meta=for_message(SimpleNamespace(db=db),r)
            if private_meta['original_author'] and private_meta['original_author'].casefold() in r['text'].casefold():
                return None,'original_author_identifier_in_quote'
            risk = redactor.quote(r['text'])
            if risk: return None, risk
        token = 'Q' + uuid.uuid4().hex[:16]
        def message(r): return {'author': alias[r['alias']], 'text': r['text'], **for_message(SimpleNamespace(db=db),r,external=True)}
        return {'id': token, 'episode_id': parent['token'], 'source_ref': 'rda-local:' + token,
                **message(current), 'before': [message(r) for r in reversed(before)], 'after': [message(r) for r in after],
                'context_boundaries': 'same_parent_conversation_and_selected_scope',
                'requested_neighbors_each_side': opt.context_depth,
                'context_may_be_incomplete': len(before) < opt.context_depth or len(after) < opt.context_depth,
                'quote_policy': 'verbatim_unchanged'}, None

    def _render(self, folder, db):
        meta = {r['key']: json.loads(r['value']) for r in db.execute('SELECT * FROM meta')}
        previous_reviews=[tuple(r) for r in db.execute('SELECT * FROM reviewed')]
        db.execute('DELETE FROM reviewed')
        db.execute("DELETE FROM meta WHERE key IN ('manual_confirmation','archive_sha256')")
        (folder / 'RDA_RESEARCH_PACKAGE.zip').unlink(missing_ok=True)
        counts = {k: db.execute('SELECT count(*) FROM ' + k).fetchone()[0] for k in ('episodes', 'claims')}
        counts['analyzed_episodes'] = db.execute('SELECT count(*) FROM episodes WHERE analyzed=1').fetchone()[0]
        counts['independent_conversations'] = db.execute('SELECT count(DISTINCT parent) FROM episodes').fetchone()[0]
        meta['coverage']['episode_percent'] = round(counts['analyzed_episodes'] / counts['episodes'] * 100, 2) if counts['episodes'] else 0
        counts['hypotheses'] = db.execute("SELECT count(*) FROM claims WHERE kind='hypothesis'").fetchone()[0]
        counts['observations'] = counts['claims'] - counts['hypotheses']
        counts['claims_by_source_level'] = {r['level']: r['n'] for r in db.execute("SELECT json_extract(data,'$.source_level') level,count(*) n FROM claims GROUP BY level")}
        counts['evidence'] = db.execute('SELECT count(*) FROM evidence WHERE excluded=0').fetchone()[0]
        def claims():
            for row in db.execute('SELECT id,data FROM claims ORDER BY id'):
                value = json.loads(row['data'])
                value['evidence'] = [dict(r) for r in db.execute('SELECT e.token id,l.polarity FROM links l JOIN evidence e ON e.message=l.message WHERE l.claim=? AND l.selected=1 AND e.excluded=0 ORDER BY e.token,l.polarity', (row['id'],))]
                value['referenced_messages_in_source'] = db.execute('SELECT count(DISTINCT message) FROM links WHERE claim=?', (row['id'],)).fetchone()[0]
                value['included_evidence_records'] = len({e['id'] for e in value['evidence']})
                value['quoted_messages'] = value['included_evidence_records'] if meta['options']['quotes'] else 0
                yield value
        rows_json(folder / 'hypotheses.json', claims())
        def evidence():
            for row in db.execute('SELECT * FROM evidence WHERE excluded=0 ORDER BY token'):
                value = json.loads(row['data'])
                value['related_claims'] = [dict(r) for r in db.execute('SELECT l.claim id,l.polarity FROM links l WHERE l.message=? ORDER BY l.claim,l.polarity', (row['message'],))]
                value['interpretations'] = [{'claim_id': r['id'],'kind':r['kind'],'statement':json.loads(r['data'])['statement'], 'confidence': json.loads(r['data'])['confidence'], 'alternatives': json.loads(r['data'])['alternatives']} for r in db.execute('SELECT DISTINCT c.id,c.kind,c.data FROM claims c JOIN links l ON l.claim=c.id WHERE l.message=?', (row['message'],))]
                yield value
        rows_json(folder / 'evidence.jsonl', evidence(), True)
        categories = [r[0] for r in db.execute('SELECT DISTINCT category FROM claims WHERE category IS NOT NULL ORDER BY category')]
        patterns = []
        for cat in categories:
            periods = [dict(r) for r in db.execute('SELECT e.month period,count(DISTINCT e.parent) independent_conversations FROM claims c JOIN episodes e ON e.id=c.episode WHERE c.category=? GROUP BY e.month', (cat,))]
            independent = db.execute('SELECT count(DISTINCT e.parent) FROM claims c JOIN episodes e ON e.id=c.episode WHERE c.category=?', (cat,)).fetchone()[0]
            patterns.append({'category': cat, 'description': 'Повторяемость категории наблюдений; общий психологический механизм не установлен.',
                             'independent_conversations': independent, 'recurring_category': independent >= 2,
                             'periods': periods, 'claims_lookup': {'file': 'hypotheses.json', 'category': cat},
                             'contradicting_evidence': None, 'limitation': 'Наблюдения не содержат структурированного поля контрпримеров; см. гипотезы и их проверки.'})
        atomic_json(folder / 'patterns.json', patterns)
        timeline = {}
        for unit, divisor in (('months', 1), ('quarters', 3), ('years', 12)):
            buckets = {}
            for m in meta['months']:
                shift = 0 if divisor == 1 else meta['base_month'] - 1
                key = ((m['period'] - 1 + shift) // divisor + 1) if m['period'] is not None else None
                b = buckets.setdefault(key, {'period': key, 'messages': {'Р1': 0, 'Р2': 0}, 'category_observations': {cat: None for cat in categories}})
                for p, n in m['messages'].items(): b['messages'][p] += n
            for key, b in buckets.items():
                for cat in categories:
                    # Counts of stored observations, not frequencies of psychological behavior.
                    shift = 0 if divisor == 1 else meta['base_month'] - 1
                    n = db.execute('SELECT count(*) FROM claims c JOIN episodes e ON e.id=c.episode WHERE c.category=? AND ' + ('e.month IS NULL' if key is None else 'e.month BETWEEN ? AND ?'), (cat,) if key is None else (cat, (key - 1) * divisor + 1 - shift, key * divisor - shift)).fetchone()[0]
                    b['category_observations'][cat] = n or None
            timeline[unit] = sorted(buckets.values(), key=lambda b: (b['period'] is None, b['period'] or 0))
        timeline['period_basis'] = 'months_relative_to_first_archive_month; calendar_quarters_and_years_indexed_from_first_archive_year; no_exact_years'
        for bucket in timeline['quarters']:
            bucket['relative_year'] = (bucket['period'] - 1) // 4 + 1 if bucket['period'] is not None else None
            bucket['calendar_quarter'] = (bucket['period'] - 1) % 4 + 1 if bucket['period'] is not None else None
        timeline['behavior_frequency'] = None
        timeline['missing_categories_mean'] = 'not_observed_in_saved_results_not_absence_of_behavior'
        atomic_json(folder / 'timeline.json', timeline)
        overview = {'participants': ['Р1', 'Р2'], 'coverage': meta['coverage'], 'counts': counts,
                    'activity': {p: sum(m['messages'][p] for m in meta['months']) for p in ('Р1', 'Р2')},
                    'available_categories': categories, 'period_and_global_narratives': 'existing_summaries_only_when_all_dependencies_fully_inside_selection; not_independent_confirmations',
                    'limitations': ['partial_scope_not_whole_relationship', 'automatic_anonymity_not_guaranteed', 'existing_results_only_no_llm_calls']}
        atomic_json(folder / 'overview.json', overview)
        omitted = {r['reason']: r['n'] for r in db.execute('SELECT reason,count(*) n FROM omissions GROUP BY reason')}
        quality = {**meta['quality'], 'coverage': meta['coverage'], 'withheld_quote_windows': omitted,
                   'manually_excluded_evidence': db.execute('SELECT count(*) FROM evidence WHERE excluded=1').fetchone()[0],
                   'manual_review': {'required_before_release': True, 'proof': 'page_digests_and_manifest_hash_in_private_local_review_database', 'automatic_guarantee': False},
                   'semantic_segmentation_errors': None, 'semantic_segmentation_check': 'not_performed_without_new_analysis',
                   'quote_selection': 'deterministic_reference_sample_counterexamples_first_not_statistically_representative',
                   'automatic_anonymity_guaranteed': False, 'source_database_modified': False}
        families = {r['family']: r['n'] for r in db.execute("SELECT json_extract(data,'$.provenance.schema_family') family,count(*) n FROM claims GROUP BY family")}
        quality['schema_families'] = families
        quality['mixed_schema_warning'] = len(families) > 1 or 'unknown_mixed_shape' in families
        quality['schema_compatibility'] = 'original_fields_retained; missing_v1_1_fields_not_inferred; counts_not_equivalent_across_prompt_versions'
        quality['claims_pending_attribution_review'] = db.execute("SELECT count(*) FROM claims WHERE json_extract(data,'$.attribution_review') IN ('required','queued','rechecked_pending_validation','not_audited')").fetchone()[0]
        if meta['options']['quotes']:
            quality['claims_with_fewer_than_two_safe_quotes'] = db.execute('''SELECT count(*) FROM claims c
                WHERE (SELECT count(DISTINCT l.message) FROM links l JOIN evidence e ON e.message=l.message
                       WHERE l.claim=c.id AND l.selected=1 AND e.excluded=0)<2''').fetchone()[0]
        atomic_json(folder / 'quality_report.json', quality)
        (folder / 'limitations.md').write_text(LIMITATIONS, encoding='utf-8')
        (folder / 'README.md').write_text(README, encoding='utf-8')
        known = [m['period'] for m in meta['months'] if m['period'] is not None]
        manifest = {'format': 'rda-research-1.0', 'rda_version': __version__, 'created_at': meta['created_at'],
                    'source_reset_generation':meta['source_reset_generation'],
                    'schema_families': families, 'mixed_schema_warning': quality['mixed_schema_warning'],
                    'range': {'relative_first_month': min(known) if known else None, 'relative_last_month': max(known) if known else None},
                    'processing_status': 'complete_selected_scope' if meta['coverage']['selected_messages'] and meta['coverage']['fully_analyzed_messages'] == meta['coverage']['selected_messages'] else 'partial_or_empty',
                    'counts': counts, 'options': meta['options'], 'release_policy': 'manual_confirmation_required_no_automatic_transfer',
                    'checksums': {name: sha(folder / name) for name in FILES if name != 'manifest.json'}}
        atomic_json(folder / 'manifest.json', manifest)
        db.execute("INSERT OR REPLACE INTO meta VALUES ('fingerprint',?)", (dump(self._fingerprint(folder)),))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('file_stats',?)", (dump(self._stats(folder)),))
        db.execute('DELETE FROM page_offsets')
        for section, name, size in (('claims', 'hypotheses.json', 10), ('evidence', 'evidence.jsonl', 5)):
            with (folder / name).open('rb') as stream:
                i = 0
                while True:
                    offset = stream.tell()
                    line = stream.readline()
                    if not line: break
                    if i % size == 0: db.execute('INSERT INTO page_offsets VALUES (?,?,?)', (section, i // size + 1, offset))
                    i += 1
        self._sync_quotes(folder,db)
        # Retain a page approval only with proof of identical actual exported bytes/content.
        for section,page,digest in previous_reviews:
            pages=1 if section=='summary' else max(1,math.ceil(counts['claims' if section=='claims' else 'evidence']/(10 if section=='claims' else 5)))
            if page<=pages and hashlib.sha256(dump(self._page_data(folder,db,section,page)).encode()).hexdigest()==digest:
                db.execute('INSERT OR REPLACE INTO reviewed VALUES (?,?,?)',(section,page,digest))
        if db.execute('SELECT 1 FROM quote_reviews LIMIT 1').fetchone():self._quote_pages(folder,db)

    def _sync_quotes(self,folder,db):
        db.execute('UPDATE quote_content SET excluded=1')
        with (folder/'evidence.jsonl').open(encoding='utf-8') as stream:
            for line in stream:
                if not line.strip():continue
                value=json.loads(line)
                if 'text' not in value:continue
                digest=hashlib.sha256(dump(value).encode()).hexdigest()
                db.execute('INSERT OR REPLACE INTO quote_content VALUES (?,?,?,0)',(value['id'],dump(value),digest))
        db.execute('DELETE FROM quote_reviews WHERE NOT EXISTS(SELECT 1 FROM quote_content q WHERE q.token=quote_reviews.token AND q.digest=quote_reviews.digest AND q.excluded=0)')
        db.execute("INSERT OR REPLACE INTO meta VALUES ('quote_index_ready','true')")

    def _page_data(self,folder,db,section,page):
        if section=='summary':
            data={name:json.loads((folder/name).read_text(encoding='utf-8')) for name in ('manifest.json','overview.json','timeline.json','patterns.json','quality_report.json')}
            return {**data,'limitations.md':LIMITATIONS,'README.md':README}
        size=10 if section=='claims' else 5
        offset=db.execute('SELECT offset FROM page_offsets WHERE section=? AND page=?',(section,page)).fetchone()
        data=[]
        with (folder/('hypotheses.json' if section=='claims' else 'evidence.jsonl')).open('rb') as stream:
            if offset:stream.seek(offset[0])
            for _ in range(size):
                line=stream.readline().decode('utf-8').strip()
                if not line:break
                if section=='claims':line=line.removeprefix('[').removesuffix(']').rstrip(',')
                if line:data.append(json.loads(line))
        return data

    def quotes(self,identifier,page=1,query='',status='all'):
        folder=self.folder(identifier)
        with scratch(folder) as db:
            self._check(folder,db)
            if not db.execute("SELECT 1 FROM meta WHERE key='quote_index_ready'").fetchone():self._sync_quotes(folder,db)
            where={'all':'q.excluded=0','unreviewed':'q.excluded=0 AND r.token IS NULL',
                   'reviewed':'q.excluded=0 AND r.token IS NOT NULL','excluded':'q.excluded=1'}.get(status)
            if where is None or page<1 or len(query)>200:raise ValueError('research_invalid_filter')
            params=[]
            if query:
                where+=" AND instr(casefold(coalesce(json_extract(q.data,'$.text'),'') || coalesce(json_extract(q.data,'$.before'),'') || coalesce(json_extract(q.data,'$.after'),'')),casefold(?))>0";params.append(query)
            sql=' FROM quote_content q LEFT JOIN quote_reviews r ON r.token=q.token AND r.digest=q.digest WHERE '+where
            total=db.execute('SELECT count(*)'+sql,params).fetchone()[0]
            page=min(page,max(1,math.ceil(total/5)))
            data=[]
            for row in db.execute('SELECT q.*,r.token reviewed'+sql+' ORDER BY q.token LIMIT 5 OFFSET ?',(*params,(page-1)*5)):
                value=json.loads(row['data']);value.update(review_digest=row['digest'],reviewed=bool(row['reviewed']),excluded=bool(row['excluded']),number=db.execute('SELECT count(*) FROM quote_content WHERE excluded=0 AND token<=?',(row['token'],)).fetchone()[0]);data.append(value)
            return {'data':data,'page':page,'pages':max(1,math.ceil(total/5)),'total':total,'query':query,'filter':status}

    def mark_quote(self,identifier,token,digest):
        if not self.lock.acquire(blocking=False):raise ValueError('research_export_busy')
        try:return self._mark_quote(identifier,token,digest)
        finally:self.lock.release()

    def _mark_quote(self,identifier,token,digest):
        folder=self.folder(identifier)
        with scratch(folder) as db:
            self._check(folder,db,full=True)
            row=db.execute('SELECT digest FROM quote_content WHERE token=? AND excluded=0',(token,)).fetchone()
            if not row or row[0]!=digest:raise ValueError('research_draft_changed')
            db.execute('INSERT OR REPLACE INTO quote_reviews VALUES (?,?)',(token,digest))
            self._quote_pages(folder,db,token)
        return self.status(identifier)

    def _quote_pages(self,folder,db,token=None):
        total=db.execute('SELECT count(*) FROM quote_content WHERE excluded=0').fetchone()[0]
        pages=range(1,max(1,math.ceil(total/5))+1) if token is None else [max(1,math.ceil(db.execute('SELECT count(*) FROM quote_content WHERE excluded=0 AND token<=?',(token,)).fetchone()[0]/5))]
        for page in pages:
            items=self._page_data(folder,db,'evidence',page)
            if all(db.execute('SELECT 1 FROM quote_reviews WHERE token=? AND digest=?',(item['id'],hashlib.sha256(dump(item).encode()).hexdigest())).fetchone() for item in items):
                db.execute('INSERT OR REPLACE INTO reviewed VALUES (?,?,?)',('evidence',page,hashlib.sha256(dump(items).encode()).hexdigest()))

    def _fingerprint(self, folder):
        return hashlib.sha256(dump({name: sha(folder / name) for name in FILES}).encode()).hexdigest()

    def _stats(self, folder):
        return {name: [(folder / name).stat().st_size, (folder / name).stat().st_mtime_ns] for name in FILES}

    def _check(self, folder, db, full=False):
        manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        with self.service.repo() as source:
            if source.get_checkpoint('analysis_reset_generation',0)!=manifest.get('source_reset_generation',0):
                raise ValueError('analysis_results_reset_build_new_export')
        row = db.execute("SELECT value FROM meta WHERE key='fingerprint'").fetchone()
        stats = db.execute("SELECT value FROM meta WHERE key='file_stats'").fetchone()
        if not row or not stats or json.loads(stats[0]) != self._stats(folder): raise ValueError('research_draft_changed')
        if full and json.loads(row[0]) != self._fingerprint(folder): raise ValueError('research_draft_changed')

    def status(self, identifier):
        folder = self.folder(identifier)
        with scratch(folder) as db:
            manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
            counts = manifest['counts']
            if not db.execute("SELECT 1 FROM meta WHERE key='quote_index_ready'").fetchone():self._sync_quotes(folder,db)
            quote_total=db.execute("SELECT count(*) FROM quote_content WHERE excluded=0").fetchone()[0]
            quote_done=db.execute("SELECT count(*) FROM quote_content q JOIN quote_reviews r ON r.token=q.token AND r.digest=q.digest WHERE excluded=0").fetchone()[0]
            sections = {'summary': 1, 'claims': max(1, math.ceil(counts['claims'] / 10)), 'evidence': max(1, math.ceil(counts['evidence'] / 5))}
            reviewed = {key: db.execute('SELECT count(*) FROM reviewed WHERE section=?', (key,)).fetchone()[0] for key in sections}
            return {'draft_id': identifier, 'sha256': json.loads(db.execute("SELECT value FROM meta WHERE key='fingerprint'").fetchone()[0]),
                    'manifest': manifest, 'preview_pages': sections, 'reviewed_pages': reviewed,
                    'quote_review':{'total':quote_total,'reviewed':quote_done,'unreviewed':quote_total-quote_done},
                    'estimated_uncompressed_bytes': sum((folder / n).stat().st_size for n in FILES),
                    'released': (folder / 'RDA_RESEARCH_PACKAGE.zip').is_file(),
                    'archive_sha256': json.loads(db.execute("SELECT value FROM meta WHERE key='archive_sha256'").fetchone()[0]) if db.execute("SELECT 1 FROM meta WHERE key='archive_sha256'").fetchone() else None,
                    'warning': 'Автоматическое обезличивание не гарантирует анонимность. Проверьте все тексты, уникальные обстоятельства, иронию и контекст.'}

    def preview(self, identifier, section, page):
        folder = self.folder(identifier)
        if section not in ('summary', 'claims', 'evidence') or page < 1: raise ValueError('research_invalid_page')
        with scratch(folder) as db:
            self._check(folder, db)
            count = self.status(identifier)['preview_pages'][section]
            if page > count: raise ValueError('research_invalid_page')
            if section == 'summary':
                data = {name: json.loads((folder / name).read_text(encoding='utf-8')) for name in ('manifest.json', 'overview.json', 'timeline.json', 'patterns.json', 'quality_report.json')}
                data['limitations.md'] = LIMITATIONS
                data['README.md'] = README
            else:
                # Read the actual exported stream, never hidden originals or a new source snapshot.
                data = []
                size = 10 if section == 'claims' else 5
                offset = db.execute('SELECT offset FROM page_offsets WHERE section=? AND page=?', (section, page)).fetchone()
                with (folder / ('hypotheses.json' if section == 'claims' else 'evidence.jsonl')).open('rb') as stream:
                    if offset: stream.seek(offset[0])
                    for _ in range(size):
                        line = stream.readline().decode('utf-8').strip()
                        if not line: break
                        if section == 'claims': line = line.removeprefix('[').removesuffix(']').rstrip(',')
                        if line: data.append(json.loads(line))
            digest = hashlib.sha256(dump(data).encode()).hexdigest()
            return {'section': section, 'page': page, 'pages': count, 'data': data, 'review_digest': digest}

    def mark_reviewed(self, identifier, section, page, digest):
        if not self.lock.acquire(blocking=False):raise ValueError('research_export_busy')
        try:return self._mark_reviewed(identifier,section,page,digest)
        finally:self.lock.release()

    def _mark_reviewed(self, identifier, section, page, digest):
        preview = self.preview(identifier, section, page)
        if preview['review_digest'] != digest: raise ValueError('research_draft_changed')
        with scratch(self.folder(identifier)) as db:
            db.execute('INSERT OR REPLACE INTO reviewed VALUES (?,?,?)', (section, page, digest))
            if section=='evidence':
                for item in preview['data']:
                    if 'text' in item:db.execute('INSERT OR REPLACE INTO quote_reviews VALUES (?,?)',(item['id'],hashlib.sha256(dump(item).encode()).hexdigest()))
        return self.status(identifier)

    def exclude(self, identifier, evidence_id):
        if not self.lock.acquire(blocking=False): raise ValueError('research_export_busy')
        try:
            folder = self.folder(identifier)
            with scratch(folder) as db:
                self._check(folder, db, full=True)
                if evidence_id.startswith('Q'):
                    if not db.execute('UPDATE evidence SET excluded=1 WHERE token=?', (evidence_id,)).rowcount: raise ValueError('research_invalid_filter')
                else:
                    if not db.execute('DELETE FROM claims WHERE id=?', (evidence_id,)).rowcount: raise ValueError('research_invalid_filter')
                    db.execute('DELETE FROM links WHERE claim=?', (evidence_id,))
                    db.execute('DELETE FROM local_origins WHERE claim=?', (evidence_id,))
                    db.execute('DELETE FROM evidence WHERE NOT EXISTS(SELECT 1 FROM links WHERE links.message=evidence.message)')
                    quality = json.loads(db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()[0])
                    quality['manually_excluded_claims'] = quality.get('manually_excluded_claims', 0) + 1
                    db.execute("UPDATE meta SET value=? WHERE key='quality'", (dump(quality),))
                self._render(folder, db)
            return self.status(identifier)
        finally:
            self.lock.release()

    def release(self, identifier, expected, confirmed):
        if not confirmed: raise ValueError('research_confirmation_required')
        if not self.lock.acquire(blocking=False): raise ValueError('research_export_busy')
        try:
            folder = self.folder(identifier)
            with scratch(folder) as db:
                self._check(folder, db, full=True)
                status = self.status(identifier)
                if expected != status['sha256']: raise ValueError('research_draft_changed')
                if status['quote_review']['unreviewed']:raise ValueError('research_review_incomplete')
                if status['preview_pages'] != status['reviewed_pages']: raise ValueError('research_review_incomplete')
                # Recheck page digests instead of accepting a stale review counter.
                for row in db.execute('SELECT * FROM reviewed'):
                    if self.preview(identifier, row['section'], row['page'])['review_digest'] != row['digest']: raise ValueError('research_draft_changed')
                temporary = folder / 'package.tmp'
                try:
                    receipt = {'confirmed_at': now(), 'reviewed_draft_sha256': expected,
                               'reviewed_pages': status['reviewed_pages'], 'anonymity_guaranteed': False,
                               'meaning': 'user_confirmed_review_not_independent_expert_validation'}
                    final_quality = json.loads((folder / 'quality_report.json').read_text(encoding='utf-8'))
                    final_quality['manual_review'] = receipt
                    quality_bytes = dump(final_quality).encode('utf-8')
                    final_manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
                    final_manifest['manual_review'] = receipt
                    final_manifest['checksums']['quality_report.json'] = hashlib.sha256(quality_bytes).hexdigest()
                    with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                        for name in FILES:
                            if name == 'manifest.json': archive.writestr(name, dump(final_manifest).encode('utf-8'))
                            elif name == 'quality_report.json': archive.writestr(name, quality_bytes)
                            else: archive.write(folder / name, name)
                    temporary.replace(folder / 'RDA_RESEARCH_PACKAGE.zip')
                finally:
                    temporary.unlink(missing_ok=True)
                db.execute("INSERT OR REPLACE INTO meta VALUES ('manual_confirmation',?)", (dump({'at': now(), 'sha256': expected}),))
                db.execute("INSERT OR REPLACE INTO meta VALUES ('archive_sha256',?)", (dump(sha(folder / 'RDA_RESEARCH_PACKAGE.zip')),))
            return self.status(identifier)
        finally:
            self.lock.release()

    def download(self, identifier):
        folder = self.folder(identifier)
        with scratch(folder) as db:
            self._check(folder, db, full=True)
            if not db.execute("SELECT 1 FROM meta WHERE key='manual_confirmation'").fetchone(): raise ValueError('research_not_released')
        path = folder / 'RDA_RESEARCH_PACKAGE.zip'
        if not path.is_file(): raise ValueError('research_not_released')
        with scratch(folder) as db:
            digest = db.execute("SELECT value FROM meta WHERE key='archive_sha256'").fetchone()
            if not digest or sha(path) != json.loads(digest[0]): raise ValueError('research_draft_changed')
        return path

    def source(self, identifier, token):
        """Authenticated local resolver. Numeric database IDs never enter the ZIP."""
        with scratch(self.folder(identifier)) as db:
            if re.fullmatch(r'Q[0-9a-f]{16}', token):
                row = db.execute('SELECT message FROM evidence WHERE token=?', (token,)).fetchone()
                if row: return {'message_ids': [row[0]]}
            elif re.fullmatch(r'[OH][0-9a-f]{16}', token):
                return {'message_ids': [r[0] for r in db.execute('SELECT DISTINCT message FROM links WHERE claim=? ORDER BY message', (token,))]}
        raise ValueError('research_invalid_filter')
