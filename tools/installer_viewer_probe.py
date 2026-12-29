"""Actual viewer-SID authentication probe, with no browser or private evidence."""
import http.cookiejar
import json
import secrets
from pathlib import Path
import sys
import urllib.request
import urllib.error
from app.desktop.broker import verify
from app.desktop.winpipe import exchange,process_sid


def probe(public, expected_messages=0, research_export=False):
    import os
    if process_sid(os.getpid())!=public['viewer_sid']:raise ValueError('wrong_viewer_process_sid')
    nonce=secrets.token_hex(32)
    url=verify(exchange(public['pipe'],{'nonce':nonce}),public,nonce)
    origin=f"http://127.0.0.1:{public['port']}"
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    csrf=''
    def request(path,data=None):
        headers={'Origin':origin,'Content-Type':'application/json','X-RDA-CSRF':csrf}
        req=urllib.request.Request(origin+path,None if data is None else json.dumps(data).encode(),headers)
        with opener.open(req,timeout=10) as response:return json.load(response)
    def denied(path,data=None,headers=None):
        req=urllib.request.Request(origin+path,None if data is None else json.dumps(data).encode(),headers or {'Origin':origin,'Content-Type':'application/json'})
        try:
            with opener.open(req,timeout=10):pass
        except urllib.error.HTTPError as error:
            if error.code==403:return
            raise
        raise ValueError('security_probe_expected_denial')
    denied('/api/dashboard')
    if research_export:denied('/api/research/unauthorized/source/Q'+'0'*16)
    ticket=url.split('#key=')[1]
    csrf=request('/api/unlock',{'key':ticket})['csrf']
    denied('/api/unlock',{'key':ticket})
    denied('/api/shutdown',{}, {'Origin':origin,'Content-Type':'application/json','X-RDA-CSRF':'invalid'})
    denied('/api/shutdown',{}, {'Origin':'http://untrusted.invalid','Content-Type':'application/json','X-RDA-CSRF':csrf})
    session=request('/api/session')
    if session['mode']!='synthetic':raise ValueError('installation_probe_must_be_synthetic')
    dashboard=request('/api/dashboard')
    if dashboard['messages']!=expected_messages:raise ValueError('unexpected_verification_dataset')
    research=None
    if research_export:
        from tools.research_export_acceptance import verify_api
        def fetch_zip(path):
            with opener.open(origin+path,timeout=20) as response:
                data=response.read(5*1024*1024+1)
                if len(data)>5*1024*1024:raise ValueError('unexpected_synthetic_zip_size')
                return data
        research=verify_api(request,fetch_zip)
    if request('/api/shutdown',{})!={'shutting_down':True}:raise ValueError('verification_shutdown_failed')
    return {'passed':True,'viewer_sid':process_sid(os.getpid()),'authenticated':True,'synthetic_only':True,'shutdown_requested':True,'unauthenticated_denied':True,'ticket_replay_denied':True,'csrf_denied':True,'foreign_origin_denied':True,'research_export':research}


def check_private_denied(config):
    # Open attempt only; NEVER read bytes or enumerate the private directory.
    # The viewer's limited token must receive access denied on the known config.
    import ctypes as c
    from app.desktop.winpipe import k
    handle=k.CreateFileW(str(config),1,7,None,3,0,None)
    if handle!=c.c_void_p(-1).value:
        k.CloseHandle(handle)
        raise ValueError('private_config_read_access_not_isolated')
    if c.get_last_error()!=5:raise ValueError('private_access_denial_not_verified')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--public',required=True);parser.add_argument('--output',required=True);parser.add_argument('--attempt',required=True);parser.add_argument('--private-config',required=True);parser.add_argument('--expected-messages',type=int,default=0)
    parser.add_argument('--research-export',action='store_true')
    args=parser.parse_args()
    try:
        check_private_denied(args.private_config)
        result=probe(json.loads(Path(args.public).read_text(encoding='utf-8-sig')),args.expected_messages,args.research_export)
        result['private_read_denied']=True
    except Exception:result={'passed':False,'error':'viewer_authentication_probe_failed'}
    result['attempt']=args.attempt
    Path(args.output).write_text(json.dumps(result),encoding='utf-8')
    raise SystemExit(0 if result['passed'] else 1)
