"""Copy only Ollama executable/libraries and qwen3:8b referenced blobs, offline."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

def safe(path):
    path=Path(path).absolute()
    for item in (path,*path.parents):
        if item.is_symlink() or (item.exists() and getattr(item.lstat(),'st_file_attributes',0)&0x400):raise ValueError('reparse_point_in_model_path')
    return path

def copy_blob(source,target,digest,size):
    if not re.fullmatch('sha256:[a-f0-9]{64}',digest):raise ValueError('invalid_model_digest')
    source=safe(source/'blobs'/digest.replace(':','-'));target=safe(target/'blobs'/digest.replace(':','-'))
    if source.stat().st_size!=size:raise ValueError('model_blob_size_mismatch')
    if target.exists() and target.stat().st_size==size:
        with target.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()==digest[7:]:return source
    target.parent.mkdir(parents=True,exist_ok=True)
    tmp=target.with_suffix('.copying');h=hashlib.sha256()
    with source.open('rb') as src,tmp.open('wb') as dst:
        while block:=src.read(4*1024*1024):h.update(block);dst.write(block)
    if h.hexdigest()!=digest[7:]:tmp.unlink();raise ValueError('model_blob_hash_mismatch')
    tmp.replace(target)
    return source

def copy_models(source,target):
    source=safe(source);target=safe(target)
    relative=Path('manifests/registry.ollama.ai/library/qwen3/8b')
    raw=safe(source/relative).read_bytes();manifest=json.loads(raw)
    queue=[manifest];seen=set();total=0
    while queue:
        node=queue.pop()
        for ref in [node['config'],*node['layers']]:
            digest=ref['digest']
            if digest in seen:continue
            seen.add(digest);total+=ref['size']
            path=copy_blob(source,target,digest,ref['size'])
            if ref['mediaType']=='application/vnd.docker.distribution.manifest.v2+json':
                if ref['size']>1024*1024:raise ValueError('manifest_layer_too_large')
                queue.append(json.loads(path.read_bytes()))
    destination=target/relative;destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix('.copying');temp.write_bytes(raw);temp.replace(destination)
    return {'model':'qwen3:8b','blobs':len(seen),'bytes':total}

def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--source-exe',required=True);parser.add_argument('--source-models',required=True);parser.add_argument('--runtime',required=True);parser.add_argument('--models',required=True);parser.add_argument('--approved',required=True)
    args=parser.parse_args();exe=safe(args.source_exe);runtime=safe(args.runtime);runtime.mkdir(parents=True,exist_ok=True)
    approved=json.loads(Path(args.approved).read_text())
    for entry in approved['files']:
        relative=Path(entry['path'])
        if relative.is_absolute() or '..' in relative.parts:raise ValueError('unsafe_ollama_asset')
        path=safe(exe.parent/relative);destination=safe(runtime/relative);destination.parent.mkdir(parents=True,exist_ok=True)
        if not destination.exists() or destination.stat().st_size!=path.stat().st_size:shutil.copy2(path,destination)
        with destination.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if actual!=entry['sha256']:shutil.copy2(path,destination)
        with destination.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=entry['sha256']:raise ValueError('ollama_binary_hash_mismatch')
    manifest=safe(Path(args.source_models)/'manifests/registry.ollama.ai/library/qwen3/8b')
    if hashlib.sha256(manifest.read_bytes()).hexdigest()!=approved['manifest_sha256']:raise ValueError('qwen_manifest_changed')
    print(json.dumps(copy_models(Path(args.source_models),Path(args.models))))

if __name__=='__main__':
    try:main()
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).replace('_','').isalnum() else 'local_ollama_copy_failed'
        if isinstance(error,OSError) and (error.errno==28 or getattr(error,'winerror',None)==112):code='local_ollama_copy_disk_full'
        print(json.dumps({'error':code}));sys.exit(1)
