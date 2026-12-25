"""Small single-host operations layer: instance lock, health, request IDs and logs."""
from __future__ import annotations
from contextvars import ContextVar
import json
import logging
import re
import time
from uuid import uuid4

REQUEST_ID = ContextVar("pulla_request_id", default="")

class JsonFormatter(logging.Formatter):
    def format(self, record):
        data = {"time": self.formatTime(record), "level": record.levelname, "logger": record.name,
                "request_id": REQUEST_ID.get(), "message": record.getMessage()}
        if record.exc_info:
            # Exceptions can contain provider response bodies/keys; log type and code location only.
            exc = record.exc_info[1]
            tb = record.exc_info[2]
            while tb and tb.tb_next: tb = tb.tb_next
            data["exception"] = type(exc).__name__
            if tb: data["location"] = f"{tb.tb_frame.f_code.co_filename}:{tb.tb_lineno}"
        data.update(getattr(record, 'fields', {}))
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    logging.captureWarnings(True)


class InstanceLock:
    """Only one gateway may own a data directory; OS releases lock on crash."""
    def __init__(self, root):
        import os

        root.mkdir(parents=True, exist_ok=True)
        self._lock_path = root / '.gateway.lock'
        self.file = self._lock_path.open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt

                self.file.seek(0)
                if self.file.read(1) == b'':
                    self.file.write(b'0')
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("此数据目录已有 Pulla 服务运行，拒绝启动第二个网关") from None

    def close(self):
        import os

        try:
            if os.name == 'nt':
                import msvcrt

                try:
                    self.file.seek(0)
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            self.file.close()


class RequestMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope.get('headers', []))
        supplied = headers.get(b'x-request-id', b'').decode('ascii', 'ignore')
        rid = supplied if re.fullmatch(r'[A-Za-z0-9_-]{8,80}', supplied) else uuid4().hex
        token = REQUEST_ID.set(rid)
        started = time.monotonic()
        status = 500
        sent = False
        async def traced(message):
            nonlocal status, sent
            if message['type'] == 'http.response.start':
                sent = True
                status = message['status']
                message['headers'] = [*message.get('headers', []), (b'x-request-id', rid.encode())]
            await send(message)
        try:
            await self.app(scope, receive, traced)
        except Exception as exc:
            logging.getLogger('pulla.http').error('request_failed', exc_info=True)
            if sent: raise
            from starlette.responses import JSONResponse
            from pulla.work.errors import Missing, Conflict
            from pulla.templates.access import Forbidden
            from pulla.auth import AuthError
            code = 401 if isinstance(exc, AuthError) else 403 if isinstance(exc, Forbidden) else 404 if isinstance(exc, Missing) else 409 if isinstance(exc, Conflict) else 400 if isinstance(exc, ValueError) else 500
            message = str(exc) if code in {401,403,404,409} else '请求内容无效' if code == 400 else '服务暂时出错，请凭请求编号联系管理员'
            response = JSONResponse({'error': message, 'request_id': rid}, status_code=code)
            await response(scope, receive, traced)
        finally:
            # Log route shape, never raw query strings, bodies or Authorization headers.
            route = scope.get('route')
            path = getattr(route, 'path', None) or '/api/*'
            logging.getLogger('pulla.http').info('http_request', extra={'fields': {'method':scope['method'], 'route':path,
                'status':status, 'ms':round((time.monotonic()-started)*1000)}})
            REQUEST_ID.reset(token)


def health(harness, *, deep=False, actor=None):
    from pulla.container.docker import manager_for, runtime_mode

    mode = runtime_mode(getattr(harness, '_environ', None))
    checks = {'runtime': mode}
    try:
        with harness.sessions.store.tx(write=False) as db:
            checks['database'] = 'ok' if db.execute('SELECT 1').fetchone()[0] == 1 else 'error'
    except Exception:
        checks['database'] = 'error'
    if mode == 'docker':
        manager = manager_for(harness.data_dir)
        ok, _ = manager.available()
        checks['docker'] = 'ok' if ok else 'unavailable'
        checks['image'] = 'ok' if ok and manager.image_present() else 'unavailable'
    from pulla.harness.factory import sdk_available, sdk_cli_available
    checks['sdk'] = 'ok' if sdk_available() else 'missing'
    if mode == 'local':
        from pulla.container.local_sandbox import sandbox_status
        checks['sandbox'] = sandbox_status()[0]
        checks['sdk_cli'] = 'ok' if sdk_cli_available() else 'missing'
    credential = harness.settings.credential(actor) if deep else None
    if deep:
        checks['model'] = 'configured_unprobed' if credential and credential.configured else 'unconfigured'
    if deep and credential and credential.configured:
        from pulla.settings.presets import probe
        result = probe(credential.base_url, credential.model, credential.api_key, timeout=8)
        checks['model'] = 'ok' if result['ok'] else 'unreachable'
    # A 0.2.12 upgrader polls this endpoint for gateway startup. Require the
    # execution environment only on the authenticated, end-to-end check.
    required = ('database', 'docker', 'image', 'sdk') if mode == 'docker' else ('database', 'sdk', 'sdk_cli')
    if deep and mode == 'local':
        required += ('sandbox',)
    ready = all(checks[k] == 'ok' for k in required)
    if deep and checks['model'] != 'ok':
        ready = False
    return {'status': 'ok' if ready else 'degraded', 'runtime': mode, 'checks': checks}, 200 if ready else 503
