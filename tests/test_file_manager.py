"""Unified files: filesystem behavior, ownership, and persistent tool grants."""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

import pytest
from starlette.testclient import TestClient

from pulla.accounts.file_access import FileAccess
from pulla.accounts.paths import account_session_dir, account_shared_dir
from pulla.container import files_worker as worker, layout, file_guard
from pulla.sessions.store import SessionStore


def access_fixture(tmp_path):
    store = SessionStore(tmp_path / 'sessions.db')
    session = store.create('alice', title='文件', workspace=str(tmp_path))
    ws = account_session_dir(tmp_path, 'alice', session['id'], create=True)
    store.set_workspace('alice', session['id'], str(ws))
    external = account_shared_dir(tmp_path, 'alice', create=True)
    (external / '预算 #1.txt').write_text('outside')
    return FileAccess(tmp_path, 'alice', session['id'], ws, store), external


def test_grants_persist_are_session_scoped_and_can_be_revoked(tmp_path):
    access, _ = access_fixture(tmp_path)
    path = '/pulla/files/预算 #1.txt'
    assert access.permitted('local.txt', 'write')
    assert access.needs('Read', {'file_path': path}) == [(path, 'read')]
    key = access.grant(path, persistent=True)
    resumed = FileAccess(tmp_path, 'alice', access.session_id, access.workspace, SessionStore(access.store.path))
    assert resumed.permitted(path) and not resumed.permitted(path, 'write')
    assert not resumed.permitted('/pulla/files/another.txt')
    other = access.store.create('alice', title='另一会话', workspace=str(tmp_path))
    assert not FileAccess(tmp_path, 'alice', other['id'], tmp_path, access.store).permitted(path)
    with access.store.tx() as db:
        db.execute('DELETE FROM session_allow WHERE key=?', (key,))
    assert not resumed.permitted(path)
    resumed.grant('/pulla/files', 'write')
    assert resumed.permitted(path, 'write')
    assert not access.permitted(path)  # temporary approvals stay in their own turn


def test_native_and_shell_paths_resolve_links_and_quoted_names(tmp_path):
    access, external = access_fixture(tmp_path)
    (access.workspace / 'relative').symlink_to('../../shared')
    (access.workspace / 'absolute').symlink_to('/pulla/files')
    for alias in ('relative', 'absolute'):
        assert access.needs('Read', {'file_path': alias + '/预算 #1.txt'}) == [('/pulla/files/预算 #1.txt', 'read')]
    assert access.needs('Bash', {'command': 'cat "/pulla/files/预算 #1.txt"'}) == [('/pulla/files/预算 #1.txt', 'read')]
    assert access.needs('Write', {'file_path': '/pulla/files/new.txt'}) == [('/pulla/files', 'write')]
    assert access.needs('NotebookEdit', {'notebook_path': '/pulla/files/example.ipynb'}) == [('/pulla/files', 'write')]
    assert access.needs('Glob', {'path': '.', 'pattern': '/pulla/files/*.txt'}) == [('/pulla/files', 'read')]
    access.grant('/pulla/files', persistent=True)
    assert access.permitted('absolute/预算 #1.txt')
    for forbidden in ('/var/lib/pulla-runtime/claude/key', str(tmp_path / 'accounts/bob/sessions/a/file')):
        with pytest.raises(ValueError): access.grant(forbidden)
    (access.workspace / 'runtime').symlink_to('/pulla/.runtime')
    with pytest.raises(ValueError): access.permitted('runtime/claude/key')


def test_file_operations_conflicts_trash_restore_and_unicode(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'TRASH', tmp_path / '.trash')
    folder = tmp_path / '项目 #一'
    worker.run({'op': 'mkdir', 'path': str(folder)})
    file = folder / '说明 ?.md'
    first = worker.run({'op': 'write', 'path': str(file), 'size': 6}, io.BytesIO(b'hello!'))
    with pytest.raises(worker.FileError, match='同名'): worker.run({'op':'write','path':str(file),'size':1}, io.BytesIO(b'x'))
    assert file.read_text() == 'hello!'
    second = worker.run({'op':'write','path':str(file),'size':7,'etag':first['etag']}, io.BytesIO(b'changed'))
    with pytest.raises(worker.FileError, match='修改'): worker.run({'op':'write','path':str(file),'size':1,'etag':first['etag']}, io.BytesIO(b'x'))
    assert worker.preview(file, {})['text'] == 'changed'
    copy = worker.run({'op':'copy','source':str(file),'destination':str(tmp_path/file.name)})
    worker.run({'op':'move','source':copy['path'],'destination':str(tmp_path/'renamed.md')})
    item = worker.run({'op':'trash','path':str(folder)})
    assert not folder.exists() and worker.run({'op':'trash_list'})['items'] == [item]
    worker.run({'op':'restore','id':item['id']})
    assert file.read_text() == 'changed'
    assert worker.listing(tmp_path, {'query':'说明'})['files'][0]['name'] == file.name
    item = worker.run({'op':'trash','path':str(folder)})
    worker.run({'op':'purge','id':item['id']})
    assert worker.run({'op':'trash_list'})['items'] == []


