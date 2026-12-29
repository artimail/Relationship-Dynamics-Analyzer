"""Private runs must not send messages to a runtime owned by the viewer account."""
import ctypes as c
from ctypes import wintypes as w
import os
import socket
import subprocess
import shutil
import time
from .winpipe import process_sid

def listener_pid(port):
    if os.name!='nt': raise ValueError('private_windows_isolation_required')
    dll=c.WinDLL('iphlpapi')
    fn=dll.GetExtendedTcpTable
    fn.argtypes=[c.c_void_p,c.POINTER(w.DWORD),w.BOOL,w.ULONG,c.c_int,w.ULONG]
    fn.restype=w.DWORD
    size=w.DWORD()
    fn(None,c.byref(size),False,2,3,0)
    buf=c.create_string_buffer(size.value)
    if fn(buf,c.byref(size),False,2,3,0): raise ValueError('ollama_owner_not_verified')
    count=c.cast(buf,c.POINTER(w.DWORD))[0]
    values=c.cast(c.byref(buf,4),c.POINTER(w.DWORD))
    matches=[]
    for i in range(count):
        row=[values[i*6+j] for j in range(6)]
        if socket.ntohs(row[2]&65535)==port:
            if row[1] != 0x0100007f:
                raise ValueError('ollama_not_loopback_only')
            matches.append(row[5])
    if len(set(matches))>1: raise ValueError('ollama_owner_not_verified')
    return matches[0] if matches else None

def verify_owner(port=None):
    try:
        port=int(port or os.environ.get('RDA_OLLAMA_PORT','11434'))
        pid=listener_pid(port)
        if pid is None: raise ValueError('ollama_unavailable_or_timeout')
        if process_sid(pid)!=process_sid(os.getpid()): raise ValueError('ollama_wrong_windows_account')
    except OSError:
        raise ValueError('ollama_owner_not_verified') from None

def start_owned_runtime():
    port=int(os.environ.get('RDA_OLLAMA_PORT','11434'))
    if not 1024<=port<=65535:raise ValueError('invalid_ollama_port')
    if listener_pid(port) is not None:
        verify_owner(port)
        return None
    executable=os.environ.get('RDA_OLLAMA_EXE') or shutil.which('ollama')
    if not executable: raise ValueError('ollama_executable_not_found')
    environment=dict(os.environ, OLLAMA_HOST=f'127.0.0.1:{port}', OLLAMA_DEBUG='false', OLLAMA_NO_CLOUD='1')
    if os.environ.get('RDA_OLLAMA_MODELS'):environment['OLLAMA_MODELS']=os.environ['RDA_OLLAMA_MODELS']
    child=subprocess.Popen([executable,'serve'],env=environment,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=0x08000000)
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        if child.poll() is not None: raise ValueError('ollama_processor_start_failed')
        if listener_pid(port) is not None:
            try: verify_owner(port)
            except Exception:
                child.terminate();child.wait(timeout=5);raise
            return child
        time.sleep(.2)
    child.terminate(); child.wait(timeout=5)
    raise ValueError('ollama_processor_start_failed')
