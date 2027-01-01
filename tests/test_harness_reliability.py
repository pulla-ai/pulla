"""Fault injection and account-boundary regressions for the mandatory container harness."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest
from starlette.testclient import TestClient

from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work.errors import Missing, Conflict


def app_clients(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({'admin'})), environ={})
    for actor in ('admin', 'alice', 'bob'):
        app.state.harness.accounts.set_password(actor, 'test-only-password')
    clients = {}
    for actor in ('admin', 'alice', 'bob'):
        login = TestClient(app).post('/api/auth/login', json={'name':actor,'password':'test-only-password'})
        assert login.status_code == 200
        clients[actor] = TestClient(app, headers={'Authorization': 'Bearer ' + login.json()['token']})
    return app, clients


def req(tmp_path, **kw):
    return TurnRequest(session_id='isolated-test', actor='alice', text='hello', workspace=tmp_path,
                       profile='chat', system_prompt='', **kw)


def test_context_meter_keeps_current_window_separate_from_billing(tmp_path):
    app, clients = app_clients(tmp_path)
    sid = clients['alice'].post('/api/sessions', json={'title': 'meter'}).json()['id']
    service = app.state.harness.sessions
    service.record_context('alice', sid, {'context_tokens': 54626, 'context_limit': 1000000, 'turn_input_tokens': 12000, 'turn_output_tokens': 400}, model_name='deepseek-v4.1-flash')
    mid = clients['alice'].get(f'/api/sessions/{sid}').json()['usage']
    assert mid['turn_input_tokens'] == 12000 and mid['turn_output_tokens'] == 400
    service.record_usage('alice', sid, {'input_tokens': 219837, 'cache_read_input_tokens': 180000, 'output_tokens': 800, 'context_tokens': 54626, 'context_limit': 1000000}, model_name='deepseek-v4.1-flash')
    usage = clients['alice'].get(f'/api/sessions/{sid}').json()['usage']
    assert usage['context_tokens'] == 54626 and usage['ratio'] == 0.0546
    assert usage['input_tokens'] == 219837 and usage['cache_tokens'] == 180000
    assert usage['turn_input_tokens'] == 0 and usage['turn_output_tokens'] == 0
    # A brand-new session using the same model inherits the verified 1M window during turn 1
    # even before ResultMessage arrives (no 5x inflation from the 200k fallback).
    sid2 = clients['alice'].post('/api/sessions', json={'title': 'meter-2'}).json()['id']
    service._model_context_limits.clear()  # verify DB lookup across restarts too
    ctx2 = service.record_context('alice', sid2, {'context_tokens': 48829, 'turn_input_tokens': 8400, 'turn_output_tokens': 920}, model_name='deepseek-v4.1-flash')
    assert ctx2['context_limit'] == 1000000 and ctx2['ratio'] == 0.0488
    assert ctx2['turn_input_tokens'] == 8400 and ctx2['turn_output_tokens'] == 920
    # Old aggregate-only records must not be displayed as measured occupancy.
    service.store.set_usage('alice', sid, {'context_tokens': 219837, 'ratio': .2198})
    old = clients['alice'].get(f'/api/sessions/{sid}').json()['usage']
    assert old['context_tokens'] is None and old['ratio'] is None


def test_production_factory_never_falls_back(monkeypatch):
    import pulla.harness.factory as factory
    monkeypatch.setattr(factory, 'sdk_available', lambda: False)
    with pytest.raises(RuntimeError, match='SDK'):
        factory.build_runtime()
    with pytest.raises(RuntimeError):
        factory.build_runtime(model=object())
    from pulla.mcp.client import default_open, McpError
    with pytest.raises(McpError, match='拒绝在宿主'):
        default_open({'transport':'stdio','config':{'command':'python3'}}, {})


def test_real_login_session_files_events_and_permissions_are_private(tmp_path):
    app, clients = app_clients(tmp_path)
    alice, bob, admin = (clients[x] for x in ('alice','bob','admin'))
    sid = alice.post('/api/sessions', json={'title':'alice confidential'}).json()['id']
    assert bob.get('/api/sessions').json()['sessions'] == []
    assert admin.get(f'/api/sessions/{sid}').status_code == 404
    assert bob.get(f'/api/sessions/{sid}').status_code == 404
    store = app.state.harness.sessions.store
    store.record_turn('alice', sid, 'turn-alice')
    store.append_event('turn-alice', 'text_delta', {'text':'private'})
    store.finish_turn('turn-alice','done',{})
    url = f'/api/sessions/{sid}/turns/turn-alice/events?stream=1'
    assert bob.get(url).status_code == 404
    assert admin.get(url).status_code == 404
    assert bob.post(f'/api/sessions/{sid}/files', files={'file':('x.txt',b'injection')}).status_code == 404
    other = bob.post('/api/sessions', json={}).json()['id']
    service = app.state.harness.sessions
    event = threading.Event()
    service._permission_events['alice-perm'] = event
    service._permission_meta['alice-perm'] = {'session_id':sid, 'tool':'Bash'}
    with pytest.raises(Missing):
        service.resolve_permission('bob',other,'alice-perm','allow')
    assert not event.is_set()
    service.resolve_permission('alice',sid,'alice-perm','allow_session')
    assert event.is_set()
    with pytest.raises(Missing):
        service.resolve_permission('alice',sid,'alice-perm','allow_session')


def test_interrupt_only_own_turn_and_pending_confirmations(tmp_path):
    app, clients = app_clients(tmp_path)
    service = app.state.harness.sessions
    ids = {who:clients[who].post('/api/sessions',json={}).json()['id'] for who in ('alice','bob')}
    events = {}
    for who,sid in ids.items():
        service.store.record_turn(who,sid,who)
        service._running[sid] = who
        events[who] = threading.Event()
        service._permission_events[who] = events[who]
        service._permission_meta[who] = {'session_id':sid,'turn_id':who}
    with pytest.raises(Conflict):
        service.interrupt('alice',ids['alice'],'stale-turn')
    service.interrupt('alice',ids['alice'],'alice')
    assert events['alice'].is_set() and not events['bob'].is_set()
    assert 'bob' not in service._stops


def test_session_allow_survives_new_store_but_not_another_session(tmp_path):
    from pulla.sessions.store import SessionStore
    store = SessionStore(tmp_path/'test.db')
    a = store.create('alice', title='a', workspace=str(tmp_path))['id']
    b = store.create('alice', title='b', workspace=str(tmp_path))['id']
    store.remember_allow('alice',a,'cmd:Bash:python')
    reopened = SessionStore(store.path)
    assert reopened.session_allows('alice',a) == {'cmd:Bash:python'}
    assert reopened.session_allows('alice',b) == set()
    with pytest.raises(Missing): reopened.session_allows('bob',a)


def test_tick_only_runs_callers_jobs(tmp_path):
    from datetime import UTC, datetime
    app, clients = app_clients(tmp_path)
    jobs = app.state.harness.jobs
    jobs.clock = lambda: datetime(2020,1,1,tzinfo=UTC)
    for who in ('alice','bob'):
        jobs.create(who, {'prompt':f'{who} private prompt','schedule':'at 2020-01-02T00:00:00Z'})
    jobs.clock = lambda: datetime(2020,1,3,tzinfo=UTC)
    called = []
    jobs.runner = lambda actor, **kw: (called.append(actor) or 'synthetic-session',actor+' result')
    result = clients['alice'].post('/api/jobs/tick', json={})
    assert result.status_code == 200, result.text
    assert called == ['alice'] and 'bob' not in result.text
    assert clients['bob'].post('/api/jobs/tick',json={'now':'2030-01-01T00:00:00Z'}).status_code == 403


def test_sse_reconnect_batching_and_8mb_upload(tmp_path):
    from pulla.sessions.events import TurnEvents
    app, clients = app_clients(tmp_path)
    alice = clients['alice']
    sid = alice.post('/api/sessions',json={}).json()['id']
    upload = alice.post(f'/api/sessions/{sid}/files', files={'file':('large.txt', b'x'*(8*1024*1024),'text/plain')})
    assert upload.status_code == 201, upload.text
    store = app.state.harness.sessions.store
    store.record_turn('alice',sid,'stream-test')
    buffer = TurnEvents(store,'stream-test')
    for i in range(100): buffer.emit('text_delta',{'text':'字'})
    buffer.emit('tool',{'name':'Read'})
    buffer.emit('text_delta',{'text':'尾'})
    buffer.close()
    store.finish_turn('stream-test','done',{'text':'字'*100+'尾'})
    events = store.get_turn('alice',sid,'stream-test')['events']
    assert len(events) < 10
    assert ''.join(e['data'].get('text','') for e in events) == '字'*100+'尾'
    stream = alice.get(f'/api/sessions/{sid}/turns/stream-test/events?stream=1',headers={'Last-Event-ID':str(events[0]['seq'])})
    assert stream.status_code == 200
    assert f"id: {events[0]['seq']}\n" not in stream.text and 'event: done' in stream.text and '尾' in stream.text
    assert stream.headers['x-request-id']


def test_json_errors_and_single_gateway_fencing(tmp_path):
    from pulla.server.operations import InstanceLock
    app, clients = app_clients(tmp_path)
    response = clients['alice'].post('/api/sessions',content='{bad',headers={'Content-Type':'application/json'})
    assert response.status_code == 400 and response.json()['error']
    assert response.headers['x-request-id']
    assert clients['alice'].get('/healthz?deep=1').status_code == 403
    assert clients['alice'].get('/api/operations/tools').status_code == 403
    owner = InstanceLock(tmp_path)
    try:
        with pytest.raises(RuntimeError,match='网关'): InstanceLock(tmp_path)
    finally: owner.close()
    next_owner = InstanceLock(tmp_path)
    next_owner.close()


def test_restart_marks_unknown_work_interrupted_without_replaying(tmp_path):
    from pulla.sessions.store import SessionStore
    store = SessionStore(tmp_path/'test.db')
    sid = store.create('alice',title='x',workspace=str(tmp_path))['id']
    store.record_turn('alice',sid,'old')
    with pytest.raises(Conflict): store.record_turn('alice',sid,'new')
    assert len(SessionStore(store.path).recover_running()) == 1
    turn = store.get_turn('alice',sid,'old')
    assert turn['status'] == 'error' and turn['result']['error_code'] == 'interrupted'
    store.record_turn('alice',sid,'new')


def test_tool_timeout_aborts_real_subprocess_and_stop_finishes_under_two_seconds(tmp_path):
    from pulla.execution import run_tool, register_abort
    processes = []
    def hang(_):
        child = subprocess.Popen([sys.executable,'-c','import time; time.sleep(100)'])
        processes.append(child)
        register_abort(child.kill)
        child.wait()
    async def exercise():
        with pytest.raises(TimeoutError): await run_tool(hang,{},timeout=0.15)
        start=time.monotonic()
        stop = threading.Event()
        timer=threading.Timer(0.1,stop.set);timer.start()
        with pytest.raises(InterruptedError): await run_tool(hang,{},stopped=stop.is_set)
        assert time.monotonic()-start < 2
    asyncio.run(exercise())
    for child in processes: assert child.wait(timeout=1) is not None


def test_lease_revocation_and_expiry_kill_process_group(tmp_path):
    from pulla.container.control import ControlLease
    from pulla.container import supervisor
    for mode in ('revoke','expire'):
        config=tmp_path/mode
        lease=ControlLease(config,ttl=0.4)
        # For expiration injection, end the heartbeat without deleting the file.
        if mode == 'expire':
            lease._closed.set();lease._thread.join()
            lease.path.write_text(str(time.time()+0.35))
        marker=config/'alive'
        code='from pathlib import Path; import time; p=Path('+repr(str(marker))+'); p.write_text("ready"); time.sleep(60)'
        child=subprocess.Popen([sys.executable,supervisor.__file__,sys.executable,'-c',code],env={**os.environ,'PULLA_RUN_ID':lease.id,'CLAUDE_CONFIG_DIR':str(config)})
        deadline=time.monotonic()+2
        while not marker.exists() and time.monotonic()<deadline: time.sleep(.01)
        assert marker.exists()
        start=time.monotonic()
        if mode == 'revoke': lease.close()
        child.wait(timeout=2)
        assert time.monotonic()-start<2 and child.returncode != 0
        lease.close()


def test_sdk_429_retries_once_and_context_failure_is_actionable(tmp_path):
    from pulla.sdkhost.runtime import SdkRuntime
    class Client:
        attempts=0
        error='HTTP 429 rate limit'
        def __init__(self, options): pass
        async def connect(self):
            Client.attempts+=1
            if Client.error: raise RuntimeError(Client.error)
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {'type':'assistant','content':[{'type':'text','text':'ok'}]}
            yield {'type':'result','usage':{'input_tokens':12,'output_tokens':3},'stop_reason':'end_turn'}
    runtime=SdkRuntime(credential=ModelCredential(api_key='test-key'),client_factory=Client)
    result=runtime.run(req(tmp_path),TurnController(emit=lambda e:None))
    assert Client.attempts == 2 and result['error_code']=='rate_limit'
    Client.error='prompt is too long';Client.attempts=0
    result=runtime.run(req(tmp_path),TurnController(emit=lambda e:None))
    assert Client.attempts==1 and result['error_code']=='context' and '整理上下文' in result['text']
    Client.error='';Client.attempts=0
    result=runtime.run(req(tmp_path),TurnController(emit=lambda e:None))
    assert result['usage']['input_tokens']==12 and result['stop_reason']=='end_turn'


@pytest.mark.parametrize("mode,readonly,attempts", [
    ("limit", False, 1), ("limit", True, 2), ("empty", False, 1), ("link", False, 1),
])
def test_sdk_only_retries_declared_reads_and_keeps_tool_facts(tmp_path, mode, readonly, attempts):
    from pulla.harness.runtime import InProcessTool
    from pulla.sdkhost.runtime import SdkRuntime

    name = "mcp__catalogue__Read"
    url = "https://files.example.org/home/contracts/shared/receipt.pdf"

    class Client:
        runs = 0

        def __init__(self, options): pass
        async def connect(self): Client.runs += 1
        async def disconnect(self): pass
        async def query(self, prompt): pass

        async def receive_response(self):
            yield {"type": "assistant", "content": [{"type": "tool_use", "name": "mcp__pulla__" + name,
                                                    "id": "a", "input": {}}]}
            yield {"type": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "received"}]}
            if mode == "limit":
                raise RuntimeError("HTTP 429 rate limit")
            yield {"type": "user", "content": [{"type": "tool_result", "tool_use_id": "unknown",
                                                "is_error": True, "content": "unmatched"}]}
            if mode == "link":
                yield {"type": "assistant", "content": [{"type": "text", "text": url}]}
            yield {"type": "result", "stop_reason": "end_turn"}

    events = []
    sdk = SdkRuntime(credential=ModelCredential(api_key="test-key"), client_factory=Client)
    tool = InProcessTool(name, "mock", {"type": "object"}, lambda a: {}, readonly=readonly)
    result = sdk.run(req(tmp_path, tools=[tool]), TurnController(emit=events.append))
    assert Client.runs == attempts
    if mode == "limit":
        assert result["error_code"] == "rate_limit"
        return
    original, orphan = result["tool_trace"]
    assert original["ok"] and original["output"] == "received"
    assert not orphan["ok"] and orphan["error"] == "unmatched"
    if mode == "empty":
        assert result["status"] == "error" and "未收到助手结论" in result["text"]
    else:
        assert result["text"] == url
        assert [e.data["text"] for e in events if e.type in {"text_delta", "done"}] == [url, url]


def test_sdk_reports_stop_when_revoking_lease_closes_client(tmp_path):
    from pulla.sdkhost.runtime import SdkRuntime

    stop = threading.Event()
    events = []

    class Client:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt):
            stop.set()
            raise RuntimeError('CLI process closed after lease revocation')

    runtime = SdkRuntime(credential=ModelCredential(api_key='test'), client_factory=Client)
    result = runtime.run(req(tmp_path), TurnController(emit=events.append, should_stop=stop.is_set))
    assert result['status'] == 'stopped'
    assert not any(event.type == 'error' for event in events)


def test_mcp_env_never_inherits_provider_secrets(monkeypatch):
    from pulla.mcp.client import _env_from_schema
    monkeypatch.setenv('ANTHROPIC_API_KEY','must-not-leak')
    monkeypatch.setenv('ERP_SECRET','also-private')
    env=_env_from_schema({'config':{'env':{'APP_MODE':'ro'}},'auth_schema':[{'key':'token','env':'MCP_TOKEN'}]}, {'token':'declared-key'})
    assert 'ANTHROPIC_API_KEY' not in env and 'ERP_SECRET' not in env
    assert env['MCP_TOKEN']=='declared-key' and env['APP_MODE']=='ro'


def test_mcp_docker_client_uses_host_socket_without_exporting_it(monkeypatch):
    from pulla.mcp.client import _docker_stdio_env
    monkeypatch.setenv("DOCKER_HOST", "unix:///test/pulla.sock")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private")
    cli, forwarded = _docker_stdio_env({"DOCKER_HOST": "other", "MCP_TOKEN": "declared"})
    assert cli["DOCKER_HOST"] == "unix:///test/pulla.sock"
    assert "ANTHROPIC_API_KEY" not in cli
    assert forwarded == {"MCP_TOKEN": "declared"}


def test_cancel_interrupts_http_read_and_preparation():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import urllib.request
    from pulla.execution import CURRENT, ExecutionScope, run_blocking
    from pulla.network import cancellation_handlers
    received, release, ended = threading.Event(), threading.Event(), threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length', '100')
            self.end_headers()
            self.wfile.write(b'x')
            self.wfile.flush()
            received.set()
            release.wait(5)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    scope = ExecutionScope(timeout=30)
    errors = []
    def read():
        try:
            with urllib.request.build_opener(*cancellation_handlers()).open(f'http://127.0.0.1:{server.server_port}', timeout=30) as response:
                response.read()
        finally:
            ended.set()
    def prepare():
        token = CURRENT.set(scope)
        try:
            run_blocking(read)
        except Exception as exc:
            errors.append(exc)
        finally:
            CURRENT.reset(token)
    task = threading.Thread(target=prepare)
    task.start()
    try:
        assert received.wait(2)
        started = time.monotonic()
        scope.cancel()
        task.join(timeout=1)
        assert not task.is_alive() and ended.wait(0.5)
        assert time.monotonic()-started < 2
        assert errors
    finally:
        release.set()
        scope.cancel()
        task.join(timeout=2)
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(('level', 'expected_asks'), [('default', 1), ('strict', 2)])
def test_session_permission_is_consumed_by_sdk_hooks_across_turns(tmp_path, level, expected_asks):
    from pulla.sdkhost.runtime import SdkRuntime
    from pulla.sessions.store import SessionStore
    class Client:
        def __init__(self, options): self.options = options
        async def connect(self): pass
        async def query(self, *_args, **_kw):
            hook = self.options.hooks['PreToolUse'][0].hooks[0]
            await hook({'tool_name': 'Bash', 'tool_input': {'command': "python3 -c 'print(1)'"}}, None, None)
        async def receive_response(self):
            yield {'type': 'ResultMessage', 'subtype': 'success', 'result': 'ok', 'is_error': False}
        async def disconnect(self): pass
    store = SessionStore(tmp_path/'allow.db')
    sid = store.create('alice', title='a', workspace=str(tmp_path))['id']
    asks = []
    def decide(*args): asks.append(args); return 'allow_session'
    runtime = SdkRuntime(credential=ModelCredential(api_key='test'), client_factory=Client)
    for _ in range(2):
        turn = TurnRequest(session_id=sid, actor='alice', text='hi', workspace=tmp_path, profile='chat',
                           system_prompt='', allow_bash=True, permission_level=level,
                           session_allows=SessionStore(store.path).session_allows('alice', sid),
                           remember_allow=lambda key: store.remember_allow('alice', sid, key))
        assert runtime.run(turn, TurnController(emit=lambda _:None, decide=decide))['status']=='done'
    assert len(asks) == expected_asks


def test_model_discovery_cannot_redirect_someone_elses_credentials(tmp_path, monkeypatch):
    app, clients = app_clients(tmp_path)
    presets = app.state.harness.settings.presets
    payload = {'model':'test', 'api_key':'synthetic-secret', 'base_url':'https://provider.example'}
    personal = presets.create('personal', 'alice', payload)
    enterprise = presets.create('enterprise', 'admin', payload)
    calls = []
    monkeypatch.setattr('pulla.settings.presets.discover_models', lambda url,key: calls.append((url,key)) or {'models':[{'id':'test','name':'test'}]})
    endpoint = '/api/settings/models/discover'
    assert clients['bob'].post(endpoint,json={'preset_id':personal['id']}).status_code == 404
    assert clients['bob'].post(endpoint,json={'preset_id':enterprise['id'],'base_url':'https://different.example'}).status_code == 400
    assert calls == []
    response = clients['alice'].post(endpoint,json={'preset_id':personal['id']})
    assert response.status_code==200 and 'synthetic-secret' not in response.text
    assert calls==[('https://provider.example','synthetic-secret')]


def test_concurrent_model_updates_keep_each_accounts_presets(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from pulla.settings.presets import PresetStore
    from pulla.secrets import SecretBox
    store = PresetStore(SecretBox(tmp_path))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda n: store.create('personal', f'user-{n%4}', {'model':f'm-{n}', 'api_key':'test', 'base_url':'https://provider.example'}), range(24)))
    for n in range(4):
        assert len(store.layer_view('personal', f'user-{n}')['presets'])==6


def test_compaction_is_exclusive_and_interruptible(tmp_path, monkeypatch):
    app, clients = app_clients(tmp_path)
    service = app.state.harness.sessions
    sid = clients['alice'].post('/api/sessions',json={}).json()['id']
    started = threading.Event()
    def compact(actor, session, note, turn, scope):
        started.set()
        while True:
            scope.check()
            time.sleep(0.01)
    monkeypatch.setattr(service, '_compact', compact)
    errors = []
    def work():
        try: service.compact('alice',sid)
        except ValueError as exc: errors.append(str(exc))
    thread = threading.Thread(target=work)
    thread.start()
    assert started.wait(1)
    try:
        with pytest.raises(Conflict): service.start_turn('alice',sid,'second turn')
        service.interrupt('alice',sid,'current')
        thread.join(timeout=1)
        assert not thread.is_alive() and errors==['已停止整理上下文']
        assert service.store.latest_turn('alice',sid)['status']=='stopped'
        assert service.get('alice',sid)['active_turn_id'] is None
    finally:
        service.interrupt('alice',sid,'current')
        thread.join(timeout=2)


def test_builder_entries_reuse_private_session_without_deadlock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    app, _ = app_clients(tmp_path)
    service = app.state.harness.sessions
    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(pool.map(lambda _: service.builder_session('alice', 'template'), range(8)))
    assert len(set(sessions)) == 1
    assert service.list('alice', source='chat') == []
    assert service.get('alice', sessions[0])['builder_id'] == 'template'
    assert service.builder_session('bob', 'template') != sessions[0]


def test_stop_preserves_partial_reply_and_fences_old_worker(tmp_path, monkeypatch, backend):
    app, clients = app_clients(tmp_path)
    sessions = app.state.harness.sessions
    sid = clients["alice"].post("/api/sessions", json={"title": "stream"}).json()["id"]
    started, release = threading.Event(), threading.Event()

    class SlowRuntime:
        name = "test-runtime"

        def run(self, request, controller):
            if request.text == "first":
                controller.emit("text_delta", text="部分答复")
                started.set()
                release.wait(5)
                controller.emit("text_delta", text="过期事件")
                return {"text": "过期答复"}
            return {"text": "新的答复"}

        def interrupt(self, session_id):
            pass  # A misbehaving upstream keeps the old worker alive.

    monkeypatch.setattr(sessions, "_runtime", lambda *_: SlowRuntime())
    first = sessions.start_turn("alice", sid, "first", include_session=False)["turn_id"]
    try:
        assert started.wait(3)
        assert not sessions.interrupt("alice", sid, first)["running"]
        page = sessions.turn_events("alice", sid, first)
        assert page["turn"]["status"] == "stopped"
        assert page["turn"]["result"]["text"] == "部分答复"
        seq = page["events"][-1]["seq"]
        assert page["events"][-1]["type"] == "stopped"
        assert sessions.turn("alice", sid, "next")["text"] == "新的答复"
    finally:
        release.set()
    deadline = time.monotonic() + 3
    while first in sessions._turn_generations and time.monotonic() < deadline:
        time.sleep(.02)
    assert first not in sessions._turn_generations
    assert sessions.turn_events("alice", sid, first, seq)["events"] == []
    assert [m["body"]["text"] for m in sessions.store.get("alice", sid)["messages"]] == ["first", "部分答复", "next", "新的答复"]


def test_slow_mcp_does_not_block_reply_and_late_connection_closes(tmp_path, monkeypatch):
    from pulla.sessions import service
    app, clients = app_clients(tmp_path)
    sessions = app.state.harness.sessions
    sid = clients["alice"].post("/api/sessions", json={}).json()["id"]
    closed, release = threading.Event(), threading.Event()

    def freeze(*args, **kwargs):
        release.wait(3)
        return {"_connections": {"fixture": object()}}

    class Runtime:
        name = "test-runtime"
        def run(self, request, controller):
            return {"text": "回答"}

    monkeypatch.setattr(service, "MCP_PREPARE_SECONDS", .05)
    monkeypatch.setattr(sessions.mcp, "freeze", freeze)
    monkeypatch.setattr(sessions.mcp, "close_freeze", lambda frozen: closed.set())
    monkeypatch.setattr(sessions, "_runtime", lambda *_: Runtime())
    try:
        result = sessions.turn("alice", sid, "hello")
        assert result["status"] == "done" and result["text"] == "回答"
        assert result["freeze"]["degraded"]
    finally:
        release.set()
    assert closed.wait(1)


def test_sdk_timeout_before_first_model_event_is_actionable(tmp_path, monkeypatch):
    from pulla.sdkhost import runtime

    monkeypatch.setattr(runtime, "FIRST_RESPONSE_SECONDS", 0.05)

    class SilentClient:
        attempts = 0

        def __init__(self, options): pass
        async def connect(self): SilentClient.attempts += 1
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            await asyncio.sleep(60)
            yield {}

    events = []
    sdk = runtime.SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=SilentClient)
    result = sdk.run(req(tmp_path), TurnController(emit=events.append))
    assert result["status"] == "error" and result["error_code"] == "timeout"
    assert SilentClient.attempts == 2
    assert [event.type for event in events].count("error") == 1


@pytest.mark.parametrize("terminal,expected", [(True, "done"), (False, "error")])
def test_delta_only_sdk_response_survives_with_or_without_terminal_message(tmp_path, terminal, expected):
    from pulla.sdkhost.runtime import SdkRuntime

    class Client:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {"type": "stream_event", "event": {
                "type": "content_block_delta", "delta": {"type": "text_delta", "text": "已经收到的文字"}}}
            if terminal:
                yield {"type": "result", "subtype": "success"}

    runtime = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=Client)
    result = runtime.run(req(tmp_path), TurnController(emit=lambda event: None))
    assert result["status"] == expected and result["text"].startswith("已经收到的文字")
    assert result["error_code"] == (None if terminal else "interrupted")


def test_thinking_delta_prevents_first_response_timeout_and_emits_thinking_phase(tmp_path, monkeypatch):
    from pulla.sdkhost import runtime

    monkeypatch.setattr(runtime, "FIRST_RESPONSE_SECONDS", 0.08)

    class ThinkingClient:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {"type": "stream_event", "event": {
                "type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "先核对账本"}}}
            await asyncio.sleep(0.15)
            yield {"type": "stream_event", "event": {
                "type": "content_block_delta", "delta": {"type": "text_delta", "text": "核对完成"}}}
            yield {"type": "result", "subtype": "success"}

    events = []
    sdk = runtime.SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=ThinkingClient)
    result = sdk.run(req(tmp_path), TurnController(emit=events.append))
    assert result["status"] == "done" and result["text"] == "核对完成"
    assert any(e.type == "status" and e.data.get("phase") == "thinking" for e in events)
    assert any(e.type == "thinking" for e in events)


def test_compact_before_does_not_trip_first_response_timeout(tmp_path, monkeypatch):
    from pulla.sdkhost import runtime

    monkeypatch.setattr(runtime, "FIRST_RESPONSE_SECONDS", 0.08)

    class CompactingClient:
        def __init__(self, options):
            self.queries = []
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt):
            self.queries.append(prompt)
        async def receive_response(self):
            if len(self.queries) == 1:
                await asyncio.sleep(0.15)
                yield {"type": "result", "subtype": "success"}
                return
            yield {"type": "assistant", "content": [{"type": "text", "text": "压缩后继续回复"}]}
            yield {"type": "result", "subtype": "success"}

    request = req(tmp_path)
    request.sdk_session_id = "existing-sdk-sid"
    request.compact_before = True
    sdk = runtime.SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=CompactingClient)
    result = sdk.run(request, TurnController(emit=lambda _: None))
    assert result["status"] == "done" and result["text"] == "压缩后继续回复"


def test_non_interactive_blocks_ask_user_and_form_without_permission_cards(tmp_path):
    from pulla.sdkhost.runtime import SdkRuntime

    captured = {}

    class HookClient:
        def __init__(self, options):
            captured["hook"] = options.hooks["PreToolUse"][0].hooks[0]
            captured["can_use"] = options.can_use_tool
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {"type": "result", "subtype": "success", "result": "ok"}

    events = []
    request = req(tmp_path)
    request.non_interactive = True
    sdk = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=HookClient)
    sdk.run(request, TurnController(emit=events.append))
    hook = captured["hook"]
    can_use = captured["can_use"]

    ask_out = asyncio.run(hook({"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "选一个？", "header": "选择", "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}]}}))
    assert ask_out["hookSpecificOutput"]["permissionDecision"] == "deny"
    form_out = asyncio.run(hook({"tool_name": "mcp__pulla__RequestUserInteraction", "tool_input": {"title": "补参数", "fields": [{"name": "a", "label": "A", "type": "text"}]}}))
    assert form_out["hookSpecificOutput"]["permissionDecision"] == "deny"
    can_out = asyncio.run(can_use("AskUserQuestion", {"questions": [{"question": "选一个？", "header": "选择", "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}]}))
    assert getattr(can_out, "behavior", None) == "deny" or (isinstance(can_out, dict) and can_out.get("behavior") == "deny")
    assert not any(e.type == "permission" for e in events)


def test_repeated_tool_results_do_not_block_research_or_delivery(monkeypatch):
    claude_agent_sdk = pytest.importorskip("claude_agent_sdk")
    from pulla.harness.runtime import InProcessTool
    from pulla.sdkhost.tools import build_mcp_servers

    # Inspect the registered SDK tools without relying on private server internals.
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server", lambda **kw: kw["tools"])
    big = "x" * (90 * 1024)
    server = build_mcp_servers([
        InProcessTool("SearchWeb", "search", {"type": "object"}, lambda _: {"text": big}, auto_allow=True),
        InProcessTool("PutWorkSlot", "put", {"type": "object"}, lambda args: {"ok": True, "slot": args.get("slot")}, auto_allow=True),
    ])["pulla"]
    handlers = {t.name: t.handler for t in server}

    async def exercise():
        for _ in range(184):  # more than the previous cumulative 16 MiB threshold
            result = await handlers["SearchWeb"]({})
            assert not result.get("is_error")
            assert big in result["content"][0]["text"]
        delivered = await handlers["PutWorkSlot"]({"slot": "report"})
        assert not delivered.get("is_error")
        assert json.loads(delivered["content"][0]["text"]) == {"ok": True, "slot": "report"}

    asyncio.run(exercise())


def test_failure_classify_ignores_non_http_numbers():
    from pulla.harness.failures import classify

    assert classify(RuntimeError("worker line 401 failed")) == "internal"
    assert classify(RuntimeError("port 5000 busy")) == "internal"
    assert classify(RuntimeError("batch size 429 invalid")) == "internal"
    assert classify(RuntimeError("slow step 500ms timed out")) == "timeout"
    assert classify(RuntimeError("HTTP 401 invalid api key")) == "auth"
    assert classify(RuntimeError("请求失败（500）")) == "upstream"
    assert classify(RuntimeError("HTTP 429 Too Many Requests")) == "rate_limit"


def test_work_context_compacts_long_orders_and_uses_account_shell_scope(tmp_path):
    from pulla.accounts.file_access import FileAccess
    from pulla.harness.prompts import work_context_block
    from pulla.sessions.store import SessionStore

    steps = [
        {"id": f"s{i}", "label": f"步骤{i}", "state": "done", "evidence": {"summary": f"完成{i}"}, "files": [{"filename": f"f{i}.md"}]}
        for i in range(1, 11)
    ] + [{"id": "s11", "label": "步骤11", "state": "todo", "kind": "delivery", "expected_files": ["f11.md"]}]
    ctx = work_context_block({"order_id": "o1", "kind": "demo", "intent": "长单", "steps": steps})
    assert "更早已完成 6 步" in ctx
    assert "f10.md" in ctx and "f1.md" not in ctx
    assert "交付事实" not in ctx

    store = SessionStore(tmp_path / "sessions.db")
    ws = tmp_path / "accounts" / "alice" / "sessions" / "s1"
    ws.mkdir(parents=True)
    (tmp_path / "accounts" / "alice" / "files").mkdir(parents=True)
    sid = store.create("alice", title="test", workspace=str(ws))["id"]
    access = FileAccess(tmp_path, "alice", sid, ws, docker=True)
    assert access.shell_policy() == {"cwd": "/pulla/sessions/s1", "read": [], "write": ["/pulla"]}


def test_file_guard_adapts_landlock_masks_to_kernel_abi():
    from pulla.container.file_guard import ALL_ABI1, ALL_ABI2, ALL_ABI3, FILE_BASE, FILE_TRUNCATE, _abi_masks

    assert _abi_masks(1) == (ALL_ABI1, FILE_BASE)
    assert _abi_masks(2) == (ALL_ABI2, FILE_BASE)
    assert _abi_masks(3) == (ALL_ABI3, FILE_BASE | FILE_TRUNCATE)
    assert _abi_masks(5) == (ALL_ABI3, FILE_BASE | FILE_TRUNCATE)
    with pytest.raises(RuntimeError, match="5.13"):
        _abi_masks(0)


def test_docker_browser_screenshot_vision_and_negative_cache_and_idle_guard(tmp_path):
    from pulla.browser.local import DockerBrowser
    from pulla.container.docker import ContainerManager, DockerConfig
    from pulla.sdkhost.tools import _as_result

    class StubManager(ContainerManager):
        def __init__(self, root):
            super().__init__(root, config=DockerConfig(bin="docker", context=None, idle_seconds=1))
            self.ready = False
            self.stopped_containers = []
            self.touched = []

        def ensure(self, actor):
            return self.container_name(actor)

        def has_browser_worker(self, actor):
            return self.ready

        def touch(self, actor):
            self.touched.append(actor)
            super().touch(actor)

        def inspect(self, actor):
            return {"name": self.container_name(actor), "docker_status": "running", "restarting": False, "started_at": "", "finished_at": "", "size_rw": 0, "image": "pulla-runner:latest"}

        def _docker(self, *args, **kwargs):
            if args and args[0] == "stop":
                self.stopped_containers.append(args[-1])
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    mgr = StubManager(tmp_path)
    browser = DockerBrowser(tmp_path, manager=mgr)
    # 1. Negative probe is NOT cached forever: once image upgrades, browser becomes available.
    assert browser._can_use_container("alice") is False
    mgr.ready = True
    assert browser._can_use_container("alice") is True

    # 2. Container screenshot path resolves to host file for vision block without leaking host path.
    shot_dir = mgr.paths("alice")["sessions"] / "s1"
    shot_dir.mkdir(parents=True)
    shot = shot_dir / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    host_resolved = browser._host_path_for("alice", "/pulla/sessions/s1/shot.png")
    assert host_resolved == str(shot.resolve())
    formatted = _as_result({"ok": True, "mime": "image/png", "path": "/pulla/sessions/s1/shot.png", "_host_path": host_resolved}, workspace=shot_dir)
    assert any(part.get("type") == "image" and part.get("mimeType") == "image/png" for part in formatted["content"])
    assert "_host_path" not in formatted["content"][0]["text"]
    assert str(tmp_path) not in formatted["content"][0]["text"]

    # 3. Active browser keeps idle container reaper from stopping the account container.
    mgr._usage["alice"] = type("U", (), {"busy": 0, "last_used": 1.0})()
    fake_worker = type("W", (), {"running": True, "state": {"control": "human"}, "last_used": 1.0})()
    browser._workers["alice"] = fake_worker
    assert mgr.reap_idle() == []
    assert mgr.stopped_containers == []


def test_supplement_during_connect_is_buffered_and_merged(tmp_path):
    from pulla.sdkhost.runtime import SdkRuntime

    entered = threading.Event()
    proceed = threading.Event()
    queries = []

    class SlowConnectClient:
        def __init__(self, options): pass
        async def connect(self):
            entered.set()
            await asyncio.to_thread(proceed.wait, 5)
        async def disconnect(self): pass
        async def query(self, prompt):
            if isinstance(prompt, str):
                queries.append(prompt)
            else:
                async for item in prompt:
                    queries.append(item["message"]["content"])
        async def receive_response(self):
            yield {"type": "assistant", "content": [{"type": "text", "text": "收到补充"}]}
            yield {"type": "result", "subtype": "success"}

    sdk = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=SlowConnectClient)
    request = req(tmp_path)
    out = {}
    worker = threading.Thread(target=lambda: out.update(sdk.run(request, TurnController(emit=lambda _: None))))
    worker.start()
    assert entered.wait(3)
    queued = sdk.supplement(request.session_id, "顺便加上第二条", input_id="sup-1")
    assert queued == {"input_id": "sup-1", "state": "queued"}
    drop = sdk.supplement(request.session_id, "马上撤回这条", input_id="sup-2")
    assert sdk.cancel_supplement(request.session_id, drop["input_id"]) is True
    proceed.set()
    worker.join(timeout=5)
    assert out.get("status") == "done"
    assert any("顺便加上第二条" in q and "马上撤回这条" not in q for q in queries)


@pytest.mark.parametrize("fail_at", ["connect", "query", "response"])
def test_startup_supplement_survives_sdk_retry_once(tmp_path, monkeypatch, fail_at):
    from pulla.sdkhost.runtime import SdkRuntime
    monkeypatch.setattr("random.uniform", lambda *_: 0)
    queries, events = [], []

    class Client:
        attempts = 0

        def __init__(self, options):
            Client.attempts += 1

        def maybe_fail(self, phase):
            if Client.attempts == 1 and phase == fail_at:
                raise RuntimeError("HTTP 429 rate limit")

        async def connect(self):
            if Client.attempts == 1:
                sdk.supplement(request.session_id, "只处理第二份", input_id="early")
            self.maybe_fail("connect")

        async def disconnect(self):
            pass

        async def query(self, prompt):
            self.maybe_fail("query")
            async for item in prompt:
                queries.append(item["message"]["content"])

        async def receive_response(self):
            self.maybe_fail("response")
            yield {"type": "assistant", "content": [{"type": "text", "text": "ok"}]}
            yield {"type": "result", "subtype": "success"}

    request = req(tmp_path)
    sdk = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=Client)
    out = sdk.run(request, TurnController(emit=events.append))
    assert out["status"] == "done" and Client.attempts == 2
    assert queries[-1].count("只处理第二份") == 1
    assert [e.data["state"] for e in events if e.type == "supplement"] == ["delivered"]


def test_session_detail_never_returns_stale_messages_after_turn_finishes(tmp_path, monkeypatch):
    from pulla.sessions.workspace import Workspace

    app, clients = app_clients(tmp_path)
    alice = clients["alice"]
    svc = app.state.harness.sessions
    sid = alice.post("/api/sessions", json={}).json()["id"]
    turn_id = "turn-race-1"
    with svc._lock:
        svc.store.record_turn("alice", sid, turn_id, user_text="首条问题")
        svc._running[sid] = turn_id

    orig_list = Workspace.list
    injected = {"done": False}

    def finish_mid_get(self, *args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            svc.store.finish_turn(turn_id, "done", {"text": "已经落库的回答"}, message={"text": "已经落库的回答"})
            with svc._lock:
                svc._running.pop(sid, None)
        return orig_list(self, *args, **kwargs)

    monkeypatch.setattr(Workspace, "list", finish_mid_get)
    detail = svc.get("alice", sid)
    assert detail["active_turn_id"] is None
    assert detail["messages"][-1]["role"] == "assistant"
    assert detail["messages"][-1]["body"]["text"] == "已经落库的回答"


def test_turn_completion_waits_for_release_without_replaying_reply(tmp_path, monkeypatch):
    app, _ = app_clients(tmp_path)
    svc = app.state.harness.sessions
    sid = svc.create("alice")["id"]
    committed, release = threading.Event(), threading.Event()

    def slow_title(*args):
        committed.set()
        release.wait(5)

    monkeypatch.setattr(svc.store, "maybe_autotitle", slow_title)
    turn = svc.start_turn("alice", sid, "你好")["turn_id"]

    async def check_completion():
        assert committed.wait(3)
        with svc.store.subscribe(turn) as changed:
            detail = svc.get("alice", sid)
            assert detail["messages"][-1]["body"]["turn_id"] == turn
            first = svc.turn_events("alice", sid, turn)
            assert first["turn"]["status"] == "running"
            release.set()
            await asyncio.wait_for(changed.wait(), 3)
        final = svc.turn_events("alice", sid, turn, first["events"][-1]["seq"])
        assert final["turn"]["status"] == "done" and final["events"] == []

    try:
        asyncio.run(check_completion())
    finally:
        release.set()
    followup = svc.turn("alice", sid, "再问一次")
    assert followup["status"] == "done"
    assert [m["body"]["turn_id"] for m in followup["session"]["messages"] if m["role"] == "assistant"] == [
        turn, followup["turn_id"]
    ]


def test_supplement_rejected_during_sdk_closing_window(tmp_path):
    from pulla.sdkhost.runtime import SdkRuntime
    from pulla.work.errors import Conflict

    class InstantClient:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {"type": "assistant", "content": [{"type": "text", "text": "完成"}]}
            yield {"type": "result", "subtype": "success"}

    app, clients = app_clients(tmp_path)
    alice = clients["alice"]
    svc = app.state.harness.sessions
    sid = alice.post("/api/sessions", json={}).json()["id"]

    sdk = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=InstantClient)
    request = req(tmp_path)
    request.session_id = sid
    out = sdk.run(request, TurnController(emit=lambda _: None))
    assert out["status"] == "done"

    # Simulate Docker teardown window: SDK has exited (phase='closing') while
    # SessionService still has _running and _active_runtimes (and _pending_supplements popped).
    turn_id = "turn-closing-1"
    with svc._lock:
        svc.store.record_turn("alice", sid, turn_id, user_text="原始提问")
        svc._running[sid] = turn_id
        svc._active_runtimes[sid] = sdk
    try:
        with pytest.raises(Conflict):
            svc.supplement("alice", sid, turn_id, "不可达的补充消息")
        rejected = alice.post(f"/api/sessions/{sid}/turns/{turn_id}/supplement", json={"text": "刚到的下一句"})
        assert rejected.status_code == 409 and rejected.json()["code"] == "turn_input_closed"
        msgs = svc.store.get("alice", sid)["messages"]
        assert not any("不可达的补充消息" in str(m) for m in msgs)
        assert not sdk._early_supplements.get(sid)
    finally:
        with svc._lock:
            svc._running.pop(sid, None)
            svc._active_runtimes.pop(sid, None)
        svc.store.finish_turn(turn_id, "done", {"text": "完成"})


def test_failed_finalize_turn_is_recovered_after_sqlite_lock_clears(tmp_path, monkeypatch):
    import sqlite3

    app, clients = app_clients(tmp_path)
    alice = clients["alice"]
    svc = app.state.harness.sessions
    sid = alice.post("/api/sessions", json={}).json()["id"]
    turn_id = "turn-locked-1"
    with svc._lock:
        svc.store.record_turn("alice", sid, turn_id, user_text="测试锁死恢复")
        svc._running[sid] = turn_id

    real_finish = svc.store.finish_turn

    def always_locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(svc.store, "finish_turn", always_locked)
    # _fail_worker should catch lock exhaustion, record turn as unfinalized, and still release _running.
    svc._fail_worker(sid, turn_id)
    assert sid not in svc._running
    assert svc.store.latest_turn("alice", sid)["status"] == "running"

    # Once SQLite write lock clears, get() / turn_events() / next turn must recover cleanly (no permanent 409).
    monkeypatch.setattr(svc.store, "finish_turn", real_finish)
    events_page = svc.turn_events("alice", sid, turn_id)
    assert events_page["turn"]["status"] == "error"
    detail = svc.get("alice", sid)
    assert detail["active_turn_id"] is None
    # Next turn must succeed instead of raising Conflict (409).
    next_res = alice.post(f"/api/sessions/{sid}/messages", json={"text": "锁恢复后的新消息", "async": False})
    assert next_res.status_code == 200, next_res.text


def test_stream_idle_watchdog_aborts_stalled_thinking_but_keeps_active_stream_alive(tmp_path, monkeypatch):
    from pulla.sdkhost import runtime
    from pulla.sdkhost.runtime import SdkRuntime

    monkeypatch.setattr(runtime, "FIRST_RESPONSE_SECONDS", 1.0)
    monkeypatch.setattr(runtime, "STREAM_IDLE_SECONDS", 0.15)

    # Case A: emits one thinking event, then stalls silently -> must time out cleanly (not wait for max_seconds).
    class StalledAfterThinkingClient:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            yield {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "先想一下"}}}
            await asyncio.sleep(5)

    sdk_stalled = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=StalledAfterThinkingClient)
    r_stalled = req(tmp_path)
    r_stalled.max_seconds = 5.0
    t0 = time.monotonic()
    res_stalled = sdk_stalled.run(r_stalled, TurnController(emit=lambda _: None))
    elapsed = time.monotonic() - t0
    assert res_stalled["status"] == "error"
    assert res_stalled["error_code"] == "timeout"
    assert elapsed < 2.5

    # Case B: emits periodic thinking_delta chunks spanning > STREAM_IDLE_SECONDS, then text -> must succeed.
    class ActiveThinkingClient:
        def __init__(self, options): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            for i in range(6):
                yield {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": f"step {i}"}}}
                await asyncio.sleep(0.05)
            yield {"type": "assistant", "content": [{"type": "text", "text": "深度思考完成"}]}
            yield {"type": "result", "subtype": "success"}

    sdk_active = SdkRuntime(credential=ModelCredential(api_key="fixture"), client_factory=ActiveThinkingClient)
    r_active = req(tmp_path)
    r_active.max_seconds = 5.0
    res_active = sdk_active.run(r_active, TurnController(emit=lambda _: None))
    assert res_active["status"] == "done"
    assert "深度思考完成" in res_active["text"]



def test_resume_defers_history_load_and_preserves_boundary_on_recovery(tmp_path, monkeypatch):
    app, clients = app_clients(tmp_path)
    sessions = app.state.harness.sessions
    sid = clients["alice"].post("/api/sessions", json={}).json()["id"]
    requests = []

    class Runtime:
        name = "test-runtime"

        def run(self, request, controller):
            requests.append(request)
            return {"text": "已记录", "sdk_session_id": "sdk-id"}

    monkeypatch.setattr(sessions, "_runtime", lambda *_: Runtime())
    sessions.turn("alice", sid, "上一轮")
    assert requests[0].history == []
    pages = []
    load = sessions.store._message_page

    def record(*args, **kwargs):
        pages.append(kwargs.get("limit"))
        return load(*args, **kwargs)

    monkeypatch.setattr(sessions.store, "_message_page", record)
    sessions.run_turn("alice", sid, "本轮", include_session=False)
    assert requests[1].sdk_session_id == "sdk-id" and not requests[1].history
    assert 1 in pages and None not in pages
    history = requests[1].load_history()
    assert [m["body"]["text"] for m in history] == ["上一轮", "已记录"]
