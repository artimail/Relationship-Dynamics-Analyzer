import base64
import json
import re
import secrets
import threading
import time
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from .winpipe import PipeServer, process_sid

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':')).encode()

class Tickets:
    def __init__(self, initial=None, ttl=60):
        self.ttl=ttl; self.lock=threading.Lock(); self.keys={}
        if initial: self.keys[initial]=time.monotonic()+ttl
    def issue(self):
        with self.lock:
            self.keys={k:v for k,v in self.keys.items() if v>time.monotonic()}
            if len(self.keys)>=8: self.keys.pop(next(iter(self.keys)))
            key=secrets.token_urlsafe(32); self.keys[key]=time.monotonic()+self.ttl
            return key
    def consume(self,key):
        with self.lock:
            expiry=self.keys.pop(key,0)
            return expiry>time.monotonic()

class Broker:
    def __init__(self, settings, tickets, port):
        import os
        if process_sid(os.getpid())!=settings['processor_sid']:
            raise ValueError('broker_wrong_process_account')
        self.settings=settings; self.tickets=tickets; self.port=port
        self.key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(settings['private_key']))
        self.pipe=PipeServer(settings['pipe'],settings['processor_sid'],settings['viewer_sid'])
        self.stop=threading.Event()
        self.thread=threading.Thread(target=self.pipe.serve,args=(self.reply,self.stop),daemon=True)
    def reply(self,request):
        if not isinstance(request,dict) or set(request)!={'nonce'} or not re.fullmatch('[a-f0-9]{64}',str(request['nonce'])):
            raise ValueError('invalid_bridge_request')
        value={'nonce':request['nonce'],'expires':int(time.time())+60,
               'url':f'http://127.0.0.1:{self.port}/#key={self.tickets.issue()}',
               'processor_sid':self.settings['processor_sid']}
        return {'value':value,'signature':self.key.sign(canonical(value)).hex()}
    def start(self): self.thread.start()
    def close(self):
        self.stop.set()
        if self.thread.is_alive(): self.thread.join(6)
        self.pipe.close()

def verify(response, public, nonce):
    try:
        value=response['value']
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public['public_key'])).verify(bytes.fromhex(response['signature']),canonical(value))
        if value['nonce']!=nonce or value['processor_sid']!=public['processor_sid']:
            raise ValueError('identity_mismatch')
        if not time.time()<value['expires']<=time.time()+65:
            raise ValueError('expired_ticket')
        if not re.fullmatch(r'http://127\.0\.0\.1:'+str(public['port'])+r'/#key=[A-Za-z0-9_-]{40,64}',value['url']):
            raise ValueError('invalid_ticket_url')
        return value['url']
    except Exception:
        raise ValueError('broker_identity_or_signature_rejected') from None
