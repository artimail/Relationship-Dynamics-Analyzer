"""Loopback-only client. No proxies, redirects, tools, uploads, model pulls or cloud fallback."""
import json
import os
import time
import urllib.error
import urllib.request
from app.database.repository import dump

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('redirect_forbidden')

class OllamaClient:
    BASE = 'http://127.0.0.1:11434'

    def __init__(self, config):
        self.config = config
        self.port=int(os.environ.get('RDA_OLLAMA_PORT','11434'))
        if not 1024<=self.port<=65535:raise ValueError('invalid_ollama_port')
        self.BASE=f'http://127.0.0.1:{self.port}'
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.digest = None
        self.disable_thinking = False

    def api(self, path, payload=None):
        if self.config.mode == 'private':
            from app.desktop.ollama_owner import verify_owner
            verify_owner(self.port)
        if path not in ('/api/tags', '/api/show', '/api/version', '/api/ps', '/api/chat'):
            raise ValueError('forbidden_endpoint')
        data = dump(payload).encode('utf-8') if payload is not None else None
        req = urllib.request.Request(self.BASE + path, data, {'Content-Type': 'application/json'})
        try:
            with self.opener.open(req, timeout=self.config.request_timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError('ollama_response_too_large')
                return json.loads(raw)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            raise ValueError('ollama_unavailable_or_timeout') from None

    def ensure_local_model(self):
        self.config.validate()
        models = self.api('/api/tags').get('models', [])
        model = next((m for m in models if m.get('name') == self.config.model), None)
        if model is None:
            raise ValueError('configured_local_model_not_installed')
        info = self.api('/api/show', {'model': self.config.model})
        if any(info.get(k) for k in ('remote_host', 'remote_model')) or model.get('remote_host'):
            raise ValueError('remote_model_forbidden')
        if model.get('size', 0) < 1024 * 1024 or not info.get('model_info'):
            raise ValueError('local_weights_not_verified')
        self.digest = model['digest']
        controls = info.get('thinking', {}).get('values', [])
        self.disable_thinking = False in controls or ('thinking' in info.get('capabilities', []) and not controls)
        return {'model': self.config.model, 'digest': self.digest, 'details': info.get('details', {}), 'model_info': info['model_info'], 'thinking_disabled': self.disable_thinking}

    def budget(self, system, schema):
        # JSON schema is supplied only as Ollama's grammar, not duplicated in the
        # textual system prompt. UTF-8 bytes remain a conservative input-token bound.
        fixed = len(system.encode('utf-8')) + 256
        return self.config.num_ctx - self.config.num_predict - fixed

    def chat(self, system, payload, schema):
        if self.digest is None:
            self.ensure_local_model()
        user = dump(payload)
        if len(user.encode('utf-8')) > self.budget(system, schema):
            raise ValueError('context_budget_exceeded')
        start = time.monotonic()
        response = self.api('/api/chat', {
            'model': self.config.model, 'stream': False, 'keep_alive': '5m', 'format': schema,
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': user}],
            'options': self.parameters(), **({'think': False} if self.disable_thinking else {})})
        if not response.get('done') or response.get('done_reason') == 'length':
            raise ValueError('truncated_model_response')
        metrics = {k: response[k] for k in ('eval_count', 'eval_duration', 'prompt_eval_count', 'prompt_eval_duration', 'total_duration') if k in response}
        if self.disable_thinking:
            metrics['thinking_requested'] = False
        if metrics.get('prompt_eval_count', 0) + self.config.num_predict > self.config.num_ctx:
            raise ValueError('context_capacity_not_verified')
        return response['message']['content'], metrics, time.monotonic() - start

    def parameters(self):
        return {'num_ctx': self.config.num_ctx, 'num_predict': self.config.num_predict,
                'temperature': self.config.temperature, 'seed': self.config.seed}
