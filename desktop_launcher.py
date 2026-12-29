"""Viewer entrypoint: reads only public pin/config, never the private dataset."""
import json
import secrets
import subprocess
import time
import webbrowser
from pathlib import Path

def main():
    from app.desktop.winpipe import exchange
    from app.desktop.broker import verify
    public=json.loads(Path(__file__).with_name('desktop.public.json').read_text(encoding='utf-8'))
    def connect():
        nonce=secrets.token_hex(32)
        return verify(exchange(public['pipe'],{'nonce':nonce}),public,nonce)
    try:
        url=connect()
    except OSError:
        result=subprocess.run(['schtasks.exe','/Run','/TN',public['task']],capture_output=True,timeout=15,creationflags=0x08000000)
        if result.returncode: raise ValueError('task_start_denied_or_not_installed')
        deadline=time.monotonic()+120
        while True:
            try:
                url=connect(); break
            except OSError:
                if time.monotonic()>deadline: raise ValueError('processor_did_not_start_check_setup')
                time.sleep(.4)
    if not webbrowser.open(url,new=1):
        raise ValueError('browser_open_failed')  # Never print a bearer key.

if __name__=='__main__':
    try:
        main()
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).isascii() and str(error).replace('_','').isalnum() else 'desktop_start_failed'
        print('RDA: '+code+'. See INSTALL_WINDOWS.md or RDA_1_1_INSTALL.md. No private details logged.')
        raise SystemExit(1)
