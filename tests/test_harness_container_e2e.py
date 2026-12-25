"""Real SDK tests with a deterministic local model. Docker/Chrome checks are opt-in.

PULLA_CONTAINER_E2E=1 uv run --extra server --extra harness --extra dev pytest tests/test_harness_container_e2e.py -v
Uses a unique directory under var (shared with Docker on macOS), never user data.
"""
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from pulla.accounts.paths import account_session_dir
from pulla.container.docker import manager_for
from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
from pulla.sdkhost.docker_runtime import DockerRuntime


@pytest.fixture
def environment(monkeypatch):
    if os.getenv('PULLA_CONTAINER_E2E') != '1':
        pytest.skip('requires built runner image and Docker')
    monkeypatch.setenv("PULLA_RUNNER_ALLOW_HOST_GATEWAY", "1")
    base = Path(__file__).resolve().parents[1] / 'var'
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='harness-e2e-', dir=base))
    manager = manager_for(root)
    try:
        yield root, manager, 'e2e'
    finally:
        manager.revoke_turns()
        manager._docker('rm', '-f', manager.container_name('e2e'), check=False)
        manager.shutdown()
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def model_endpoint(request):
    local = 'environment' not in request.fixturenames
    host = '127.0.0.1' if local else 'host.docker.internal'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            messages = body.get('messages', [])
            returned = any(part.get('type') == 'tool_result' for message in messages
                           for part in (message.get('content') or []) if isinstance(part, dict))
            command = ("python3 -c \"import os,signal; from pathlib import Path; "
                       "Path('hanging.pid').write_text(str(os.getpid())); signal.pause()\"") if 'harness cancellation' in json.dumps(messages) else (
                "python3 -c \"from pathlib import Path; p=Path('proof.txt'); "
                "p.write_text('container programming verified'); print(p.read_text())\"")
            if 'harness file access' in json.dumps(messages):
                command = ("python3 - <<'PY'\nfrom pathlib import Path\nimport sys\ntry:\n"
                           " data=Path('/pulla/files/outside.txt').read_text()\n"
                           " Path('approved.txt').write_text(data)\n print(data)\n"
                           "except OSError as exc: sys.exit(str(exc))\nPY")
            if local:
                command = "cat ../earlier/notes.txt > proof.txt"
            tool = None if returned else {'type': 'tool_use', 'id': 'toolu_' + uuid4().hex[:12],
                'name': 'mcp__pulla__Bash' if local else 'Bash', 'input': {'command': command, 'timeout': 150000}}
            if 'harness upload visibility' in json.dumps(messages):
                # Choose the file only from context delivered in the latest
                # user input, never from stale system prompts or prior turns.
                contexts = []
                for i, item in enumerate(messages):
                    parts = item.get('content') or []
                    text = parts if isinstance(parts, str) else '\n'.join(p.get('text','') for p in parts if isinstance(p,dict))
                    if item.get('role') == 'user' and '<current_session_files>' in text:
                        contexts.append((i, text.split('<current_session_files>\n')[1].split('\n</current_session_files>')[0]))
                index, context = contexts[-1] if contexts else (len(messages), '{}')
                files = json.loads(context.splitlines()[-1]).get('user_uploads') or []
                returned = any(p.get('type') == 'tool_result' for m in messages[index + 1:]
                               for p in (m.get('content') or []) if isinstance(p, dict))
                tool = None if not files or returned else {'type':'tool_use','id':'toolu_'+uuid4().hex[:12],
                    'name':'Read','input':{'file_path':files[0]['path'],'limit':3}}
            content = tool or {'type': 'text', 'text': 'Programming result verified.'}
            stop = 'tool_use' if tool else 'end_turn'
            message = {'id': 'msg_' + uuid4().hex, 'type': 'message', 'role': 'assistant',
                'model': body.get('model', 'test'), 'content': [content], 'stop_reason': stop,
                'stop_sequence': None, 'usage': {'input_tokens': 50, 'output_tokens': 20}}
            self.send_response(200)
            if not body.get('stream'):
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(message).encode())
                return
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()

            def event(kind, data):
                self.wfile.write(('event: ' + kind + '\ndata: ' + json.dumps({'type': kind, **data}) + '\n\n').encode())
                self.wfile.flush()

            event('message_start', {'message': {**message, 'content': [], 'stop_reason': None}})
            event('content_block_start', {'index': 0, 'content_block': {**content, 'input': {}} if tool else {'type': 'text', 'text': ''}})
            event('content_block_delta', {'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': json.dumps(tool['input'])}
                  if tool else {'type': 'text_delta', 'text': content['text']}})
            event('content_block_stop', {'index': 0})
            event('message_delta', {'delta': {'stop_reason': stop, 'stop_sequence': None}, 'usage': {'output_tokens': 20}})
            event('message_stop', {})

    server = ThreadingHTTPServer(('127.0.0.1' if local else '0.0.0.0', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://{host}:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def request(root, actor, sid, **kwargs):
    return TurnRequest(session_id=sid, turn_id=str(uuid4()), actor=actor, text='harness programming',
        workspace=account_session_dir(root, actor, sid, create=True), profile='chat', system_prompt='',
        data_root=root, config_root=root/'sdk-config', allow_bash=True, allow_fs=True, max_seconds=45, **kwargs)


@pytest.mark.skipif(os.name == "nt", reason="the fake model listens on host loopback, blocked by Windows AppContainer")
def test_local_sdk_full_auto_uses_account_files_without_prompt(tmp_path, model_endpoint):
    from pulla.sdkhost.runtime import SdkRuntime

    earlier = account_session_dir(tmp_path, 'alice', 'earlier', create=True)
    (earlier / 'notes.txt').write_text('same account')
    runtime = SdkRuntime(credential=ModelCredential(api_key='synthetic-test-key', base_url=model_endpoint, model='test'))
    turn = request(tmp_path, 'alice', 'current', permission_level='full_auto')
    events, prompts = [], []
    result = runtime.run(turn, TurnController(emit=events.append, decide=lambda *args: prompts.append(args)))
    assert not prompts and all(event.type != 'permission' for event in events)
    assert result['status'] == 'done', result
    assert (turn.workspace / 'proof.txt').read_text() == 'same account'


def test_real_sdk_programming_resume_and_stop(environment, model_endpoint):
    root, manager, actor = environment
    runtime = DockerRuntime(credential=ModelCredential(api_key='synthetic-test-key', base_url=model_endpoint, model='test'), manager=manager)
    first = request(root, actor, 's1')
    events = []
    controller = TurnController(emit=events.append, decide=lambda *_: 'allow_session')
    result = runtime.run(first, controller)
    assert result['status'] == 'done', result
    assert (first.workspace/'proof.txt').read_text() == 'container programming verified'
    assert result.get('sdk_session_id') and len(result['tool_trace']) == 1
    # Image upgrades recreate the container while keeping account mounts. A
    # successful same-process resume would not verify this boundary.
    manager._docker('rm', '-f', manager.container_name(actor))
    resumed = request(root, actor, 's1', sdk_session_id=result['sdk_session_id'])
    resumed.text = 'Confirm the previous result.'
    followup = runtime.run(resumed, controller)
    assert followup['status'] == 'done' and followup['sdk_session_id'] == result['sdk_session_id'], followup

    stopped = threading.Event()
    cancel = request(root, actor, 's2')
    cancel.text = 'harness cancellation'
    answer = {}
    thread = threading.Thread(target=lambda: answer.update(runtime.run(cancel,
        TurnController(emit=events.append, should_stop=stopped.is_set, decide=lambda *_: 'allow'))))
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if (cancel.workspace/'hanging.pid').exists():
                break
            time.sleep(0.1)
        else:
            pytest.fail('SDK never started the long Bash tool')
        started = time.monotonic()
        stopped.set()
        runtime.interrupt(cancel.session_id)
        thread.join(timeout=2)
        assert not thread.is_alive() and answer.get('status') == 'stopped', answer
        assert time.monotonic() - started < 2
        pid = (cancel.workspace/'hanging.pid').read_text()
        assert manager._docker('exec', manager.container_name(actor), 'test', '-d', f'/proc/{pid}', check=False).returncode == 1
    finally:
        stopped.set()
        runtime.interrupt(cancel.session_id)
        thread.join(timeout=5)



def test_real_sdk_reads_uploaded_jsonl_after_resume(environment, model_endpoint):
    from starlette.testclient import TestClient
    from pulla.server.app import create_app
    from pulla.templates.access import Access
    from pulla.harness.bindings import chat_request

    root, manager, actor = environment
    app = create_app(root, access=Access(frozenset({actor})), environ={}, include_issue_triage=False)
    harness = app.state.harness
    harness.accounts.set_password(actor, 'test-only-password')
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'name':actor,'password':'test-only-password'}).status_code == 200
    sid = client.post('/api/sessions', json={'title':'Upload proof'}).json()['id']
    credential = ModelCredential(api_key='synthetic-test-key', base_url=model_endpoint, model='test')
    runtime = DockerRuntime(credential=credential, manager=manager)
    def current(text, resume=None):
        return chat_request(session_id=sid, actor=actor, text=text,
            workspace=harness.sessions.workspace(actor,sid), skills=harness.skills,
            frozen_mcp={'services':[],'tools':[],'degraded':[]}, mcp_service=harness.mcp,
            runtime_name='docker', credential=credential, sdk_session_id=resume,
            data_root=root, config_root=root/'sdk-config', session_store=harness.sessions.store)
    controller = TurnController(emit=lambda _:None, decide=lambda *_: pytest.fail('Session upload must not ask for outside-file approval'))
    first = runtime.run(current('harness upload visibility'),controller)
    assert first['status'] == 'done' and not first['tool_trace'], first
    uploaded = client.post(f'/api/sessions/{sid}/files', files={'file':('agent-upload.jsonl',b'{"proof":"UPLOAD_BYTES_VERIFIED"}\n')})
    assert uploaded.status_code == 201, uploaded.text
    second = runtime.run(current('我已经上传了',first['sdk_session_id']), controller)
    assert second['status'] == 'done', second
    assert second['sdk_session_id'] == first['sdk_session_id']
    assert any(t['name'] == 'Read' and t['ok'] and 'UPLOAD_BYTES_VERIFIED' in t.get('output','')
               for t in second['tool_trace']), second
    uploaded = client.post('/api/filesystem/upload', data={'path':f'/pulla/sessions/{sid}/nested/user-log.jsonl'},
        files={'file':('user-log.jsonl',b'{"proof":"FILE_MANAGER_UPLOAD_VERIFIED"}\n')})
    assert uploaded.status_code == 201, uploaded.text
    third = runtime.run(current('刚才从文件面板又传了一份',second['sdk_session_id']), controller)
    assert third['status'] == 'done', third
    assert any(t['name'] == 'Read' and t['ok'] and 'FILE_MANAGER_UPLOAD_VERIFIED' in t.get('output','')
               for t in third['tool_trace']), third