def test_text_preview_pages_utf8_without_corruption(tmp_path):
    p = tmp_path / 'large.txt'; text = '你好🙂\n' * 700
    p.write_text(text)
    offset, result = 0, ''
    while True:
        page = worker.preview(p, {'limit':1024, 'offset':offset})
        result += page['text']
        if page['next_offset'] is None: break
        offset = page['next_offset']
    assert result == text


def test_api_owns_container_context_and_permissions(tmp_path, monkeypatch):
    from pulla.server.app import create_app
    from pulla.templates.access import Access
    import pulla.accounts.files_api as api
    calls = []
    class FakeFiles:
        def __init__(self, data_dir, actor): self.actor = actor
        def call(self, op, **args):
            calls.append((self.actor, op, args.get('path')))
            if op == 'write':
                data = args['upload_stream'].read()
                assert len(data) == args['size']
                return {'size':len(data), 'path':args['path']}
            return {'files':[]}
    monkeypatch.setattr(api, 'ContainerFiles', FakeFiles)
    app = create_app(tmp_path, access=Access(frozenset({'admin'})), environ={})
    clients = {}
    for who in ('alice','bob'):
        app.state.harness.accounts.set_password(who, 'test-only-password')
        client = TestClient(app)
        client.post('/api/auth/login', json={'name':who,'password':'test-only-password'})
        clients[who] = client
    alice, bob = clients['alice'], clients['bob']
    sid = alice.post('/api/sessions', json={'title':'Only Alice'}).json()['id']
    assert bob.get('/api/filesystem/context', params={'session_id':sid}).status_code == 404
    assert bob.get(f'/api/filesystem/permissions/{sid}').status_code == 404
    assert bob.post(f'/api/filesystem/permissions/{sid}', json={'path':'/pulla'}).status_code == 404
    assert alice.get('/api/filesystem/context', params={'session_id':sid}).json()['session_path'] == layout.workspace_path(sid)
    assert not bob.get('/api/filesystem/context').json()['sessions']
    path = '/pulla/files/预算 #?.txt'
    alice.get('/api/filesystem/list', params={'path':path})
    assert calls[-1] == ('alice', 'list', path)
    assert alice.get(f'/api/filesystem/permissions/{sid}').json()['grants'] == []
    assert alice.post(f'/api/filesystem/permissions/{sid}', json={'path':path}).status_code == 200
    grant = alice.get(f'/api/filesystem/permissions/{sid}').json()['grants'][0]
    assert alice.delete(f'/api/filesystem/permissions/{sid}', params={}).status_code == 400
    assert alice.request('DELETE', f'/api/filesystem/permissions/{sid}', json={'key':grant['key']}).json()['grants'] == []
    upload = alice.post('/api/filesystem/upload', data={'path':path}, files={'file':('large.txt', b'x' * (9*1024*1024))})
    assert upload.status_code == 201 and upload.json()['size'] == 9*1024*1024
    assert calls[-1][0] == 'alice'
    assert TestClient(app).get('/api/filesystem/list').status_code == 401


def test_sdk_hooks_ask_once_and_reapply_scope_after_revocation(tmp_path):
    from pulla.harness.runtime import TurnRequest, TurnController, ModelCredential
    from pulla.sdkhost.runtime import SdkRuntime
    from pulla.harness.runtime import PermissionDecision
    access, _ = access_fixture(tmp_path)
    prompts, outcomes = [], []
    class Client:
        def __init__(self, options): self.options = options
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt):
            hook = self.options.hooks['PreToolUse'][0].hooks[0]
            for _ in range(2):
                result = await hook({'tool_name':'Read','tool_input':{'file_path':'/pulla/files/预算 #1.txt'}})
                outcomes.append(result['hookSpecificOutput']['permissionDecision'])
            result = await hook({'tool_name':'Bash','tool_input':{'command':'cat "/pulla/files/预算 #1.txt"'}})
            updated = result['hookSpecificOutput']['updatedInput']
            result2 = await self.options.can_use_tool('Bash', updated, None)
            assert result2.updated_input['command'] == updated['command']  # no nested wrappers
            with access.store.tx() as db: db.execute('DELETE FROM session_allow')
            result = await hook({'tool_name':'Read','tool_input':{'file_path':'/pulla/files/预算 #1.txt'}})
            outcomes.append(result['hookSpecificOutput']['permissionDecision'])
        async def receive_response(self):
            yield {'type':'assistant','content':[{'type':'text','text':'ok'}]}
            yield {'type':'result','stop_reason':'end_turn'}
    def decide(rid, name, args):
        prompts.append((name,args))
        return PermissionDecision.ALLOW_SESSION if len(prompts) == 1 else PermissionDecision.DENY
    req = TurnRequest(session_id=access.session_id, actor='alice', text='test', workspace=access.workspace,
        profile='chat', system_prompt='', allow_fs=True, allow_bash=True, data_root=tmp_path, file_access=access)
    runtime = SdkRuntime(credential=ModelCredential(api_key='test'), client_factory=Client)
    runtime.container_envelope = True
    result = runtime.run(req, TurnController(emit=lambda _:None, decide=decide))
    assert result.get('status') != 'error', json.dumps(result, ensure_ascii=False)
    assert outcomes == ['allow','allow','deny']
    assert len(prompts) == 2 and all(name == 'RequestFileAccess' for name, _ in prompts)


