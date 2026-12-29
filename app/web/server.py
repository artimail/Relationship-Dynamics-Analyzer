import asyncio
import json
import re
import secrets
import time
from datetime import datetime
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, Query, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from app.web.security import LocalSecurity
from app.web.service import ResearchService, safe_error
from app.privacy.export_validator import digest_file
from app.desktop.broker import Tickets
from app.reporting.research_export import ResearchExport, ExportOptions
from app.importers.attribution import for_message
from app.analysis.attribution_review import state as attribution_state
from app.analysis.result_reset import ResetSelection

STATIC = Path(__file__).parent / 'static'

class Body(BaseModel):
    model_config = ConfigDict(extra='forbid')

class Unlock(Body):
    key: str = Field(max_length=128)

class Start(Body):
    scope: Literal['all', 'first_month', 'range'] = 'all'
    start: str | None = None
    end: str | None = None
    aggregation: Literal['week', 'month'] = 'month'
    minutes: Literal[15, 30, 60] = 15

class Resume(Body):
    minutes: Literal[15, 30, 60] | None = None

class Settings(Body):
    analysis_language: Literal['ru', 'uk', 'en'] = 'ru'
    model: str = Field(min_length=1, max_length=150)
    num_ctx: int = Field(ge=4096, le=32768)
    num_predict: int = Field(ge=256, le=8000)
    temperature: float = Field(ge=0, le=1)
    seed: int = Field(ge=0, le=2147483647)
    request_timeout: float = Field(ge=10, le=600)
    overlap_messages: int = Field(ge=0, le=10)

class Release(Body):
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool

class ResearchReview(Body):
    section: Literal['summary', 'claims', 'evidence']
    page: int = Field(ge=1)
    digest: str = Field(pattern=r'^[0-9a-f]{64}$')

class ResearchExclude(Body):
    evidence_id: str = Field(pattern=r'^[QOH][0-9a-f]{16}$')

class QuoteReview(Body):
    digest: str = Field(pattern=r'^[0-9a-f]{64}$')

class ResetResults(Body):
    selection: ResetSelection
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = False
    analyze_after: bool = False
    minutes: Literal[15,30,60] = 15

def parsed(row, fields=('result', 'warnings', 'message_ids', 'coverage', 'source_keys', 'details', 'parameters')):
    value = dict(row)
    for field in fields:
        if field in value and value[field] is not None:
            value[field] = json.loads(value[field])
    return value

def report_path(config, kind, name):
    if kind not in ('private', 'shareable') or not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise HTTPException(404, 'report_not_found')
    allowed = {'summary.json', 'episode_results.jsonl', 'period_results.jsonl', 'model_runs.jsonl', 'hypotheses.jsonl', 'evidence.jsonl', 'source_evidence.jsonl', 'index.html'} if kind == 'private' else {'DRAFT.shareable.json', 'REVIEWED.shareable.json'}
    if name not in allowed and not (kind == 'private' and re.fullmatch(r'(?:evidence--?\d+|episodes-(?:\d{4}-(?:\d{2}|W\d{2})|undated))\.html', name)):
        raise HTTPException(404, 'report_not_found')
    root = (config.reports_dir / kind).resolve()
    file = (root / name).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        raise HTTPException(404, 'report_not_found')
    return file