def test_real_sdk_uses_account_files_without_prompt(environment, model_endpoint):
    from pulla.accounts.file_access import FileAccess
    from pulla.accounts.paths import account_shared_dir
    from pulla.sessions.store import SessionStore
    from pulla.harness.runtime import PermissionDecision
    from pulla.container.files import ContainerFiles
    root, manager, actor = environment
    store = SessionStore(root / 'sessions.db')
    def new_session():
        sid = store.create(actor, title='File access', workspace=str(root))['id']
        workspace = account_session_dir(root, actor, sid, create=True)
        store.set_workspace(actor, sid, str(workspace))
        return sid, workspace
    sid, workspace = new_session()
    account_shared_dir(root, actor, create=True).joinpath('outside.txt').write_text('AUTHORIZED_FILE_CONTENT')
    runtime = DockerRuntime(credential=ModelCredential(api_key='synthetic-test-key', base_url=model_endpoint, model='test'), manager=manager)
    decisions = []
    def run(choice):
        current = request(root, actor, sid, file_access=FileAccess(root, actor, sid, workspace, docker=True))
        current.text = 'harness file access'
        def decide(rid, name, args):
            decisions.append((name, args))
            return choice
        result = runtime.run(current, TurnController(emit=lambda _:None, decide=decide))
        assert result['status'] == 'done', result
        for step in result['tool_trace']:
            assert 'Landlock' not in json.dumps(step.get('arguments', {}))
        return result
    for _ in range(2):
        run(PermissionDecision.DENY)
        assert (workspace / 'approved.txt').read_text() == 'AUTHORIZED_FILE_CONTENT'
        assert not decisions
        ContainerFiles(root, actor, manager=manager).call('trash', path=f'/pulla/sessions/{sid}/approved.txt')


