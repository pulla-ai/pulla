"""One filesystem API for account and session file-manager entry points."""
from __future__ import annotations

import io
from functools import partial

from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from pulla.accounts.file_access import FileAccess
from pulla.container.files import ContainerFiles, ContainerFileError
from pulla.container.files_worker import UPLOAD_LIMIT
from pulla.container.docker import runtime_mode
from pulla.container.layout import ROOT, workspace_path, container_path


def filesystem_routes(app):
    def client(request):
        svc = ContainerFiles(app.data_dir, app._actor(request))
        if getattr(app, '_environ', None) is not None and hasattr(svc, '_environ'):
            svc._environ = app._environ
        return svc

    async def call(request, op, **args):
        return await run_in_threadpool(partial(client(request).call, op, **args))

    async def context(request):
        actor = app._actor(request)
        sid = request.query_params.get('session_id')
        current = app.sessions.store.get(actor, sid) if sid else None
        with app.sessions.store.tx(write=False) as db:
            sessions = [dict(row) for row in db.execute(
                'SELECT id,title,workspace,updated_at,builder_id FROM chat_session WHERE actor=? ORDER BY updated_at DESC', (actor,))]
        for s in sessions:
            s['path'] = container_path(app.data_dir, actor, s.pop('workspace')) or workspace_path(s['id'])
        session_path = (container_path(app.data_dir, actor, current['workspace']) or workspace_path(sid)) if current else None
        return JSONResponse({'mode': runtime_mode(getattr(app, '_environ', None)), 'root': ROOT, 'home': '/pulla/home', 'session_path': session_path,
                             'session_title': current.get('title') if current else None,
                             'sessions': sessions, 'max_upload': UPLOAD_LIMIT,
                             'shortcuts': [{'name': '全部文件', 'path': ROOT}, {'name': '个人文件', 'path': '/pulla/files'},
                                           {'name': '项目', 'path': '/pulla/projects'}, {'name': '下载', 'path': '/pulla/downloads'},
                                           {'name': '主目录', 'path': '/pulla/home'}]})

    async def listing(request):
        q = request.query_params
        return JSONResponse(await call(request, 'list', path=q.get('path') or ROOT, hidden=q.get('hidden') == '1',
                                       query=q.get('query', ''), offset=int(q.get('offset') or 0),
                                       sort=q.get('sort', 'name'), order=q.get('order', 'asc'), limit=int(q.get('limit') or 200)))

    async def preview(request):
        q = request.query_params
        return JSONResponse(await call(request, 'preview', path=q.get('path'), offset=int(q.get('offset') or 0),
                                       limit=int(q.get('limit') or 65536), sheet=int(q.get('sheet') or 0)))

    async def download(request):
        q = request.query_params
        result = await call(request, 'download', path=q.get('path'), paths=q.getlist('path'))
        file = result['local_path']
        headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
        if result.get('mime') in {'text/html', 'image/svg+xml'}:
            headers['Content-Security-Policy'] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
        return FileResponse(file, filename=result['name'], media_type=result.get('mime'),
                            content_disposition_type='inline' if q.get('inline') == '1' else 'attachment',
                            headers=headers,
                            background=BackgroundTask(file.unlink, missing_ok=True))

    async def upload(request):
        service = client(request)  # authenticate before parsing a potentially large body
        async with request.form(max_files=1, max_fields=8, max_part_size=65536) as form:
            file = form.get('file')
            if file is None or not hasattr(file, 'file'):
                raise ValueError('请选择文件')
            size = file.size
            if size is None or size > UPLOAD_LIMIT:
                return JSONResponse({'error': '单个文件最大支持 256 MB'}, status_code=413)
            result = await run_in_threadpool(partial(service.call, 'write', path=str(form.get('path') or ''),
                size=size, conflict=str(form.get('conflict') or ''), upload_stream=file.file))
        from pulla.sessions.file_context import record_container_upload
        record_container_upload(app.data_dir, app.sessions.store, service.actor, result['path'])
        return JSONResponse(result, status_code=201)

    async def operate(request):
        service = client(request)
        data = await request.json()
        op = data.pop('op', '')
        if op not in {'mkdir', 'write', 'copy', 'move', 'trash', 'restore', 'purge'}:
            raise ValueError('不支持的文件操作')
        if op == 'write':
            content = str(data.pop('text', '')).encode('utf-8')
            if len(content) > 1024 * 1024:
                raise ValueError('在线编辑支持 1 MB 以内的文本文件，大文件请上传')
            data['size'], data['upload_stream'] = len(content), io.BytesIO(content)
        # Only explicit operation fields can reach the worker.
        allowed = {'path', 'source', 'destination', 'conflict', 'etag', 'id', 'size', 'upload_stream'}
        result = await run_in_threadpool(partial(service.call, op, **{k: v for k, v in data.items() if k in allowed}))
        return JSONResponse(result)

    async def trash(request):
        return JSONResponse(await call(request, 'trash_list'))

    async def permissions(request):
        actor = app._actor(request)
        sid = request.path_params['session_id']
        app.sessions.store.get(actor, sid)
        app.sessions.store.session_allows(actor, sid)  # initializes the optional grant table
        if request.method == 'DELETE':
            data = await request.json()
            key = str(data.get('key') or '')
            if not key.startswith('file:'):
                raise ValueError('无效的目录授权')
            with app.sessions.store.tx() as db:
                db.execute('DELETE FROM session_allow WHERE actor=? AND session_id=? AND key=?', (actor, sid, key))
        elif request.method == 'POST':
            # An explicit user action in the session file manager, never a side
            # effect of browsing or opening a preview.
            data = await request.json()
            session = app.sessions.store.get(actor, sid)
            access = FileAccess(app.data_dir, actor, sid, session['workspace'], app.sessions.store)
            access.grant(data.get('path'), 'read', persistent=True)
        grants = []
        for key in sorted(app.sessions.store.session_allows(actor, sid)):
            if key.startswith('file:'):
                _, mode, scope = key.split(':', 2)
                grants.append({'key': key, 'path': scope, 'mode': mode})
        return JSONResponse({'grants': grants})

    def wrap(fn):
        async def run(request):
            try:
                return await fn(request)
            except ContainerFileError as exc:
                return JSONResponse({'error': str(exc)}, status_code=exc.status)
        return app._catch(run)

    return [Route('/api/filesystem/context', wrap(context)), Route('/api/filesystem/list', wrap(listing)),
            Route('/api/filesystem/preview', wrap(preview)), Route('/api/filesystem/download', wrap(download)),
            Route('/api/filesystem/upload', wrap(upload), methods=['POST']),
            Route('/api/filesystem/operation', wrap(operate), methods=['POST']), Route('/api/filesystem/trash', wrap(trash)),
            Route('/api/filesystem/permissions/{session_id}', wrap(permissions), methods=['GET', 'POST', 'DELETE'])]
