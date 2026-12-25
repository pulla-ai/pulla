"""Uploads remain user materials after resume, regardless of file name/type."""
import json

import pytest
from starlette.testclient import TestClient

from pulla.container import layout, files_worker
from pulla.harness.bindings import chat_request
from pulla.harness.runtime import ModelCredential, TurnController
from pulla.sdkhost.runtime import SdkRuntime
from pulla.server.app import create_app
from pulla.sessions.file_context import workspace_context
from pulla.templates.access import Access
from pulla.work.errors import Missing


@pytest.fixture
def files_app(tmp_path, monkeypatch):
    import pulla.accounts.files_api as api

    monkeypatch.setattr(files_worker, 'ROOT', tmp_path)
    class Files:
        def __init__(self, root, actor): self.root, self.actor = root, actor
        def call(self, op, **args):
            args['path'] = str(layout.host_path(self.root, self.actor, args['path']))
            stream = args.pop('upload_stream', None)
            result = files_worker.run(dict(args, op=op), stream)
            result['path'] = layout.container_path(self.root, self.actor, result['path'])
            return result

    monkeypatch.setattr(api, 'ContainerFiles', Files)
    app = create_app(tmp_path, access=Access(frozenset({'alice'})), include_issue_triage=False, environ={})
    app.state.harness.accounts.set_password('alice', 'test-only-password')
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'name':'alice','password':'test-only-password'}).status_code == 200
    sid = client.post('/api/sessions', json={'title':'上传日志'}).json()['id']
    return app.state.harness, client, sid


def snapshot(text):
    return json.loads(text.splitlines()[-1])


def test_both_upload_entries_mark_actual_session_and_filter_deleted_or_outside_files(files_app, tmp_path):
    app, client, sid = files_app
    ws = app.sessions.workspace('alice', sid)
    store = app.sessions.store
    assert client.post(f'/api/sessions/{sid}/files', files={'file':('agent-export.jsonl',b'{"uploaded":true}\n')}).status_code == 201
    inside = layout.workspace_path(sid) + '/nested/report.txt'
    assert client.post('/api/filesystem/upload', data={'path':inside}, files={'file':('report.txt',b'new')}).status_code == 201
    # The human can also upload outside this conversation, without granting or
    # advertising those files to its Agent.
    assert client.post('/api/filesystem/upload', data={'path':'/pulla/files/private.txt'}, files={'file':('private.txt',b'private')}).status_code == 201
    data = snapshot(workspace_context(ws, store=store, actor='alice', session_id=sid))
    assert {f['path'] for f in data['user_uploads']} == {'agent-export.jsonl','nested/report.txt'}
    assert all(f['size'] > 0 for f in data['user_uploads'])
    assert 'private.txt' not in str(data)
    (ws.root/'alias').symlink_to(tmp_path/'accounts/alice/shared')
    assert 'private.txt' not in workspace_context(ws, store=store, actor='alice', session_id=sid)
    (ws.root/'agent-export.jsonl').unlink()
    data = snapshot(workspace_context(ws, store=store, actor='alice', session_id=sid))
    assert [f['path'] for f in data['user_uploads']] == ['nested/report.txt']
    with pytest.raises(Missing):
        store.uploaded_files('bob', sid)


def test_sdk_resume_queries_include_fresh_uploaded_file_metadata(files_app):
    app, client, sid = files_app
    queries = []

    class Client:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt):
            async for item in prompt:
                queries.append(item['message']['content'])
        async def receive_response(self):
            yield {'type':'result','session_id':'resumed-sdk-session','result':'ok','is_error':False}

    request = chat_request(session_id=sid, actor='alice', text='看看文件',
        workspace=app.sessions.workspace('alice',sid), skills=app.skills,
        frozen_mcp={'services':[],'tools':[],'degraded':[]}, mcp_service=app.mcp,
        runtime_name='docker', data_root=app.data_dir, session_store=app.sessions.store)
    runtime = SdkRuntime(credential=ModelCredential(api_key='test'), client_factory=Client)
    controller = TurnController(emit=lambda _:None)
    assert runtime.run(request,controller)['status'] == 'done'
    assert 'agent-export.jsonl' not in queries[-1]
    assert client.post(f'/api/sessions/{sid}/files', files={'file':('agent-export.jsonl',b'uploaded content')}).status_code == 201
    request.sdk_session_id = 'resumed-sdk-session'
    request.text = '我已经上传了'
    assert runtime.run(request,controller)['status'] == 'done'
    context = queries[-1].split('<current_session_files>\n')[1].split('\n</current_session_files>')[0]
    assert snapshot(context)['user_uploads'][0]['path'] == 'agent-export.jsonl'
    assert 'uploaded content' not in queries[-1]  # content still requires an actual Read
    progress = request.workspace / '.pulla/progress.md'
    progress.write_text('progress')
    request.text = '/compact'
    runtime.run(request, controller)
    assert queries[-1] == '/compact'
