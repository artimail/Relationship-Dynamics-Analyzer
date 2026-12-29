import argparse
import json
import sys
from .config import load
from .database.repository import Repository
from .privacy.runtime_guard import authorize_runtime
from .scheduler.checkpoint import exclusive_lock

def parser():
    p = argparse.ArgumentParser(description='RDA 1.1.2 — fully local, synthetic by default')
    p.add_argument('--config', help='Path to local YAML config (before subcommand)')
    commands = p.add_subparsers(dest='command', required=True)
    for name in ('init', 'synthetic', 'sender-names', 'import', 'segment', 'status', 'report', 'doctor','forwarded-audit','forwarded-backfill'):
        commands.add_parser(name)
    for name in ('analyze', 'resume'):
        commands.add_parser(name).add_argument('--minutes', type=float)
    release = commands.add_parser('release-shareable')
    release.add_argument('--sha256', required=True)
    release.add_argument('--confirm-reviewed', action='store_true')
    recheck=commands.add_parser('reanalyze-forwarded')
    recheck.add_argument('--ids',required=True,help='1-100 local episode IDs, comma-separated')
    recheck.add_argument('--minutes',type=float,default=15)
    return p

def emit(value):
    # Deliberately no messages, model completions, private names or exception bodies.
    try:
        print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)
    except UnicodeEncodeError:
        # Safe fallback for explicitly ASCII-only redirected consoles.
        print(json.dumps(value, ensure_ascii=True, indent=2), flush=True)

def main(argv=None):
    args = parser().parse_args(argv)
    repo = None
    try:
        config = load(args.config)
        authorize_runtime(config)
        config.setup()
        with exclusive_lock(config.data_dir / 'database' / '.runtime.lock'):
            if args.command == 'sender-names':
                from .importers.telegram_html import inspect_sender_names
                source = config.data_dir / ('synthetic/export' if config.mode == 'synthetic' else 'raw/Chat Export')
                result = inspect_sender_names(source, config)
                emit(result)
                return 0 if result['ready_for_import'] else 2
            repo = Repository(config.db)
            mode = repo.get_checkpoint('dataset_mode')
            if mode and mode != config.mode:
                raise ValueError('cannot_mix_private_and_synthetic_database')
            with repo.db:
                repo.checkpoint('dataset_mode', config.mode)
            if args.command == 'init':
                result = {'initialized': True, 'mode': config.mode}
            elif args.command == 'synthetic':
                if config.mode != 'synthetic':
                    raise ValueError('synthetic_command_requires_synthetic_mode')
                from .synthetic import create_export
                create_export(config.data_dir / 'synthetic' / 'export')
                result = {'synthetic_export_created': True}
            elif args.command == 'import':
                from .importers.telegram_html import import_export
                source = config.data_dir / ('synthetic/export' if config.mode == 'synthetic' else 'raw/Chat Export')
                result = import_export(repo, source, config)
            elif args.command == 'segment':
                from .segmentation.episode_builder import build_episodes
                result = {'episodes': build_episodes(repo, config)}
            elif args.command in ('forwarded-audit','forwarded-backfill'):
                from .analysis.attribution_review import audit
                if args.command=='forwarded-backfill':
                    from .importers.forwarded_backfill import enrich
                    result=enrich(repo,config.data_dir / ('synthetic/export' if config.mode=='synthetic' else 'raw/Chat Export'),config)
                else: result=audit(repo)
            elif args.command=='reanalyze-forwarded':
                from .analysis.attribution_review import queue
                from .scheduler.job_manager import run
                from .llm.ollama_client import OllamaClient
                ids=queue(repo,[int(s) for s in args.ids.split(',') if s.strip()])
                owned=None
                try:
                    if config.mode=='private':
                        from .desktop.ollama_owner import start_owned_runtime
                        owned=start_owned_runtime()
                    client=OllamaClient(config);client.ensure_local_model()
                    result=run(repo,config,client,args.minutes,only_episode_ids=ids,on_progress=emit)
                finally:
                    if owned is not None and owned.poll() is None:
                        owned.terminate();owned.wait(timeout=15)
            elif args.command in ('analyze', 'resume'):
                from .segmentation.episode_builder import build_episodes
                from .scheduler.job_manager import run
                from .llm.ollama_client import OllamaClient
                build_episodes(repo, config)
                client = OllamaClient(config)
                client.ensure_local_model()
                minutes = args.minutes if args.minutes is not None else (repo.get_checkpoint('last_session_minutes', config.session_minutes) if args.command == 'resume' else config.session_minutes)
                result = run(repo, config, client, minutes, on_progress=emit)
            elif args.command == 'status':
                from .scheduler.job_manager import coverage
                result = {**repo.counts(), 'coverage': coverage(repo), 'last_session': repo.get_checkpoint('last_session'),
                          'speed': repo.get_checkpoint('speed'), 'global_complete': bool(repo.get_checkpoint('global_root'))}
            elif args.command == 'report':
                from .reporting.report_builder import build_report
                result = build_report(repo, config)
            elif args.command == 'release-shareable':
                from .reporting.exporter import release
                result = release(config.reports_dir / 'shareable', args.sha256, args.confirm_reviewed)
            else:
                from .llm.ollama_client import OllamaClient
                client = OllamaClient(config)
                info = client.ensure_local_model()
                result = {'python': sys.version.split()[0], 'ollama': client.api('/api/version'),
                          'model': info['model'], 'digest': info['digest'], 'details': info['details'],
                          'runtime': client.api('/api/ps'), 'configured_context': config.num_ctx}
            emit(result)
            if args.command=='reanalyze-forwarded' and result['stop_reason'] not in ('selected_episodes_complete','deadline','insufficient_time_for_next_job','stopped_by_user','interrupted'):
                return 2
            if args.command in ('analyze', 'resume') and result['stop_reason'] not in ('complete', 'no_episodes', 'deadline', 'insufficient_time_for_next_job', 'interrupted'):
                return 2
            return 0
    except KeyboardInterrupt:
        emit({'error': 'interrupted_safe_to_resume'})
        return 130
    except Exception as error:
        # Restrict user-visible error codes to short machine codes; never dump tracebacks.
        text = str(error)
        safe = text if type(error) is ValueError and text.isascii() and text.replace('_', '').isalnum() and len(text) < 100 else 'operation_failed_no_private_details_logged'
        from .importers.sender_mapping import HINTS
        emit({'error': safe, **({'hint': HINTS[safe]} if safe in HINTS else {})})
        return 2
    finally:
        if repo:
            repo.close()
