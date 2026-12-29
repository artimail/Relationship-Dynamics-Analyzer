"""Scheduled processor entrypoint. Installation never opens the real database."""
import contextlib
import json
import os
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.config import load
from app.privacy.runtime_guard import windows_sid
from app.privacy.runtime_guard import authorize_runtime
from tools.prepare_desktop import provision_desktop


def run(deployment):
    policy=json.loads(Path(deployment).read_text(encoding='utf-8-sig'))
    if policy.get('ollama'):
        runtime=policy['ollama']
        os.environ.update(RDA_OLLAMA_PORT=str(runtime['port']),RDA_OLLAMA_EXE=runtime['executable'],RDA_OLLAMA_MODELS=runtime['models'])
    state=Path(policy['state_dir'])
    status=state/'status.json'
    request_file=state/'verify.request.json'
    request=json.loads(request_file.read_text()) if request_file.exists() else None
    verification=request is not None
    attempt=request['attempt'] if verification else None
    research_verification=verification and request.get('kind') in ('research_export','final_research_update')
    research_check=None
    final_check=None
    def report(value):
        # Sanitized metadata only; never settings/key/config/database content.
        value.update(attempt=attempt,pid=os.getpid(),processor_sid=windows_sid(),verification=verification)
        if research_verification:value['research_export']=research_check
        if final_check is not None:value['final_update']=final_check
        temporary=status.with_suffix('.tmp')
        temporary.write_text(json.dumps(value),encoding='utf-8');temporary.replace(status)
    try:
        report({'state':'starting'})
        if windows_sid()!=policy['processor_sid']:raise ValueError('installer_identity_mismatch')
        production_public,production_source=provision_desktop(state/'desktop'/policy['deployment_id'],policy['processor_sid'],policy['viewer_sid'],policy['task'],policy['port'])
        config_path=policy['private_config']
        if verification:
            # Branch BEFORE load/authorize of any real private configuration.
            # Own fictional config, DB, messages, key, pipe, port and paths.
            synthetic=state/'verification'/attempt
            synthetic.mkdir(parents=True,exist_ok=True)
            config_path=synthetic/'config.yaml'
            config_path.write_text('mode: synthetic\ndata_dir: data\nreports_dir: reports\nmodel: qwen3:8b\nanalysis_language: ru\nnum_predict: 1800\n',encoding='utf-8')
            cfg=load(config_path);cfg.setup()
            from app.synthetic import create_export
            from app.database.repository import Repository
            from app.importers.telegram_html import import_export
            from app.segmentation.episode_builder import build_episodes
            export=cfg.data_dir/'synthetic/export';create_export(export)
            repo=Repository(cfg.db)
            try:import_export(repo,export,cfg);build_episodes(repo,cfg)
            finally:repo.close()
            if research_verification:
                from tools.research_export_acceptance import prepare,synthetic_signature
                if request.get('kind')=='final_research_update':
                    from tools.final_update_acceptance import verify
                    def progress(value):
                        nonlocal final_check
                        final_check=value
                        diagnostic=synthetic/'final-acceptance.json'
                        temporary=diagnostic.with_suffix('.tmp')
                        temporary.write_text(json.dumps(value),encoding='utf-8');temporary.replace(diagnostic)
                        report({'state':'checking-synthetic-regressions'})
                    final_check=verify(on_progress=progress)
                research_check=prepare(cfg)
                source_signature=synthetic_signature(cfg)
            public,source=provision_desktop(synthetic/'broker',policy['processor_sid'],policy['viewer_sid'],policy['task'],policy['verification_port'])
            model_check={'passed':False,'error':'not_requested','synthetic_only':True}
            if policy.get('verify_model',True) and not research_verification:
                report({'state':'checking-local-model'})
                from tools.verify_local_model import verify
                model_check=verify(cfg)
        else:
            cfg=load(config_path);authorize_runtime(cfg)
            if cfg.mode!='private':raise ValueError('private_processor_setup_required')
            public,source=production_public,production_source
            model_check={'passed':False,'error':'normal_launch_no_acceptance_test'}
        settings=json.loads(source.read_text(encoding='utf-8'))
        from web_launcher import main
        def ready():report({'state':'ready','public':public,'production_public':production_public,'protected_config':str(config_path) if verification else None,'model_check':model_check})
        with (state/'startup.log').open('w',encoding='utf-8') as stream,contextlib.redirect_stdout(stream),contextlib.redirect_stderr(stream):
            code=main(['--config',str(config_path),'--broker',str(source),'--port',str(public['port']),'--no-browser'],
                      installed_desktop={'settings':settings,'verification':verification,'on_ready':ready})
        if research_verification:
            unchanged=synthetic_signature(cfg)==source_signature
            research_check['source_database_unchanged']=unchanged
            if not unchanged:code=1
        report({'state':'stopped' if code==0 else 'failed','exit_code':code})
        return code
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).isascii() and str(error).replace('_','').isalnum() else 'processor_start_failed'
        report({'state':'failed','error':code})
        return 1

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--deployment',required=True)
    raise SystemExit(run(parser.parse_args().deployment))