@pytest.mark.skipif(os.environ.get('PULLA_REAL_FILES_TEST') != '1', reason='requires real Docker runner')
def test_real_container_io_and_kernel_file_boundary():
    from pulla.container.files import ContainerFiles, ContainerFileError
    from pulla.container.docker import ContainerManager, DockerConfig
    # Some Docker runtimes only share the checkout; host temp directories may not be shared.
    root = Path(__file__).resolve().parents[1] / 'var'; root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='files-e2e-', dir=root) as raw:
        data = Path(raw); mgr = ContainerManager(data, DockerConfig.from_env())
        actor = 'files-test'; name = mgr.container_name(actor)
        files = ContainerFiles(data, actor, manager=mgr)
        try:
            assert {'files','projects','downloads','sessions','home'} <= {f['name'] for f in files.call('list', path='/pulla')['files']}
            account_session_dir(data, actor, 'current', create=True)
            account_session_dir(data, actor, 'other', create=True)
            source = '/pulla/files/预算 #?.txt'
            body = b'outside\n' * (2*1024*1024)
            files.call('write',path=source,size=len(body),upload_stream=io.BytesIO(body))
            with pytest.raises(ContainerFileError): files.call('write',path=source,size=1,upload_stream=io.BytesIO(b'x'))
            download = files.call('download',paths=[source]); assert download['local_path'].read_bytes() == body; download['local_path'].unlink()
            files.call('mkdir',path='/pulla/projects/empty')
            download = files.call('download',paths=['/pulla/projects'])
            with zipfile.ZipFile(download['local_path']) as archive: assert 'projects/empty/' in archive.namelist()
            download['local_path'].unlink()
            item = files.call('trash',path=source); files.call('restore',id=item['id'])
            policy = {'cwd':'/pulla/sessions/current','read':[],'write':['/pulla/sessions/current']}
            def run(command):
                encoded = base64.urlsafe_b64encode(json.dumps(policy).encode()).decode()
                return subprocess.run(mgr._base()+['exec',name,'python3','-I','-c',Path(file_guard.__file__).read_text(),encoded,command],capture_output=True,text=True,timeout=20)
            assert run("python3 -c 'from pathlib import Path; Path(\"own.txt\").write_text(\"ok\")'").returncode == 0
            assert run("python3 -c 'from pathlib import Path; print(Path(\"/pulla\") .joinpath(\"files\", \"预算 #?.txt\").read_text())'").returncode != 0
            assert run('ln -s /pulla/files/预算* link; cat link').returncode != 0
            assert run('echo no > /pulla/sessions/other/no.txt').returncode != 0
            policy['read'] = [source]
            assert run('head -c 7 "/pulla/files/预算 #?.txt"').stdout == 'outside'
            assert run('echo no > "/pulla/files/预算 #?.txt"').returncode != 0
            policy['write'].append('/pulla/files')
            assert run('echo yes > /pulla/files/approved.txt').returncode == 0
            assert run('cat /var/lib/pulla-runtime/claude/*').returncode != 0
            assert run("python3 -c 'from openpyxl import Workbook; w=Workbook(); w.save(\"test.xlsx\")'").returncode == 0
            assert files.call('preview',path='/pulla/sessions/current/test.xlsx')['kind'] == 'table'
            (mgr.paths(actor)['claude'] / 'private.txt').write_text('runtime state')
            policy['write'] = ['/pulla']
            assert run('echo allowed > /pulla/root.txt').returncode == 0
            assert 'Permission denied' in run('cat /var/lib/pulla-runtime/claude/private.txt').stderr
            # The real Chrome REPL has the same grants, including computed fs
            # paths; it cannot be used as another way around shell approval.
            from pulla.browser.local import DockerBrowser
            browser = DockerBrowser(data, manager=mgr, headless=False)
            policy = {'read':[], 'write':['/pulla/sessions/current']}
            code = f'await require("fs/promises").readFile({json.dumps(source)}).then(v => v.length)'
            def browser_code(code):
                return browser.call('BrowserExecute', {'code':code, '_file_policy':policy},
                                    actor=actor, workspace=account_session_dir(data, actor, 'current'))
            try:
                result = browser_code('await page.goto("data:text/html,<h1>FILE_BROWSER_OK</h1>"); await page.locator("h1").innerText()')
                assert result.get('output', {}).get('text') == 'FILE_BROWSER_OK', result
                assert 'RequestFileAccess' in browser_code(code).get('error', '')
                policy['read'] = [source]
                assert browser_code(code)['output']['text'] == str(len(body))
                policy['read'] = []
                assert 'RequestFileAccess' in browser_code(code).get('error', '')
            finally:
                browser.shutdown()
        finally:
            mgr._docker('rm','-f',name,check=False)