def test_real_chrome_recovery_allows_agent_to_resume_human_control(environment):
    from pulla.browser.local import DockerBrowser
    root, _, actor = environment
    browser = DockerBrowser(root)
    ws = account_session_dir(root, actor, 'browser', create=True)
    try:
        bound = browser.for_session(actor=actor, workspace=ws)
        assert bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})['state']['started']
        answer = bound.call('BrowserExecute', {'code': "await page.setContent('<button onclick=\"this.textContent=42\">test</button>'); await page.getByRole('button').click(); await page.getByRole('button').textContent()"})
        assert answer['output']['text'] == '42'
        assert browser.view(actor, 'takeover')['control'] == 'human'
        browser.shutdown()
        browser = DockerBrowser(root)
        bound = browser.for_session(actor=actor, workspace=ws)
        # Read-only observation restores the human state without claiming it.
        assert bound.call('Browser', {'action': 'observe'})['state']['control'] == 'human'
        # A requested action automatically resumes; no UI release is required.
        assert bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})['state']['control'] == 'agent'
        started = time.monotonic()
        assert bound.call('Browser', {'action': 'handoff', 'params': {'reason': 'test login'}})['control'] == 'human'
        assert time.monotonic() - started < 2
        assert bound.call('Browser', {'action': 'read'})['state']['control'] == 'human'
        assert bound.call('BrowserExecute', {'code': "await page.setContent('<h1>resumed</h1>'); await page.locator('h1').textContent()"})['output']['text'] == 'resumed'
    finally:
        browser.shutdown()


