"""Desktop launcher. Never starts import or analysis; binds IPv4 loopback only."""
import argparse
import importlib.util
import logging
import secrets
import socket
import sys
import threading
import time
import webbrowser
import json
from pathlib import Path

def main(argv=None, *, installed_desktop=None):
    if sys.version_info < (3, 11):
        print('ERROR: Python 3.11 or newer is required.')
        return 1
    missing = [name for name in ('fastapi', 'uvicorn', 'pydantic', 'yaml', 'tzdata', 'cryptography') if importlib.util.find_spec(name) is None]
    if missing:
        print('ERROR: Missing local dependencies: ' + ', '.join(missing))
        print('Before adding private data, run: python -m pip install -r requirements-web.txt')
        print('The launcher does not download packages automatically.')
        return 1
    parser = argparse.ArgumentParser(description='RDA loopback dashboard')
    parser.add_argument('--config', default=str(Path(__file__).with_name('web.demo.yaml')))
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--broker', help='Processor-only private desktop broker configuration')
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535 or not Path(args.config).is_file():
        print('ERROR: Specify an existing configuration and a port between 1024 and 65535.')
        return 1
    from app.config import load
    from app.privacy.runtime_guard import authorize_runtime
    from app.scheduler.checkpoint import exclusive_lock
    from app.web.service import ResearchService
    from app.web.server import create_app
    import uvicorn
    sock = None
    service = None
    broker = None
    owned_runtime = None
    try:
        config = load(args.config)
        authorize_runtime(config)  # Before opening any data, files, listener or browser.
        broker_settings = None
        if args.broker:
            path = Path(args.broker).resolve()
            if installed_desktop is not None:
                # Normal host authorizes private configuration under RDAProcessor.
                # Verification never loads it and uses its own synthetic DB/key.
                # No CLI option bypasses the legacy broker-path guard.
                broker_settings = installed_desktop['settings']
            else:
                if config.mode != 'private' or not path.is_relative_to(config.data_dir.resolve().parent):
                    raise ValueError('broker_requires_private_processor_environment')
                broker_settings = json.loads(path.read_text(encoding='utf-8'))
        config.setup()
        with exclusive_lock(config.db.parent / '.web-server.lock'):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if sys.platform == 'win32':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(('127.0.0.1', args.port))
            except OSError:
                print('ERROR: Local port is occupied. Close the previous RDA server or use --port 8766.')
                return 1
            service = ResearchService(config)
            service.initialize()
            verification = bool(installed_desktop and installed_desktop.get('verification'))
            if args.broker and not verification:
                from app.desktop.ollama_owner import start_owned_runtime
                try:
                    owned_runtime = start_owned_runtime()
                except (ValueError,OSError):
                    print('Ollama processor runtime unavailable or owned by another account. Viewing works; analysis remains blocked.',flush=True)
            status = {'available': False} if verification else service.ollama()
            print('Python and local dependencies: OK', flush=True)
            print('Ollama: ' + ('available' if status['available'] else 'UNAVAILABLE; viewing still works, analysis requires local Ollama.'), flush=True)
            print('Mode: ' + config.mode + '. No import or analysis starts automatically.', flush=True)
            key = secrets.token_urlsafe(32)
            app = create_app(config, args.port, key, service=service, initialize=False)
            if args.broker:
                from app.desktop.broker import Broker
                broker = Broker(broker_settings, app.state.boot, args.port)
            # No access logs, traceback dumps, request URLs or message bodies.
            for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
                logger = logging.getLogger(name)
                logger.handlers = [logging.NullHandler()]
                logger.propagate = False
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
                log_config=None, access_log=False, proxy_headers=False, server_header=False,
                workers=1, timeout_graceful_shutdown=config.request_timeout + 20))
            app.state.shutdown = lambda: setattr(server, 'should_exit', True)
            url = f'http://127.0.0.1:{args.port}/#key={key}'
            def open_when_ready():
                for _ in range(200):
                    if server.started:
                        if broker:
                            broker.start()
                            if installed_desktop and installed_desktop.get('on_ready'):
                                installed_desktop['on_ready']()
                            print('Processor ready. Open the viewer desktop launcher.', flush=True)
                        elif args.no_browser or not webbrowser.open(url, new=1):
                            print('Open this one-time local URL within 60 seconds: ' + url, flush=True)
                        else:
                            print(f'Dashboard opened at http://127.0.0.1:{args.port}/', flush=True)
                        return
                    time.sleep(0.05)
                print('ERROR: Local server did not become ready.', flush=True)
            threading.Thread(target=open_when_ready, daemon=True).start()
            server.run(sockets=[sock])
            print('RDA server stopped. Saved checkpoints are retained.', flush=True)
            return 0
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        codes = {'private_isolation_not_prepared': 'Private Windows isolation is not prepared.',
                 'private_requires_separate_processor_account': 'Use the authorized, separate processor account.',
                 'private_reports_must_stay_inside_isolated_root': 'Private reports must remain inside the isolated root.',
                 'another_rda_process_is_running': 'Another RDA process is using this storage.',
                 'cannot_mix_private_and_synthetic_database': 'Private and synthetic databases cannot be mixed.'}
        print('ERROR: ' + codes.get(str(error), 'Startup failed. Check the configuration and local file permissions; private details were not logged.'), flush=True)
        return 1
    finally:
        if broker:
            broker.close()
        if service:
            service.join(service.config.request_timeout + 15)
        if owned_runtime and owned_runtime.poll() is None:
            owned_runtime.terminate()
            owned_runtime.wait(timeout=10)
        if sock:
            sock.close()

if __name__ == '__main__':
    raise SystemExit(main())
