"""Account files, ownership and runtime isolation."""
import base64
import io
import json
import os
from pathlib import Path
import socket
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
    return FileAccess(tmp_path, 'alice', session['id'], ws, docker=True), external


@pytest.mark.parametrize("docker", [False, True])
def test_account_scope_blocks_escapes_and_accepts_quoted_names(tmp_path, docker):
    original, library = access_fixture(tmp_path)
    ws = original.workspace
    access = FileAccess(tmp_path, 'alice', ws.name, ws, docker=docker)
    path = '/pulla/files/预算 #1.txt'
    assert access.resolve(path) == (path if docker else str(library / '预算 #1.txt'))
    other = account_session_dir(tmp_path, 'bob', 'other', create=True)
    (ws / 'link').symlink_to(other)
    for key in ('link/private', str(other), '/etc/passwd', '/pulla/../outside', '/pulla/.trash'):
        with pytest.raises(ValueError):
            access.resolve(key)
    with pytest.raises(ValueError):
        FileAccess(tmp_path, 'alice', 'bad', other, docker=docker)


def test_local_shell_uses_real_account_boundary(tmp_path, monkeypatch):
    import sys
    from pulla.container.local_sandbox import run_shell
    from pulla.container.env import AccountEnv
    if sys.platform not in {'darwin', 'linux'}:
        pytest.skip('requires macOS sandbox-exec or Linux bubblewrap')
    ws = account_session_dir(tmp_path, 'alice', 'a', create=True)
    sibling = account_session_dir(tmp_path, 'alice', 'b', create=True)
    other = account_session_dir(tmp_path, 'bob', 'c', create=True)
    (other / 'secret').write_text('FOREIGN')
    (sibling / 'report').write_text('OWN')
    (tmp_path / 'service').write_text('HOST')
    (ws / 'link').symlink_to(other / 'secret')
    monkeypatch.setenv('PULLA_TEST_SECRET', 'PRIVATE')
    AccountEnv(tmp_path).put("alice", "ERP_TOKEN", "alice-test")
    access = FileAccess(tmp_path, 'alice', 'a', ws)
    result = run_shell(access, {"command": f"""
        cat ../b/report
        echo "$ERP_TOKEN" > ../b/copy
        test -z "$PULLA_TEST_SECRET" || exit 1
        cat link 2>/dev/null && exit 2
        cat '{tmp_path}/service' 2>/dev/null && exit 3
        echo X > '{other}/new' 2>/dev/null && exit 4
        python3 -c 'import pathlib; print(pathlib.Path("../b/copy").read_text())'
    """})
    assert result['exit_code'] == 0, result
    assert 'OWN' in result['output'] and 'alice-test' in result['output']
    assert not (other / 'new').exists()


def test_networked_shell_has_tls_and_only_account_variables(tmp_path, monkeypatch):
    from pulla.container.env import AccountEnv
    from pulla.container.local_sandbox import run_shell

    if os.name == 'nt':
        pytest.skip('requires macOS sandbox-exec or Linux bubblewrap')
    monkeypatch.setenv("HTTPS_PROXY", "http://server-only.invalid")
    AccountEnv(tmp_path).put("alice", "DEMO_REGION", "east")
    AccountEnv(tmp_path).put("bob", "DEMO_REGION", "west")
    ws = account_session_dir(tmp_path, "alice", "a", create=True)
    access = FileAccess(tmp_path, "alice", "a", ws)
    # Exercise the real OS sandbox without depending on a public test service.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        result = run_shell(access, {"command": f"""python3 - <<'PY'
import os, socket, ssl
assert ssl.create_default_context().get_ca_certs()
assert os.environ["DEMO_REGION"] == "east" and "server-only" not in os.environ.get("HTTPS_PROXY", "")
try:
    socket.create_connection(("127.0.0.1", {port}), timeout=2)
except OSError:
    pass
else:
    raise AssertionError("direct access to host")
import urllib.request
try:
    urllib.request.urlopen("http://127.0.0.1:{port}/", timeout=2)
except OSError:
    pass
else:
    raise AssertionError("proxy access to host")
PY"""})
        assert result["exit_code"] == 0, result
        listener.settimeout(0.1)
        with pytest.raises(TimeoutError):
            listener.accept()


def test_missing_local_sandbox_fails_closed(tmp_path, monkeypatch):
    from pulla.container import local_sandbox
    monkeypatch.setattr(local_sandbox.sys, "platform", "unsupported")
    with pytest.raises(RuntimeError, match="沙箱"):
        local_sandbox.sandbox_command(["/bin/true"], writable=[tmp_path])


def test_file_operations_conflicts_trash_restore_and_unicode(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'ROOT', tmp_path)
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
    assert alice.get(f'/api/filesystem/permissions/{sid}').status_code == 404
    assert alice.post(f'/api/filesystem/permissions/{sid}', json={'path':path}).status_code == 404
    upload = alice.post('/api/filesystem/upload', data={'path':path}, files={'file':('large.txt', b'x' * (9*1024*1024))})
    assert upload.status_code == 201 and upload.json()['size'] == 9*1024*1024
    assert calls[-1][0] == 'alice'
    assert TestClient(app).get('/api/filesystem/list').status_code == 401


def test_sdk_hooks_never_ask_to_cross_account_boundary(tmp_path):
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
            result = await hook({'tool_name':'Read','tool_input':{'file_path':str(tmp_path / 'service.db')}})
            outcomes.append(result['hookSpecificOutput']['permissionDecision'])
        async def receive_response(self):
            yield {'type':'assistant','content':[{'type':'text','text':'ok'}]}
            yield {'type':'result','stop_reason':'end_turn'}
    def decide(rid, name, args):
        prompts.append((name,args))
        return PermissionDecision.ALLOW_SESSION if len(prompts) == 1 else PermissionDecision.DENY
    req = TurnRequest(session_id=access.workspace.name, permission_level="full_auto", actor='alice', text='test', workspace=access.workspace,
        profile='chat', system_prompt='', allow_fs=True, allow_bash=True, data_root=tmp_path, file_access=access)
    runtime = SdkRuntime(credential=ModelCredential(api_key='test'), client_factory=Client)
    runtime.container_envelope = True
    result = runtime.run(req, TurnController(emit=lambda _:None, decide=decide))
    assert result.get('status') != 'error', json.dumps(result, ensure_ascii=False)
    assert outcomes == ['allow','allow','deny']
    assert prompts == []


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
            # The server derives the account roots even if a tool supplies a forged policy.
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
                assert browser_code(code)['output']['text'] == str(len(body))
                policy['read'] = ['/']
                assert browser_code('await require("fs/promises").readFile("/etc/passwd")').get('error')
            finally:
                browser.shutdown()
        finally:
            mgr._docker('rm','-f',name,check=False)