def test_real_chrome_navigation_timeout_keeps_browser_usable(environment):
    from pulla.browser.local import DockerBrowser
    from pulla.sdkhost.tools import _as_result

    root, _, actor = environment
    browser = DockerBrowser(root)
    try:
        bound = browser.for_session(actor=actor, workspace=account_session_dir(root, actor, 'timeout', create=True))
        opened = bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})
        launch = opened['state']['launch']['cdpUrl']
        configured = bound.call('BrowserExecute', {'code': """
            page.context().setDefaultNavigationTimeout(500);
            await page.route('http://pulla-hang.test/**', () => new Promise(() => {}));
            'ready'
        """})
        assert configured['output']['text'] == 'ready'
        started = time.monotonic()
        failed = bound.call('Browser', {'action': 'open', 'params': {'url': 'http://pulla-hang.test/'}, 'timeout_s': 8})
        assert 'Timeout' in failed['error']
        assert time.monotonic() - started < 4
        assert _as_result(failed)['is_error'] is True
        assert failed['state']['started'] is True
        status = bound.call('Browser', {'action': 'status', 'timeout_s': 2})
        assert status['started'] and status['launch']['cdpUrl'] == launch
        recovered = bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}, 'timeout_s': 8})
        assert recovered['url'] == 'about:blank'
        assert recovered['state']['launch']['cdpUrl'] == launch
        assert bound.call('BrowserExecute', {'code': "await page.setContent('<h1>recovered</h1>'); await page.locator('h1').textContent()"})['output']['text'] == 'recovered'
    finally:
        browser.shutdown()