def create_app(config, port=8765, boot_key=None, service=None, initialize=True):
    service = service or ResearchService(config)
    session_token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    boot = Tickets(boot_key or secrets.token_urlsafe(32), ttl=60)
    @asynccontextmanager
    async def lifespan(app):
        if initialize:
            service.initialize()
        yield
        await asyncio.to_thread(service.join, config.request_timeout + 15)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = service
    app.state.boot = boot
    app.state.shutdown = None
    research = ResearchExport(service)
    def old_report(path):
        with service.repo() as repo:
            last=repo.get_checkpoint('analysis_reset_last')
        return bool(last and path.stat().st_mtime<datetime.fromisoformat(last['created_at']).timestamp())
    app.add_middleware(LocalSecurity, port=port, session=session_token, csrf=csrf)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({'error': 'invalid_request_fields'}, status_code=422)

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return JSONResponse({'error': safe_error(exc)}, status_code=409)

    @app.exception_handler(Exception)
    async def private_error(request, exc):
        return JSONResponse({'error': 'operation_failed_no_private_details_logged'}, status_code=500)

    @app.get('/')
    def index():
        return FileResponse(STATIC / 'index.html', media_type='text/html')

    @app.get('/favicon.svg')
    def favicon():
        return FileResponse(STATIC / 'favicon.svg', media_type='image/svg+xml')

    @app.get('/static/{name}')
    def static(name: str):
        if name not in ('app.css', 'app.js','research_review.js'):
            raise HTTPException(404)
        return FileResponse(STATIC / name, media_type='text/css' if name.endswith('.css') else 'application/javascript')

    @app.get('/health')
    def health():
        return {'service': 'rda-local-ui', 'ready': True}

    @app.post('/api/unlock')
    def unlock(body: Unlock):
        if not boot.consume(body.key):
            return JSONResponse({'error': 'launch_key_expired_or_invalid'}, status_code=403)
        response = JSONResponse({'csrf': csrf})
        response.set_cookie('rda_session', session_token, httponly=True, samesite='strict', path='/')
        return response

    @app.get('/api/session')
    def session():
        return {'csrf': csrf, 'mode': config.mode}

    @app.get('/api/dashboard')
    def dashboard():
        return service.dashboard()

    @app.post('/api/analysis/reset/preview')
    def reset_preview(body: ResetSelection):
        return service.preview_reset(body)

    @app.post('/api/analysis/retry-language')
    def retry_language():
        return service.retry_language()

    @app.post('/api/analysis/reset')
    def reset_results(body: ResetResults):
        return service.start_reset(body.selection,body.sha256,body.confirmed,body.analyze_after,body.minutes)

    @app.post('/api/research/drafts')
    def research_create(body: ExportOptions):
        return research.create(body)

    @app.get('/api/research/{identifier}')
    def research_status(identifier: str):
        return research.status(identifier)

    @app.get('/api/research/{identifier}/preview')
    def research_preview(identifier: str, section: Literal['summary', 'claims', 'evidence'] = 'summary', page: int = Query(1, ge=1)):
        return research.preview(identifier, section, page)

    @app.get('/api/research/{identifier}/quotes')
    def quotes(identifier:str,page:int=Query(1,ge=1),q:str=Query('',max_length=200),status:Literal['all','unreviewed','reviewed','excluded']='all'):
        return research.quotes(identifier,page,q,status)

    @app.post('/api/research/{identifier}/quotes/{token}/review')
    def quote_review(identifier:str,token:str,body:QuoteReview):
        return research.mark_quote(identifier,token,body.digest)

    @app.post('/api/research/{identifier}/review')
    def research_review(identifier: str, body: ResearchReview):
        return research.mark_reviewed(identifier, body.section, body.page, body.digest)

    @app.post('/api/research/{identifier}/exclude')
    def research_exclude(identifier: str, body: ResearchExclude):
        return research.exclude(identifier, body.evidence_id)

    @app.post('/api/research/{identifier}/release')
    def research_release(identifier: str, body: Release):
        return research.release(identifier, body.sha256, body.confirmed)

    @app.get('/api/research/{identifier}/download')
    def research_download(identifier: str):
        return FileResponse(research.download(identifier), media_type='application/zip', filename='RDA_RESEARCH_PACKAGE.zip')

    @app.get('/api/research/{identifier}/source/{token}')
    def research_source(identifier: str, token: str):
        return research.source(identifier, token)

    @app.get('/api/ollama')
    def ollama():
        return service.ollama()

    @app.get('/api/settings')
    def settings():
        return service.settings()

    @app.post('/api/settings')
    def update_settings(body: Settings):
        return service.save_settings(body.model_dump())

    @app.post('/api/analysis/start')
    def start(body: Start):
        return service.start(body.model_dump())

    @app.post('/api/analysis/resume')
    def resume(body: Resume):
        return service.start(body.model_dump(), resume=True)

    @app.post('/api/analysis/stop')
    def stop():
        return service.stop()

    @app.get('/api/sessions')
    def sessions():
        return service.sessions()

    @app.post('/api/import')
    def import_data():
        return service.run_maintenance('import')

    @app.post('/api/reports/build')
    def build():
        return service.run_maintenance('report')

    @app.post('/api/reports/release')
    def release(body: Release):
        return service.run_maintenance('release', body.model_dump())

    @app.get('/api/episodes')
    def episodes(page: int = Query(1, ge=1, le=100000), status: Literal['all', 'completed', 'pending'] = 'all', period: str = Query('', max_length=10), dimension: str = Query('', max_length=30)):
        conditions, args = [], []
        if status != 'all':
            conditions.append('r.episode_id IS ' + ('NOT NULL' if status == 'completed' else 'NULL'))
        if period:
            conditions.append('e.period_key=?')
            args.append(period)
        if dimension:
            conditions.append("EXISTS (SELECT 1 FROM json_each(r.result,'$.observations') o WHERE json_extract(o.value,'$.dimension')=?)")
            args.append(dimension)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        with service.repo() as repo:
            total = repo.db.execute('SELECT count(*) FROM episodes e LEFT JOIN episode_results r ON r.episode_id=e.id' + where, args).fetchone()[0]
            rows = repo.db.execute('SELECT e.*,r.result,r.warnings,r.run_id,mr.model,mr.parameters,mr.prompt_version FROM episodes e LEFT JOIN episode_results r ON r.episode_id=e.id LEFT JOIN model_runs mr ON mr.id=r.run_id' + where + ' ORDER BY e.period_key,e.id LIMIT 12 OFFSET ?', (*args, (page - 1) * 12))
            items=[]
            for r in rows:
                value=parsed(r);value['attribution_review']=attribution_state(repo,'episode',value['id']);items.append(value)
            return {'items': items, 'total': total, 'page': page, 'page_size': 12}

    @app.get('/api/episodes/{eid}')
    def episode(eid: int):
        with service.repo() as repo:
            row = repo.db.execute('SELECT e.*,r.result,r.warnings,r.message_ids,r.run_id,mr.model,mr.parameters,mr.prompt_version FROM episodes e LEFT JOIN episode_results r ON r.episode_id=e.id LEFT JOIN model_runs mr ON mr.id=r.run_id WHERE e.id=?', (eid,)).fetchone()
            if not row:
                raise HTTPException(404)
            value = parsed(row)
            value['attribution_review']=attribution_state(repo,'episode',eid)
            value['previous_revisions']=[dict(r) for r in repo.db.execute('SELECT id,run_id,archived_at,payload FROM result_revisions WHERE episode_id=? ORDER BY id DESC',(eid,))]
            review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + str(eid),)).fetchone()
            value['review'] = json.loads(review[0]) if review else None
            value['core_ids'] = [r[0] for r in repo.db.execute('SELECT DISTINCT message_id FROM episode_messages WHERE episode_id=?', (eid,))]
            return value

    @app.get('/api/evidence')
    def evidence(ids: str = Query('', max_length=600)):
        try:
            numbers = sorted(set(int(s) for s in ids.split(',') if s))
            if len(numbers) > 40 or any(abs(n) > 2**63 - 1 for n in numbers):
                raise ValueError()
        except ValueError:
            raise HTTPException(422, 'invalid_evidence_ids')
        with service.repo() as repo:
            rows = repo.db.execute('SELECT m.id,m.timestamp,m.text,m.reply_to,m.warnings,p.alias FROM messages m LEFT JOIN participants p ON p.id=m.participant_id WHERE m.id IN (' + ','.join('?' for _ in numbers) + ') ORDER BY m.timestamp IS NULL,m.timestamp,m.id', numbers)
            result = []
            for row in rows:
                value = parsed(row)
                value.update(for_message(repo,row))
                value['truncated'] = len(value['text']) > 20000
                value['text'] = value['text'][:20000]
                result.append(value)
            return result

    @app.get('/api/periods')
    def periods(page: int = Query(1, ge=1, le=100000), aggregation: Literal['all', 'month', 'week', 'global'] = 'all'):
        condition = 'level>=0'
        if aggregation == 'week':
            condition += " AND period_key LIKE '%-W%'"
        elif aggregation == 'month':
            condition += " AND length(period_key)=7 AND period_key NOT LIKE '%-W%'"
        elif aggregation == 'global':
            condition += " AND period_key='all'"
        with service.repo() as repo:
            total = repo.db.execute('SELECT count(*) FROM period_results WHERE ' + condition).fetchone()[0]
            rows = [parsed(r) for r in repo.db.execute('SELECT * FROM period_results WHERE ' + condition + ' ORDER BY period_key,level DESC LIMIT 12 OFFSET ?', ((page - 1) * 12,))]
            for row in rows:
                row['attribution_review']=attribution_state(repo,'period',row['result_key'])
                metadata = repo.db.execute('SELECT model,parameters,prompt_version FROM model_runs WHERE id=?',(row['run_id'],)).fetchone()
                if metadata: row.update(parsed(metadata))
                review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + row['result_key'],)).fetchone()
                row['review'] = json.loads(review[0]) if review else None
            return {'items': rows, 'total': total, 'page': page, 'page_size': 12}

    @app.get('/api/hypotheses')
    def hypotheses(page: int = Query(1, ge=1, le=100000), confidence: str = Query('', max_length=20)):
        condition, args = (" WHERE json_extract(h.details,'$.confidence')=?", [confidence]) if confidence else ('', [])
        with service.repo() as repo:
            total = repo.db.execute('SELECT count(*) FROM hypotheses h' + condition, args).fetchone()[0]
            rows = [parsed(r) for r in repo.db.execute('SELECT h.*,m.model,m.parameters,m.prompt_version,j.kind,j.target FROM hypotheses h JOIN model_runs m ON m.id=h.run_id JOIN analysis_jobs j ON j.id=m.job_id' + condition + ' ORDER BY h.id DESC LIMIT 12 OFFSET ?', (*args, (page - 1) * 12))]
            for row in rows:
                kind='episode' if row['kind'] in ('episode','episode_recheck') else 'period'
                row['attribution_review']=attribution_state(repo,kind,row['target'])
                if kind=='episode':
                    active=repo.db.execute('SELECT run_id FROM episode_results WHERE episode_id=?',(int(row['target']),)).fetchone()
                    row['superseded']=bool(active and active[0]!=row['run_id'])
                review = repo.db.execute('SELECT result FROM period_results WHERE result_key=?', ('v:' + row['target'],)).fetchone()
                row['review'] = json.loads(review[0]) if review else None
                if row.get('superseded'): row['review']=None
            return {'items': rows, 'total': total, 'page': page, 'page_size': 12}

    @app.get('/api/reports')
    def reports():
        files = []
        for kind in ('private', 'shareable'):
            root = config.reports_dir / kind
            for file in sorted(root.glob('*')):
                try:
                    checked = report_path(config, kind, file.name)
                except HTTPException:
                    continue
                files.append({'kind': kind, 'name': file.name, 'bytes': checked.stat().st_size,'stale':old_report(checked)})
        draft = config.reports_dir / 'shareable/DRAFT.shareable.json'
        return {'files': files, 'draft_sha256': digest_file(draft) if draft.is_file() else None}

    @app.get('/api/reports/preview/{kind}/{name}')
    def report_preview(kind: str, name: str):
        path = report_path(config, kind, name)
        if old_report(path):raise ValueError('report_outdated_after_reset')
        with path.open('r', encoding='utf-8') as stream:
            text = stream.read(65537)
        return {'text': text[:65536], 'truncated': len(text) > 65536}

    @app.get('/files/{kind}/{name}')
    def report_file(kind: str, name: str):
        path = report_path(config, kind, name)
        if old_report(path):raise ValueError('report_outdated_after_reset')
        if name.endswith('.html'):
            return FileResponse(path, media_type='text/html')
        return FileResponse(path, media_type='application/octet-stream', filename=name)

    @app.post('/api/shutdown')
    def shutdown():
        service.stop()
        if app.state.shutdown:
            app.state.shutdown()
        return {'shutting_down': True}
    return app
