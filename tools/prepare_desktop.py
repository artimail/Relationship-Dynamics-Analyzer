"""User-run one-time provisioning under RDAProcessor; never changes filesystem ACLs."""
import argparse
import json
import secrets
import shutil
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
PUBLIC_FILES=('app/__init__.py','app/desktop/__init__.py','app/desktop/broker.py','app/desktop/winpipe.py',
              'desktop_launcher.py','Start RDA.bat','RDA_1_1_INSTALL.md')
sys.path.insert(0,str(ROOT))
from app.config import load
from app.privacy.runtime_guard import authorize_runtime, windows_sid
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def provision_desktop(directory, processor, viewer, task, port):
    """New installer-owned key, wholly separate from every existing private key.

    Reuse the public sidecar without reading a private key during acceptance.
    Only the normal host later reads its own new broker key to sign tickets.
    """
    directory=Path(directory)
    source=directory/'desktop.broker.json'
    public_path=directory/'desktop.public.json'
    if public_path.exists():
        public=json.loads(public_path.read_text(encoding='utf-8'))
        if not source.is_file() or any(public[k]!=v for k,v in {'processor_sid':processor,'viewer_sid':viewer,'task':task,'port':port}.items()):
            raise ValueError('installed_broker_metadata_mismatch')
        return public,source
    directory.mkdir(parents=True,exist_ok=True)
    if source.exists():
        # Recover our own atomically written NEW installation key if the prior
        # process stopped before its public sidecar. Never consult old keys.
        settings=json.loads(source.read_text(encoding='utf-8'))
        key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(settings['private_key']))
        if any(settings[k]!=v for k,v in {'processor_sid':processor,'viewer_sid':viewer,'task':task,'port':port}.items()):
            raise ValueError('installed_broker_metadata_mismatch')
    else:
        key=Ed25519PrivateKey.generate()
        settings={'processor_sid':processor,'viewer_sid':viewer,'task':task,'port':port,'pipe':'RDA-'+secrets.token_hex(16),'private_key':key.private_bytes_raw().hex()}
        temporary=source.with_suffix('.tmp-'+secrets.token_hex(8))
        with temporary.open('x',encoding='utf-8') as stream:json.dump(settings,stream)
        temporary.replace(source)
    public={k:v for k,v in settings.items() if k!='private_key'}
    public['public_key']=key.public_key().public_bytes_raw().hex()
    temporary=public_path.with_suffix('.tmp-'+secrets.token_hex(8))
    with temporary.open('x',encoding='utf-8') as stream:json.dump(public,stream)
    temporary.replace(public_path)
    return public,source


def prepare_for_installer(cfg, processor, viewer, state_dir, task, port):
    """Read existing private material; provision missing key ONLY outside private root.

    Called by the processor task, never by the administrator/viewer. state_dir is
    a new processor-only directory provisioned by Install-RDA.ps1.
    """
    import re
    if cfg.mode!='private':raise ValueError('private_processor_setup_required')
    authorize_runtime(cfg)
    if windows_sid()!=processor or viewer==processor or not re.fullmatch(r'S-1-(?:\d+-)*\d+',viewer):
        raise ValueError('installer_identity_mismatch')
    state_dir=Path(state_dir).resolve()
    if state_dir.is_relative_to(cfg.data_dir.resolve().parent):
        raise ValueError('installer_state_must_be_outside_private')
    original=cfg.data_dir.resolve().parent/'desktop.broker.json'
    source=original if original.is_file() else state_dir/'desktop.broker.json'
    if source.is_file():
        settings=json.loads(source.read_text(encoding='utf-8-sig'))
        if settings['processor_sid']!=processor or settings['viewer_sid']!=viewer or settings['port']!=port:
            raise ValueError('existing_broker_identity_or_port_mismatch')
        key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(settings['private_key']))
    else:
        key=Ed25519PrivateKey.generate()
        settings={'processor_sid':processor,'viewer_sid':viewer,'private_key':key.private_bytes_raw().hex(),
                  'pipe':'RDA-'+secrets.token_hex(16),'port':port,'task':task}
        with source.open('x',encoding='utf-8') as stream:json.dump(settings,stream)
    public={k:settings[k] for k in ('processor_sid','viewer_sid','pipe','port')}
    public.update(task=task,public_key=key.public_key().public_bytes_raw().hex())
    return settings,public,source

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    parser.add_argument('--viewer-sid',required=True)
    parser.add_argument('--public-output',required=True)
    args=parser.parse_args()
    cfg=load(args.config)
    if cfg.mode!='private': raise ValueError('private_processor_setup_required')
    authorize_runtime(cfg)
    processor=windows_sid()
    import re
    if not re.fullmatch(r'S-1-(?:\d+-)*\d+',args.viewer_sid) or args.viewer_sid==processor:
        raise ValueError('distinct_viewer_sid_required')
    destination=Path(args.public_output).resolve()
    if destination.exists(): raise ValueError('public_output_must_be_new_directory')
    if not all((ROOT/name).is_file() for name in PUBLIC_FILES):
        raise ValueError('incomplete_code_package')
    private_path=cfg.data_dir.resolve().parent/'desktop.broker.json'
    if private_path.exists():
        settings=json.loads(private_path.read_text(encoding='utf-8'))
        if settings['processor_sid']!=processor or settings['viewer_sid']!=args.viewer_sid:
            raise ValueError('existing_broker_identity_mismatch')
        key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(settings['private_key']))
    else:
        key=Ed25519PrivateKey.generate()
        settings={'processor_sid':processor,'viewer_sid':args.viewer_sid,'private_key':key.private_bytes_raw().hex(),
                  'pipe':'RDA-'+secrets.token_hex(16),'task':'RDA-Processor-1.1','port':8766}
        with private_path.open('x',encoding='utf-8') as file:
            json.dump(settings,file,indent=2)
    public={k:settings[k] for k in ('processor_sid','viewer_sid','pipe','task','port')}
    public['public_key']=key.public_key().public_bytes_raw().hex()
    destination.mkdir(parents=True)
    (destination/'app/desktop').mkdir(parents=True)
    for name in PUBLIC_FILES:
        shutil.copyfile(ROOT/name,destination/name)
    wheels=ROOT/'wheels'
    if wheels.is_dir():
        (destination/'wheels').mkdir()
        for pattern in ('cryptography-*.whl','cffi-*.whl','pycparser-*.whl'):
            for wheel in wheels.glob(pattern):
                shutil.copyfile(wheel,destination/'wheels'/wheel.name)
    (destination/'desktop.public.json').write_text(json.dumps(public,indent=2),encoding='utf-8')
    print('Public launcher prepared. No private configuration or key was copied. Register the processor task next.')


if __name__=='__main__':
    try: main()
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).isascii() and str(error).replace('_','').isalnum() else 'desktop_setup_failed'
        print(code+'; no private details logged.'); raise SystemExit(1)