def test_real_chrome_hung_evaluation_closes_only_affected_tab(environment):
    from pulla.browser.local import DockerBrowser
    root, _, actor = environment
    browser = DockerBrowser(root)
    try:
        bound = browser.for_session(actor=actor, workspace=account_session_dir(root, actor, 'evaluation', create=True))
        first = bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})
        launch = first['state']['launch']['cdpUrl']
        started = time.monotonic()
        result = bound.call('BrowserExecute', {'code': 'await page.evaluate(() => new Promise(() => {}))', 'timeout_s': 25})
        assert '已关闭该标签页' in result['error']
        assert time.monotonic() - started < 22
        assert bound.call('Browser', {'action': 'status'})['started'] is True
        again = bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})
        assert again['state']['launch']['cdpUrl'] == launch
        assert bound.call('BrowserExecute', {'code': "await page.setContent('<h1>alive</h1>'); await page.locator('h1').textContent()"})['output']['text'] == 'alive'
    finally:
        browser.shutdown()


def test_real_stdio_is_containerized_and_revocable(environment):
    from pulla.mcp.client import default_open
    root, manager, actor = environment
    code = """import json, sys, os
for line in sys.stdin:
 m=json.loads(line)
 if 'id' not in m: continue
 result=({'protocolVersion':'2024-11-05','capabilities':{},'serverInfo':{'name':'test','version':'1'}} if m['method']=='initialize'
         else {'tools':[]} if m['method']=='tools/list' else {'content':[{'type':'text','text':str(os.path.exists('/.dockerenv'))}]})
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)
"""
    connection = default_open({'transport': 'stdio', '_data_dir': str(root), '_actor': actor,
                               'config': {'command': 'python3', 'args': ['-u', '-c', code]}}, {})
    try:
        assert connection.list_tools() == []
        assert connection.call('where')['content'][0]['text'] == 'True'
        started = time.monotonic()
        connection.lease.close()
        assert connection.process.wait(timeout=2) != 0
        assert time.monotonic() - started < 2
    finally:
        connection.close()


def test_real_chrome_large_feed_keeps_browser_and_harness_responsive(environment):
    """Accumulate image cards, scroll, then observe and issue a fresh command."""
    from pulla.browser.local import DockerBrowser
    root, _, actor = environment
    browser = DockerBrowser(root)
    try:
        bound = browser.for_session(actor=actor, workspace=account_session_dir(root, actor, 'feed', create=True))
        opened = bound.call('Browser', {'action': 'open', 'params': {'url': 'about:blank'}})
        launch = opened['state']['launch']['cdpUrl']
        code = r'''
await page.setContent('<style>article{display:inline-block;width:200px;height:180px}img{width:180px;height:140px}</style><main></main>');
var rounds = [];
for (var n = 0; n < 8; n++) {
  var begin = Date.now();
  await page.evaluate((n) => {
    const root = document.querySelector('main'), batch = document.createDocumentFragment();
    for (let i=0;i<250;i++) {
      const card = document.createElement('article');
      card.innerHTML = '<img src="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' width=\'180\' height=\'140\'%3E%3Crect width=\'180\' height=\'140\' fill=\'orange\'/%3E%3C/svg%3E"><a href="#card'+(n*250+i)+'">Card '+(n*250+i)+'</a>';
      batch.append(card);
    }
    root.append(batch); window.scrollTo(0,document.body.scrollHeight);
  }, n);
  rounds.push(Date.now()-begin);
}
JSON.stringify({rounds, cards:await page.locator('article').count()})
'''
        answer = bound.call('BrowserExecute', {'code': code, 'timeout_s': 45})
        assert 'error' not in answer, answer
        metrics = json.loads(answer['output']['text'])
        assert metrics['cards'] == 2000
        assert max(metrics['rounds']) < 5000
        before = time.monotonic()
        observation = bound.call('Browser', {'action': 'observe', 'params': {'scope': 'article:last-child'}, 'timeout_s': 10})
        assert 'Card 1999' in observation['text']
        assert time.monotonic() - before < 5
        assert observation['state']['launch']['cdpUrl'] == launch
        assert bound.call('BrowserExecute', {'code': "await page.evaluate(() => document.title = 'still responsive')"})['state']['started']
        print('feed metrics:', metrics)
    finally:
        browser.shutdown()
