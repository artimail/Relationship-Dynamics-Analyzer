import secrets
import time
from http.cookies import SimpleCookie
from starlette.responses import JSONResponse

class LocalSecurity:
    def __init__(self, app, port, session, csrf):
        self.app, self.port, self.session, self.csrf = app, port, session, csrf
        self.origin = f'http://127.0.0.1:{port}'

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            if scope['type'] == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
            else:
                await self.app(scope, receive, send)
            return
        headers = {}
        duplicates = False
        for k, v in scope['headers']:
            key = k.decode('latin1').lower()
            if key in headers and key in ('host', 'origin', 'cookie', 'x-rda-csrf', 'content-length'):
                duplicates = True
            headers[key] = v.decode('latin1')
        path = scope['path']
        method = scope['method']
        public = path in ('/', '/favicon.svg', '/static/app.css', '/static/app.js','/static/research_review.js', '/api/unlock', '/health')
        client = scope.get('client')
        error = None
        if duplicates or not client or client[0] != '127.0.0.1' or headers.get('host') != f'127.0.0.1:{self.port}':
            error = 'untrusted_local_request'
        if any(k in headers for k in ('forwarded', 'x-forwarded-host', 'x-forwarded-for', 'x-forwarded-proto')):
            error = 'proxy_headers_forbidden'
        if headers.get('origin') is not None and headers['origin'] != self.origin:
            error = 'foreign_origin_forbidden'
        if headers.get('sec-fetch-site') not in (None, 'none', 'same-origin'):
            error = 'cross_site_request_forbidden'
        try:
            cookies = SimpleCookie(headers.get('cookie', ''))
            authenticated = secrets.compare_digest(cookies.get('rda_session').value, self.session) if cookies.get('rda_session') else False
        except Exception:
            authenticated = False
        if not public and not authenticated:
            error = 'authentication_required'
        if method not in ('GET', 'HEAD'):
            if method != 'POST' or headers.get('origin') != self.origin or headers.get('content-type', '').split(';')[0] != 'application/json':
                error = 'invalid_mutation_request'
            if path != '/api/unlock' and (not authenticated or not secrets.compare_digest(headers.get('x-rda-csrf', '').encode('utf-8'), self.csrf.encode('ascii'))):
                error = 'csrf_rejected'
        if error:
            await JSONResponse({'error': error}, status_code=403, headers={'Cache-Control': 'no-store'})(scope, receive, send)
            return
        if method == 'POST':
            body = bytearray()
            while True:
                event = await receive()
                if event['type'] != 'http.request':
                    return
                body.extend(event.get('body', b''))
                if len(body) > 16384:
                    await JSONResponse({'error': 'request_too_large'}, status_code=413)(scope, receive, send)
                    return
                if not event.get('more_body'):
                    break
            delivered = False
            original_receive = receive
            async def limited_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
                return await original_receive()
            receive = limited_receive
        async def secure_send(message):
            if message['type'] == 'http.response.start':
                report = path.startswith('/files/') and path.endswith('.html')
                policy = ("default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'; sandbox allow-same-origin" if report else
                          "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
                additions = {'cache-control': 'no-store', 'pragma': 'no-cache', 'x-content-type-options': 'nosniff',
                             'referrer-policy': 'no-referrer', 'cross-origin-resource-policy': 'same-origin',
                             'cross-origin-opener-policy': 'same-origin', 'x-frame-options': 'SAMEORIGIN' if report else 'DENY',
                             'content-security-policy': policy, 'permissions-policy': 'camera=(), microphone=(), geolocation=(), payment=()'}
                message['headers'] = [(k, v) for k, v in message.get('headers', []) if k.decode().lower() not in additions]
                message['headers'] += [(k.encode(), v.encode()) for k, v in additions.items()]
            await send(message)
        await self.app(scope, receive, secure_send)
