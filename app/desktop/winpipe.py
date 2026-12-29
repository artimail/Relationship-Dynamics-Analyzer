"""Bounded local Windows pipes with SID identification; no delegation/remote clients."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
import re
import time

if os.name == 'nt':
    k = c.WinDLL('kernel32', use_last_error=True)
    a = c.WinDLL('advapi32', use_last_error=True)
    def bind(lib, name, result, args):
        fn = getattr(lib, name); fn.restype = result; fn.argtypes = args
        return fn
    bind(k,'CreateNamedPipeW',w.HANDLE,[w.LPCWSTR,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,c.c_void_p])
    bind(k,'CreateFileW',w.HANDLE,[w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE])
    bind(k,'ConnectNamedPipe',w.BOOL,[w.HANDLE,c.c_void_p])
    bind(k,'DisconnectNamedPipe',w.BOOL,[w.HANDLE])
    bind(k,'ReadFile',w.BOOL,[w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.c_void_p])
    bind(k,'WriteFile',w.BOOL,[w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.c_void_p])
    bind(k,'PeekNamedPipe',w.BOOL,[w.HANDLE,c.c_void_p,w.DWORD,c.c_void_p,c.POINTER(w.DWORD),c.c_void_p])
    bind(k,'CloseHandle',w.BOOL,[w.HANDLE])
    bind(k,'LocalFree',w.HANDLE,[w.HANDLE])
    bind(k,'GetCurrentThread',w.HANDLE,[])
    bind(k,'OpenProcess',w.HANDLE,[w.DWORD,w.BOOL,w.DWORD])
    bind(a,'OpenProcessToken',w.BOOL,[w.HANDLE,w.DWORD,c.POINTER(w.HANDLE)])
    bind(a,'OpenThreadToken',w.BOOL,[w.HANDLE,w.DWORD,w.BOOL,c.POINTER(w.HANDLE)])
    bind(a,'GetTokenInformation',w.BOOL,[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)])
    bind(a,'ConvertSidToStringSidW',w.BOOL,[c.c_void_p,c.POINTER(w.LPWSTR)])
    bind(a,'ConvertStringSecurityDescriptorToSecurityDescriptorW',w.BOOL,[w.LPCWSTR,w.DWORD,c.POINTER(c.c_void_p),c.c_void_p])
    bind(a,'ImpersonateNamedPipeClient',w.BOOL,[w.HANDLE])
    bind(a,'RevertToSelf',w.BOOL,[])

def check(ok):
    if not ok:
        raise OSError('windows_local_bridge_failed')

def token_sid(token):
    size = w.DWORD()
    a.GetTokenInformation(token,1,None,0,c.byref(size))
    buf = c.create_string_buffer(size.value)
    check(a.GetTokenInformation(token,1,buf,size,c.byref(size)))
    sid = c.cast(buf,c.POINTER(c.c_void_p))[0]
    text = w.LPWSTR()
    check(a.ConvertSidToStringSidW(sid,c.byref(text)))
    try:
        return text.value
    finally:
        k.LocalFree(c.cast(text,w.HANDLE))

def process_sid(pid):
    handle = k.OpenProcess(0x1000,False,pid)
    check(handle)
    token = w.HANDLE()
    try:
        check(a.OpenProcessToken(handle,8,c.byref(token)))
        return token_sid(token)
    finally:
        if token: k.CloseHandle(token)
        k.CloseHandle(handle)

def client_sid(handle):
    check(a.ImpersonateNamedPipeClient(handle))
    token = w.HANDLE()
    try:
        check(a.OpenThreadToken(k.GetCurrentThread(),8,True,c.byref(token)))
        return token_sid(token)
    finally:
        if token: k.CloseHandle(token)
        # Continuing under a client identity after failure is unsafe.
        if not a.RevertToSelf():
            os._exit(74)

def pipe_path(name):
    if not re.fullmatch(r'RDA-[a-f0-9]{32}',name):
        raise ValueError('invalid_pipe_name')
    return '\\\\.\\pipe\\' + name

def write(handle, value):
    raw = json.dumps(value,separators=(',',':')).encode()
    if len(raw)>4096: raise ValueError('bridge_message_too_large')
    size = w.DWORD()
    check(k.WriteFile(handle,raw,len(raw),c.byref(size),None))
    check(size.value == len(raw))

def read(handle, timeout=3):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        available=w.DWORD()
        check(k.PeekNamedPipe(handle,None,0,None,c.byref(available),None))
        if available.value:
            if available.value>4096: raise ValueError('bridge_message_too_large')
            data=c.create_string_buffer(4096); size=w.DWORD()
            check(k.ReadFile(handle,data,4096,c.byref(size),None))
            return json.loads(data.raw[:size.value])
        time.sleep(.025)
    raise TimeoutError('local_bridge_timeout')

class PipeServer:
    def __init__(self, name, processor_sid, viewer_sid):
        if os.name!='nt': raise ValueError('windows_required')
        for sid in (processor_sid,viewer_sid):
            if not re.fullmatch(r'S-1-(?:\d+-)*\d+',sid): raise ValueError('invalid_sid')
        # Client rights omit FILE_CREATE_PIPE_INSTANCE (bit 4).
        sddl=f'D:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;GA;;;{processor_sid})(A;;0x12019b;;;{viewer_sid})'
        descriptor=c.c_void_p()
        check(a.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl,1,c.byref(descriptor),None))
        class Attributes(c.Structure):
            _fields_=[('length',w.DWORD),('descriptor',c.c_void_p),('inherit',w.BOOL)]
        attrs=Attributes(c.sizeof(Attributes),descriptor,False)
        try:
            self.handle=k.CreateNamedPipeW(pipe_path(name),3|0x80000,4|2|1|8,1,4096,4096,1000,c.byref(attrs))
        finally:
            k.LocalFree(descriptor)
        if self.handle==c.c_void_p(-1).value: raise OSError('bridge_already_exists_or_denied')
        self.viewer_sid=viewer_sid
    def serve(self, handler, stop):
        while not stop.is_set():
            connected=k.ConnectNamedPipe(self.handle,None)
            if not connected and c.get_last_error()!=535:
                time.sleep(.05); continue
            try:
                request=read(self.handle)
                if client_sid(self.handle)!=self.viewer_sid:
                    raise ValueError('viewer_sid_rejected')
                write(self.handle,handler(request))
                # Give the client time to consume the bounded reply before disconnect.
                deadline=time.monotonic()+2
                while time.monotonic()<deadline and not stop.is_set():
                    try:
                        if read(self.handle,.2)=={'ack':True}: break
                    except TimeoutError: continue
                    except OSError: break
            except (ValueError,OSError,TimeoutError):
                pass  # Never log keys, responses or private configuration.
            finally:
                k.DisconnectNamedPipe(self.handle)
    def close(self):
        k.CloseHandle(self.handle)

def exchange(name, request):
    if os.name!='nt': raise ValueError('windows_required')
    # Identification only: the server cannot act with the viewer's privileges.
    deadline=time.monotonic()+3
    while True:
        handle=k.CreateFileW(pipe_path(name),0x100003,0,None,3,0x100000|0x10000,None)
        if handle!=c.c_void_p(-1).value: break
        code=c.get_last_error()
        if code==5: raise ValueError('viewer_pipe_access_denied')
        if code not in (231,233) or time.monotonic()>deadline: raise OSError('local_bridge_not_ready')
        time.sleep(.025)
    try:
        write(handle,request)
        response=read(handle)
        write(handle,{'ack':True})
        return response
    finally:
        k.CloseHandle(handle)
