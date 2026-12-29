"""Bootstrap vendored wheels for the application-local CPython (no pip/MSI)."""
import base64
import csv
import hashlib
import importlib
import importlib.metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import struct
import sys
import zipfile


def check_runtime(root, dependencies=False):
    root=Path(root).resolve()
    if sys.version_info[:3] != (3,11,9) or struct.calcsize('P')!=8:
        raise ValueError('runtime_version_or_architecture')
    if Path(sys.base_prefix).resolve()!=root or Path(sys.prefix).resolve()!=root:
        raise ValueError('runtime_prefix_mismatch')
    if Path(sys.executable).resolve()!=root/'python.exe' or not sys.flags.isolated:
        raise ValueError('runtime_not_isolated')
    allowed=(root,root.parent/'code')
    if any(not any(Path(p).resolve().is_relative_to(base) for base in allowed) for p in sys.path):
        raise ValueError('runtime_path_escape')
    for name in ('encodings','ssl','_ssl','_socket','sqlite3','_sqlite3','hashlib','_hashlib','ctypes','_ctypes','asyncio','zoneinfo','subprocess','zipfile'):
        module=importlib.import_module(name)
        location=getattr(module,'__file__',None)
        if location and not Path(location).resolve().is_relative_to(root):
            raise ValueError('runtime_module_escape')
    for name in ('python311.dll','python311.zip','_ssl.pyd','_sqlite3.pyd','libssl-3.dll','libcrypto-3.dll','sqlite3.dll','vcruntime140.dll'):
        if not (root/name).is_file():raise ValueError('runtime_dll_missing')
    import sqlite3
    import ssl
    connection=sqlite3.connect(':memory:')
    try:connection.execute('select 1').fetchone()
    finally:connection.close()
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if dependencies:
        for name in ('fastapi','uvicorn','pydantic','pydantic_core','yaml','tzdata','cryptography','_cffi_backend'):
            importlib.import_module(name)
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key=Ed25519PrivateKey.generate();key.public_key().verify(key.sign(b'local-install-check'),b'local-install-check')
        from zoneinfo import ZoneInfo
        ZoneInfo('Europe/Kyiv')
        import pydantic
        pydantic.TypeAdapter(list[int]).validate_json('[1]')
    return {'python':'.'.join(map(str,sys.version_info[:3])),'bits':64,'isolated':True,'ssl':ssl.OPENSSL_VERSION,'dependencies':dependencies}


def wheel_files(path):
    """Validate wheel RECORD before returning any files. Reject traversal/collisions."""
    with zipfile.ZipFile(path) as wheel:
        names=wheel.namelist()
        if len(names)!=len(set(names)):raise ValueError('duplicate_wheel_entry')
        records=[n for n in names if n.endswith('.dist-info/RECORD')]
        if len(records)!=1:raise ValueError('wheel_record_missing')
        record=records[0]
        checks={}
        for name,digest,size in csv.reader(io.StringIO(wheel.read(record).decode('utf-8'))):
            if name in checks:raise ValueError('duplicate_record_entry')
            checks[name]=(digest,size)
        output=[]
        for info in wheel.infolist():
            name=info.filename
            if info.is_dir():continue
            parts=PurePosixPath(name).parts
            if not parts or name.startswith('/') or '\\' in name or ':' in name or '..' in parts:
                raise ValueError('unsafe_wheel_path')
            if name not in checks:raise ValueError('unrecorded_wheel_file')
            content=wheel.read(name);digest,size=checks[name]
            if name!=record:
                if not digest.startswith('sha256=') or str(len(content))!=size:
                    raise ValueError('invalid_wheel_record')
                actual=base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip('=')
                if actual!=digest.split('=',1)[1]:raise ValueError('wheel_record_hash_mismatch')
            if parts[0].endswith('.data'):
                if len(parts)<3 or parts[1] not in ('purelib','platlib'):
                    raise ValueError('unsupported_wheel_data')
                parts=parts[2:]
            output.append((Path(*parts),content))
        return output


def install_wheels(wheels, target):
    # Prepare the complete verified file map before the first write.
    files={}
    for path in sorted(Path(wheels).glob('*.whl')):
        for relative,content in wheel_files(path):
            identity=str(relative).casefold()
            if identity in files:raise ValueError('wheel_file_collision')
            files[identity]=(relative,content)
    if not files:raise ValueError('no_local_wheels')
    target=Path(target).resolve()
    if target.exists() and any(target.iterdir()):raise ValueError('dependency_target_not_empty')
    for relative,content in files.values():
        path=target/relative
        if not path.resolve().is_relative_to(target):raise ValueError('wheel_target_escape')
        path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(content)
    return len(files)


def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=('core','wheels','full'))
    parser.add_argument('--runtime',required=True)
    parser.add_argument('--wheels')
    parser.add_argument('--lock')
    args=parser.parse_args()
    result=check_runtime(args.runtime,dependencies=args.command=='full')
    if args.command=='wheels':result['vendored_files']=install_wheels(args.wheels,Path(args.runtime)/'Lib/site-packages')
    if args.command=='full' and args.lock:
        for line in Path(args.lock).read_text().splitlines():
            name,version=line.strip().split('==')
            if importlib.metadata.version(name)!=version:raise ValueError('dependency_version_mismatch')
    print(json.dumps(result))

if __name__=='__main__':
    try:main()
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).replace('_','').isalnum() else 'runtime_check_failed'
        if isinstance(error,ModuleNotFoundError) and error.name and error.name.replace('_','').replace('.','').isalnum():
            code='missing_required_module_'+error.name
        print(json.dumps({'error':code}));raise SystemExit(1)
