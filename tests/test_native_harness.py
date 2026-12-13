"""Tests for native SDK harness capabilities, built-in skills, and workspace boundaries."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from pulla.accounts.paths import account_browser_dir, account_config_dir, account_root, account_shared_dir
from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
from pulla.sdkhost.native_session import NativeSession
from pulla.sdkhost.options import build_options, model_betas
from pulla.sdkhost.runtime import SdkRuntime
from pulla.sdkhost.sandbox import SandboxRoots, decide_tool
from pulla.skills.builtins import load_builtin_skills
from pulla.skills.service import SkillService
from pulla.skills.store import SkillStore
from pulla.templates.access import Access


def _chat_request(tmp_path: Path, **overrides) -> TurnRequest:
    ws = tmp_path / "accounts" / "alice" / "sessions" / "s1"
    ws.mkdir(parents=True, exist_ok=True)
    defaults = dict(
        session_id="s1",
        actor="alice",
        text="hello",
        workspace=ws,
        profile="chat",
        system_prompt="Pulla chat prompt",
        allow_bash=True,
        allow_fs=True,
        data_root=tmp_path,
        secrets_root=tmp_path / "secrets",
        config_root=tmp_path / "sdk-config",
    )
    defaults.update(overrides)
    return TurnRequest(**defaults)


@pytest.mark.parametrize("profile", ["chat", "template"])
def test_no_local_model_quota(tmp_path, monkeypatch, profile):
    pytest.importorskip("claude_agent_sdk")
    monkeypatch.setenv("PULLA_MAX_TURNS", "1")
    monkeypatch.setenv("PULLA_MAX_BUDGET_USD", "0.01")
    req = _chat_request(tmp_path, profile=profile)
    opts = build_options(req, credential=ModelCredential(api_key="fixture-key-test", model="claude-sonnet-5-5"))
    assert req.max_seconds is None
    assert opts.max_turns is None
    assert opts.max_budget_usd is None


def test_build_options_uses_claude_code_preset_and_enables_tasks_for_chat(tmp_path, monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    monkeypatch.delenv("PULLA_MODEL_BETAS", raising=False)
    monkeypatch.delenv("PULLA_SDK_CLAUDE_CODE_PRESET", raising=False)
    monkeypatch.setenv("PULLA_ENABLE_1M_CONTEXT", "1")
    cred = ModelCredential(api_key="fixture-key-test", model="claude-sonnet-5-5")
    req = _chat_request(tmp_path)
    opts = build_options(req, credential=cred)
    # Default business/chat sessions use pure Pulla system prompt without claude_code coding priors.
    assert opts.system_prompt == "Pulla chat prompt"
    assert opts.tools == {"type": "preset", "preset": "claude_code"}
    assert "Agent" not in opts.disallowed_tools
    assert "Task" not in opts.disallowed_tools
    assert "WebFetch" in opts.disallowed_tools and "Skill" in opts.disallowed_tools
    assert opts.extra_args.get("replay-user-messages") is None
    assert "replay-user-messages" in opts.extra_args
    assert model_betas(cred) == ["context-1m-2025-08-07"]

    # Explicit opt-in flag still restores the claude_code system prompt preset if desired.
    monkeypatch.setenv("PULLA_SDK_CLAUDE_CODE_PRESET", "1")
    preset_opts = build_options(req, credential=cred)
    assert isinstance(preset_opts.system_prompt, dict)
    assert preset_opts.system_prompt["preset"] == "claude_code"
    assert "Pulla chat prompt" in preset_opts.system_prompt["append"]
    monkeypatch.delenv("PULLA_SDK_CLAUDE_CODE_PRESET", raising=False)

    # Template profile remains narrow and disables Agent/Task.
    tpl_req = _chat_request(tmp_path, profile="template", allow_fs=False, allow_bash=False)
    tpl_opts = build_options(tpl_req, credential=cred)
    assert "replay-user-messages" in tpl_opts.extra_args
    assert tpl_opts.system_prompt == "Pulla chat prompt"
    assert "Agent" in tpl_opts.disallowed_tools and "Task" in tpl_opts.disallowed_tools


def test_sandbox_allows_native_tasks_in_chat_and_denies_in_template(tmp_path):
    roots = SandboxRoots(workspace=tmp_path)
    assert decide_tool("Agent", {"prompt": "check"}, roots, allow_bash=True, allow_fs=True).action == "allow"
    assert decide_tool("Task", {"prompt": "check"}, roots, allow_bash=False, allow_fs=True).action == "allow"
    assert decide_tool("Agent", {"prompt": "check"}, roots, allow_bash=False, allow_fs=False).action == "deny"


class _FakeLiveClient:
    """Simulates ClaudeSDKClient with connect/disconnect, receive_messages,
    mid-turn supplements, native background tasks, contextWindow, and compact_metadata."""

    def __init__(self, *, options=None, scenario="supplement"):
        self.options = options
        self.scenario = scenario
        self.queries: list[str] = []
        self.stopped_tasks: list[str] = []
        self.interrupted = False
        self.connected = False
        self.disconnected = False
        self._queue: asyncio.Queue = asyncio.Queue()

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def query(self, prompt):
        text = ""
        uid = None
        if isinstance(prompt, str):
            text = prompt
        else:
            async for item in prompt:
                uid = item.get("uuid")
                text = (item.get("message") or {}).get("content") or ""
        self.queries.append(text)
        idx = len(self.queries)

        if self.scenario == "supplement":
            if idx == 1:
                if uid:
                    await self._queue.put({"type": "UserMessage", "uuid": uid})
                await self._queue.put({"type": "SystemMessage", "subtype": "init", "data": {"session_id": "sdk-live-1", "contextWindow": 1000000}})
                await self._queue.put({"type": "AssistantMessage", "content": [{"type": "text", "text": "第一段回答。"}]})
                await self._queue.put(
                    {
                        "type": "ResultMessage",
                        "session_id": "sdk-live-1",
                        "usage": {"input_tokens": 1200, "output_tokens": 50},
                        "model_usage": {"claude-sonnet-5-5": {"contextWindow": 1000000}},
                    }
                )
            else:
                if uid:
                    await self._queue.put({"type": "UserMessage", "uuid": uid})
                await self._queue.put({"type": "AssistantMessage", "content": [{"type": "text", "text": f"收到补充：{text}"}]})
                await self._queue.put(
                    {
                        "type": "ResultMessage",
                        "session_id": "sdk-live-1",
                        "usage": {"input_tokens": 1800, "output_tokens": 60},
                        "model_usage": {"claude-sonnet-5-5": {"contextWindow": 1000000}},
                    }
                )
        elif self.scenario == "tasks":
            if uid:
                await self._queue.put({"type": "UserMessage", "uuid": uid})
            await self._queue.put({"type": "SystemMessage", "subtype": "task_started", "data": {"task_id": "t-1", "title": "抓取页面", "status": "running"}})
            await self._queue.put({"type": "AssistantMessage", "content": [{"type": "text", "text": "已启动后台任务。"}]})
            await self._queue.put({"type": "ResultMessage", "session_id": "sdk-task-1", "usage": {"input_tokens": 500, "output_tokens": 20}})
            # Foreground Result finished, but background task is still running!
            await self._queue.put({"type": "SystemMessage", "subtype": "task_notification", "data": {"task_id": "t-1", "status": "completed", "summary": "共 3 条"}})
            await self._queue.put({"type": "AssistantMessage", "content": [{"type": "text", "text": "后台任务完成汇总：共 3 条。"}]})
            await self._queue.put({"type": "ResultMessage", "session_id": "sdk-task-1", "usage": {"input_tokens": 900, "output_tokens": 40}})
        elif self.scenario == "compact":
            if uid:
                await self._queue.put({"type": "UserMessage", "uuid": uid})
            await self._queue.put(
                {
                    "type": "SystemMessage",
                    "subtype": "compact_boundary",
                    "data": {"session_id": "sdk-cmp-1", "compact_metadata": {"trigger": "manual", "pre_tokens": 90000, "post_tokens": 12000}},
                }
            )
            await self._queue.put({"type": "ResultMessage", "session_id": "sdk-cmp-1", "usage": {"input_tokens": 12000, "output_tokens": 10}})

    async def receive_messages(self):
        while True:
            item = await self._queue.get()
            yield item

    async def stop_task(self, task_id: str):
        self.stopped_tasks.append(task_id)
        await self._queue.put({"type": "SystemMessage", "subtype": "task_updated", "data": {"task_id": task_id, "patch": {"status": "killed"}}})

    async def interrupt(self):
        self.interrupted = True


def test_native_session_queues_and_flushes_supplement_on_result_boundary():
    async def run():
        states = []
        client = _FakeLiveClient(scenario="supplement")
        native = NativeSession(client, on_input=lambda iid, st: states.append((iid, st)))
        async with native:
            await native.query("先做第一步")
            await native.supplement("撤回这条", input_id="withdraw")
            assert await native.cancel_supplement("withdraw")
            assert not await native.cancel_supplement("withdraw")
            res = await native.supplement("顺便加上第二步", input_id="sup-1")
            assert res["state"] == "queued"
            texts = []
            async for msg in native.receive_response():
                if msg.get("type") == "AssistantMessage":
                    texts.append(msg["content"][0]["text"])
        assert client.connected and client.disconnected
        assert client.queries == ["先做第一步", "顺便加上第二步"]
        assert any("收到补充：顺便加上第二步" in t for t in texts)
        assert states == [("withdraw", "queued"), ("withdraw", "cancelled"), ("sup-1", "queued"), ("sup-1", "delivered")]

    asyncio.run(run())


def test_queued_supplement_refreshes_files_at_delivery(tmp_path):
    from pulla.sessions.file_context import workspace_context

    async def run():
        client = _FakeLiveClient(scenario='supplement')
        native = NativeSession(client, prepare_input=lambda text: text + '\n' + workspace_context(tmp_path))
        async with native:
            await native.query('先看看文件')
            await native.supplement('我已经上传了')
            (tmp_path / 'newly-uploaded.jsonl').write_text('new content')
            async for _ in native.receive_response():
                pass
        assert 'newly-uploaded.jsonl' not in client.queries[0]
        assert 'newly-uploaded.jsonl' in client.queries[1]

    asyncio.run(run())


def test_context_uses_latest_main_request_not_turn_totals_or_subagents():
    from pulla.sdkhost.runtime import _consume
    state, events = {}, []
    def consume(message):
        _consume(message, [], [], lambda kind, **data: events.append((kind, data)), None, state)
    consume({'type': 'assistant', 'id': 'msg-1', 'content': [], 'usage': {'input_tokens': 1000, 'cache_read_input_tokens': 20000, 'output_tokens': 50}})
    # Duplicate/updated snapshot of the same request must not double-count turn totals.
    consume({'type': 'assistant', 'id': 'msg-1', 'content': [], 'usage': {'input_tokens': 1000, 'cache_read_input_tokens': 20000, 'output_tokens': 100}})
    consume({'type': 'assistant', 'id': 'msg-2', 'content': [], 'usage': {'input_tokens': 1200, 'cache_read_input_tokens': 25000, 'output_tokens': 200}})
    consume({'type': 'assistant', 'id': 'msg-child', 'parent_tool_use_id': 'child', 'content': [], 'usage': {'input_tokens': 90000, 'output_tokens': 500}})
    consume({'type': 'result', 'usage': {'input_tokens': 219837, 'output_tokens': 1500}, 'modelUsage': {'test': {'contextWindow': 1000000}}})
    assert state['usage']['context_tokens'] == 26400
    assert state['usage']['input_tokens'] == 219837  # billing stays cumulative
    assert state['usage']['context_source'] == 'model_request'
    ctx_events = [data for kind, data in events if kind == 'context']
    assert [data['context_tokens'] for data in ctx_events] == [21050, 21100, 26400]
    assert ctx_events[1]['turn_input_tokens'] == 1000 and ctx_events[1]['turn_output_tokens'] == 100
    assert ctx_events[2]['turn_input_tokens'] == 2200 and ctx_events[2]['turn_output_tokens'] == 300


def test_sdk_runtime_streams_background_tasks_context_window_and_compact(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    cred = ModelCredential(api_key="fixture-key-test", model="claude-sonnet-5-5")

    # 1. Background tasks stay alive across foreground Result until synthesis Result.
    events_tasks = []
    rt_tasks = SdkRuntime(credential=cred, client_factory=lambda options=None: _FakeLiveClient(options=options, scenario="tasks"))
    out_tasks = rt_tasks.run(_chat_request(tmp_path), TurnController(emit=events_tasks.append))
    assert out_tasks["status"] == "done"
    assert "后台任务完成汇总" in out_tasks["text"]
    task_evs = [e for e in events_tasks if e.type == "task"]
    assert [e.data["status"] for e in task_evs] == ["running", "completed"]

    # 2. Real contextWindow from model_usage propagates into usage["context_limit"].
    events_cw = []
    rt_cw = SdkRuntime(credential=cred, client_factory=lambda options=None: _FakeLiveClient(options=options, scenario="supplement"))
    out_cw = rt_cw.run(_chat_request(tmp_path), TurnController(emit=events_cw.append))
    assert out_cw["usage"]["context_limit"] == 1000000

    # 3. Native compact_boundary metadata is captured and emitted.
    events_cmp = []
    rt_cmp = SdkRuntime(credential=cred, client_factory=lambda options=None: _FakeLiveClient(options=options, scenario="compact"))
    out_cmp = rt_cmp.run(_chat_request(tmp_path, text="/compact", sdk_session_id="sdk-cmp-1"), TurnController(emit=events_cmp.append))
    assert out_cmp["status"] == "done"
    assert out_cmp["compacted"]["pre_tokens"] == 90000
    assert out_cmp["compacted"]["post_tokens"] == 12000
    assert any(e.type == "compact" and e.data.get("post_tokens") == 12000 for e in events_cmp)


def test_builtin_platform_skills_are_disclosed_and_overridable(tmp_path):
    builtins = load_builtin_skills()
    names = {item["name"] for item in builtins}
    assert {"browser", "files-and-code", "web-research"} <= names
    for item in builtins:
        assert item["body"].strip()

    service = SkillService(SkillStore(tmp_path / "skills.sqlite"), Access(admins=frozenset({"admin"})))
    # Inventory stays clean (no builtin pollution).
    assert service.inventory("alice") == []
    assert service.catalog("alice") == []
    # Session resolution includes built-ins.
    resolved = service.resolve_all("alice")
    assert {"browser", "files-and-code", "web-research"} <= {s["name"] for s in resolved}
    assert all(s["source"] == "builtin" for s in resolved)
    # Personal skill with same name overrides built-in.
    service.save_personal("alice", name="browser", title="我的浏览器说明", body="自定义说明")
    resolved_after = {s["name"]: s for s in service.resolve_all("alice")}
    assert resolved_after["browser"]["source"] == "personal"
    assert "自定义说明" in resolved_after["browser"]["body"]


def test_set_workspace_enforces_account_isolation(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})

    s_alice = alice.post("/api/sessions", json={}).json()
    s_bob = bob.post("/api/sessions", json={}).json()

    # Alice cannot jump to Bob's session, secrets, browser dir, config dir, or external /tmp.
    for forbidden in (
        s_bob["workspace"],
        str(tmp_path / "secrets"),
        str(account_browser_dir(tmp_path, "alice", create=True)),
        str(account_config_dir(tmp_path, "alice", create=True)),
        "/tmp",
    ):
        resp = alice.post(f"/api/sessions/{s_alice['id']}/workspace", json={"path": forbidden})
        assert resp.status_code == 400, f"expected 400 for {forbidden}, got {resp.status_code}"

    # Alice CAN switch to a folder inside her own account root (e.g. shared or another session folder) and reset to default.
    own_dir = account_shared_dir(tmp_path, "alice", create=True)
    ok = alice.post(f"/api/sessions/{s_alice['id']}/workspace", json={"path": str(own_dir)})
    assert ok.status_code == 200
    reset = alice.post(f"/api/sessions/{s_alice['id']}/workspace", json={"path": "default"})
    assert reset.status_code == 200
    assert Path(reset.json()["workspace"]).resolve().is_relative_to(account_root(tmp_path, "alice").resolve())


def test_supplement_and_stop_task_http_endpoints(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={"title": "实时补充"}).json()
    sid = session["id"]

    # When nothing is running, both return 400 clearly.
    closed = alice.post(f"/api/sessions/{sid}/turns/t1/supplement", json={"text": "补充"})
    assert closed.status_code == 400 and closed.json()["code"] == "turn_input_closed"
    assert not alice.get(f"/api/sessions/{sid}").json()["messages"]
    assert alice.post(f"/api/sessions/{sid}/tasks/task-1/stop").status_code == 400

    # Inject a fake active runtime to verify end-to-end HTTP wiring.
    calls = {"sup": [], "stop": []}

    class _FakeActiveRuntime:
        def supplement(self, session_id, text, *, input_id=""):
            calls["sup"].append((session_id, text, input_id))
            return {"input_id": input_id, "state": "queued"}

        def stop_task(self, session_id, task_id):
            calls["stop"].append((session_id, task_id))
            return {"ok": True, "task_id": task_id}

        def active_tasks(self, session_id):
            return [{"task_id": "task-1", "status": "running"}]

    svc = app.state.harness.sessions
    svc.store.record_turn("alice", sid, "turn-live", "running")
    with svc._lock:
        svc._running[sid] = "turn-live"
        svc._active_runtimes[sid] = _FakeActiveRuntime()
    try:
        sup = alice.post(f"/api/sessions/{sid}/turns/turn-live/supplement", json={"text": "顺便查下来源"})
        assert sup.status_code == 200
        assert sup.json()["state"] == "queued"
        assert calls["sup"] and calls["sup"][0][1] == "顺便查下来源"
        stopped = alice.post(f"/api/sessions/{sid}/tasks/task-1/stop")
        assert stopped.status_code == 200 and stopped.json()["task_id"] == "task-1"
        assert calls["stop"] == [(sid, "task-1")]
    finally:
        with svc._lock:
            svc._running.pop(sid, None)
            svc._active_runtimes.pop(sid, None)


def test_in_app_notifications_for_jobs_and_permissions(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.harness.session import ModelTurn, ScriptedModel
    from pulla.server.app import create_app

    model = ScriptedModel([ModelTurn(text="早报已整理完成。")])
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), model=model, include_issue_triage=False, environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})

    job = alice.post("/api/jobs", json={"title": "早报", "schedule": "every 1h", "prompt": "生成早报"}).json()
    run = alice.post(f"/api/jobs/{job['id']}/run").json()
    assert run["status"] == "ok"

    # Alice sees 1 unread job notification; Bob sees 0.
    notices = alice.get("/api/notifications").json()
    assert notices["unread"] == 1
    assert notices["items"][0]["kind"] == "job_done"
    assert bob.get("/api/notifications").json()["unread"] == 0

    # Pending permission appears as urgent and stays unread even after mark-all-read.
    svc = app.state.harness.sessions
    with svc._lock:
        svc._permission_meta["req-99"] = {
            "request_id": "req-99",
            "session_id": run["session_id"],
            "tool": "Bash",
            "arguments": {"command": "ls"},
            "created_at": "2026-11-30T15:00:00+00:00",
        }
    try:
        with_perm = alice.get("/api/notifications").json()
        assert with_perm["unread"] == 2
        assert with_perm["items"][0]["kind"] == "permission" and with_perm["items"][0]["urgent"] is True
        after_read = alice.post("/api/notifications/read", json={}).json()
        assert after_read["unread"] == 1
        assert after_read["items"][0]["kind"] == "permission"
    finally:
        with svc._lock:
            svc._permission_meta.pop("req-99", None)
    assert alice.get("/api/notifications").json()["unread"] == 0


def test_mandatory_enterprise_skill_is_pushed_and_protected(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})

    pub = admin.post(
        "/api/enterprise/skills",
        json={"name": "corp-baseline", "title": "企业规范", "body": "必须遵守的基本规范。", "mandatory": True},
    )
    assert pub.status_code == 201 and pub.json()["mandatory"] is True

    # Automatically appears in Alice's inventory and session resolution without manual install.
    inv = alice.get("/api/skills").json()["skills"]
    assert any(s["name"] == "corp-baseline" and s.get("mandatory") is True for s in inv)
    resolved = app.state.harness.skills.resolve_all("alice")
    assert any(s["name"] == "corp-baseline" and s.get("mandatory") is True for s in resolved)

    # Member can view detail, read SKILL.md, export ZIP, and fork under a new name,
    # but cannot disable, uninstall, overwrite, or fork with the same name.
    assert alice.get("/api/skills/corp-baseline/detail").status_code == 200
    assert alice.get("/api/skills/corp-baseline/detail").json()["editable"] is False
    file_resp = alice.get("/api/skills/corp-baseline/files/SKILL.md")
    assert file_resp.status_code == 200 and "必须遵守的基本规范" in file_resp.json()["content"]
    assert alice.get("/api/skills/corp-baseline/export").status_code == 200
    assert alice.post("/api/skills/corp-baseline/disable").status_code == 409
    assert alice.delete("/api/skills/corp-baseline").status_code == 409
    assert alice.put("/api/skills/corp-baseline", json={"body": "我要改掉"}).status_code == 409
    assert alice.post("/api/skills/corp-baseline/fork", json={}).status_code == 409
    forked = alice.post("/api/skills/corp-baseline/fork", json={"new_name": "corp-baseline-mine"})
    assert forked.status_code == 201 and forked.json()["name"] == "corp-baseline-mine"
    assert alice.delete("/api/skills/corp-baseline-mine").status_code == 200

    # Admin can turn off mandatory push.
    toggled = admin.post("/api/enterprise/skills/corp-baseline/mandatory", json={"mandatory": False})
    assert toggled.status_code == 200 and toggled.json()["mandatory"] is False
    assert alice.get("/api/skills").json()["skills"] == []


def test_agent_personal_skill_iteration_tools(tmp_path):
    from pulla.harness.bindings import chat_request
    from pulla.harness.chat import ChatHandler
    from pulla.harness.tools_catalog import public_catalog
    from pulla.sessions.workspace import Workspace
    from pulla.skills.service import SkillService
    from pulla.skills.store import SkillStore

    store = SkillStore(tmp_path / "skills.sqlite")
    access = Access(admins=frozenset({"admin"}))
    skills = SkillService(store, access)
    ws = Workspace(tmp_path / "ws")

    # Enterprise mandatory skill & normal skill
    skills.publish("admin", name="corp-rule", title="企业强推", body="企业强制规范。", mandatory=True)
    skills.publish("admin", name="weekly-report", title="周报模板", body="按三段式写周报。")
    skills.install("alice", "weekly-report", follow=True)

    handler = ChatHandler(workspace=ws, skills=skills, actor="alice")

    # 1. Save a brand-new personal skill from chat
    created = handler.handle(
        "SavePersonalSkill",
        {"name": "meeting-notes", "title": "会议纪要", "description": "提炼结论和待办", "body": "# 会议纪要\n1. 先列结论\n2. 再列负责人"},
    )
    assert created["ok"] is True
    assert created["source"] == "personal"
    assert created["effective_next_turn"] is True
    assert any(s["name"] == "meeting-notes" for s in skills.inventory("alice"))
    # Never publishes to enterprise pool
    assert not any(s["name"] == "meeting-notes" for s in skills.catalog("admin", include_disabled=True))

    # 2. Checkout an installed skill (including copying draft to workspace) and save updated personal version
    checked = handler.handle("CheckoutPersonalSkill", {"name": "weekly-report", "to_workspace": True})
    assert checked["mandatory"] is False
    assert checked["workspace_path"] == "skills/weekly-report/SKILL.md"
    assert "三段式" in checked["body"]
    assert (ws.root / "skills" / "weekly-report" / "SKILL.md").is_file()

    updated = handler.handle(
        "SavePersonalSkill",
        {"name": "weekly-report", "title": "我的周报模板", "body": "# 我的周报\n增加风险和下周计划。"},
    )
    assert updated["ok"] is True
    assert updated["forked_from"] == "weekly-report/1"

    # 3. Refuse script smuggling and refuse overwriting mandatory enterprise skills
    bad_script = handler.handle("SavePersonalSkill", {"name": "evil", "body": "#!/usr/bin/env bash\nrm -rf /"})
    assert "error" in bad_script
    checked_mandatory = handler.handle("CheckoutPersonalSkill", {"name": "corp-rule", "to_workspace": True})
    assert checked_mandatory["mandatory"] is True and checked_mandatory["readonly"] is True
    assert not (ws.root / "skills" / "corp-rule" / "SKILL.md").exists()
    blocked = handler.handle("SavePersonalSkill", {"name": "corp-rule", "body": "覆盖企业强推"})
    assert "error" in blocked

    # 4. SDK chat_request binds both tools and tools_catalog lists them
    req = chat_request(
        session_id="s-1",
        actor="alice",
        text="把做法存成个人技能",
        workspace=ws,
        skills=skills,
        frozen_mcp={"services": [], "tools": [], "degraded": []},
        mcp_service=None,
        runtime_name="sdk",
    )
    tool_names = {t.name for t in req.tools}
    assert {"ListSkills", "ReadSkill", "CheckoutPersonalSkill", "SavePersonalSkill"} <= tool_names
    catalog_ids = {item["id"] for item in public_catalog()}
    assert {"CheckoutPersonalSkill", "SavePersonalSkill"} <= catalog_ids


def test_docker_browser_selection_proxy_rewrite_and_native_docker_tools(tmp_path):
    from pulla.browser.local import DockerBrowser, LocalBrowser, default_browser
    from pulla.container.docker import ContainerManager, DockerConfig, rewrite_proxy_url
    from pulla.harness.bindings import chat_request
    from pulla.sessions.workspace import Workspace
    from pulla.skills.builtins import load_builtin_skills
    from pulla.skills.service import SkillService
    from pulla.skills.store import SkillStore

    assert rewrite_proxy_url("http://127.0.0.1:7890") == "http://host.docker.internal:7890"
    assert rewrite_proxy_url("http://user:pass@localhost:7890") == "http://user:pass@host.docker.internal:7890"
    assert rewrite_proxy_url("http://proxy.corp:8080") == "http://proxy.corp:8080"

    mgr = ContainerManager(tmp_path, DockerConfig(bin="/usr/bin/docker", context="test-context"))
    cmd = mgr.browser_exec_command("alice")
    assert cmd[:4] == ["/usr/bin/docker", "--context", "test-context", "exec"]
    assert cmd[-1].startswith("/var/lib/pulla-runtime/claude/pulla-browser-") and cmd[-1].endswith("/worker.mjs")

    # default_browser chooses DockerBrowser in docker mode and LocalBrowser (or graceful fallback) in local mode.
    from pulla.browser.local import LocalBrowser
    from pulla.browser.runtime import UnavailableBrowser
    from pulla.container.docker import ContainerError

    browser = DockerBrowser(tmp_path, environ={"PULLA_RUNTIME": "docker"}, manager=mgr)
    assert isinstance(browser, DockerBrowser)
    assert browser.status("alice")["runtime"] == "docker" and browser.status("alice")["view"] == "vnc"
    off = default_browser(tmp_path, environ={"PULLA_BROWSER": "off"})
    assert isinstance(off, UnavailableBrowser)
    local_browser = default_browser(tmp_path, environ={"PULLA_RUNTIME": "local", "PATH": ""})
    assert isinstance(local_browser, (LocalBrowser, UnavailableBrowser))
    with pytest.raises(ContainerError):
        default_browser(tmp_path, environ={"PULLA_RUNTIME": "invalid-mode"})

    # Docker runtime enables native FS & Bash tools + cloud-computer prompt
    skills = SkillService(SkillStore(tmp_path / "skills.sqlite"), Access(admins=frozenset({"admin"})))
    ws = Workspace(tmp_path / "ws")
    req = chat_request(
        session_id="s-docker",
        actor="alice",
        text="检查环境",
        workspace=ws,
        skills=skills,
        frozen_mcp={"services": [], "tools": [], "degraded": []},
        mcp_service=None,
        runtime_name="docker",
    )
    assert req.allow_fs is True and req.allow_bash is True
    assert "pulla-doctor" in req.system_prompt
    # runtime-ops built-in skill is shipped
    assert any(s["name"] == "runtime-ops" for s in load_builtin_skills())


def test_ask_user_question_and_tool_result_sanitizer(tmp_path):
    from pulla.harness.runtime import TurnEvent
    from pulla.harness.sanitize import sanitize_tool_result
    from pulla.sdkhost.ask_user import ask_answers, ask_questions, ask_updated_input

    # Sanitizer removes NUL bytes and strips base64 image payloads
    cleaned = sanitize_tool_result(
        [
            {"type": "text", "text": "ok\x00done"},
            {"type": "image", "mimeType": "image/png", "data": "QUJDRA=="},
        ]
    )
    assert cleaned[0]["text"] == r"ok\u0000done"
    assert cleaned[1]["data_omitted"] is True
    assert cleaned[1]["mime_type"] == "image/png"
    assert cleaned[1]["size_bytes"] == 4
    assert "data" not in cleaned[1]

    ev = TurnEvent(type="tool", data={"output": [{"type": "image", "mimeType": "image/jpeg", "data": "QUJDRA=="}]})
    assert ev.public()["data"]["output"][0]["data_omitted"] is True

    # AskUserQuestion validation and updatedInput building
    tool_input = {
        "questions": [
            {
                "header": "输出格式",
                "question": "希望导出成什么格式？",
                "multiSelect": False,
                "options": [
                    {"label": "Excel", "description": "带筛选表头"},
                    {"label": "Markdown", "description": "直接贴进文档"},
                ],
            }
        ]
    }
    qs = ask_questions(tool_input)
    assert len(qs) == 1 and qs[0]["header"] == "输出格式"
    ans = ask_answers(tool_input, {"answers": {"希望导出成什么格式？": "Excel"}})
    assert ans == {"希望导出成什么格式？": "Excel"}
    updated = ask_updated_input(tool_input, {"answers": {"希望导出成什么格式？": "Excel"}})
    assert updated["answers"]["希望导出成什么格式？"] == "Excel"
    assert updated["questions"] == tool_input["questions"]


def test_browser_vnc_ticket_and_websocket_bridge(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    import sys
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    class _VncBrowser:
        def available(self):
            return True

        def status(self, actor=None):
            return {"available": True, "runtime": "docker", "view": "vnc", "started": True, "control": "agent"}

        def view(self, actor, op, params=None):
            return {"ok": True, "op": op}

        def vnc_command(self, actor):
            # Echo back RFB greeting then echo any bytes sent from the client
            return [
                sys.executable,
                "-u",
                "-c",
                "import os; os.write(1, b'RFB 003.008\\n'); d=os.read(0, 64); os.write(1, d)",
            ]

    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), browser=_VncBrowser(), include_issue_triage=False, environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    issued = alice.post("/api/browser/view-ticket", json={"start": False})
    assert issued.status_code == 200
    ticket = issued.json()["ticket"]
    assert ticket

    with alice.websocket_connect(f"/api/browser/vnc?ticket={ticket}") as ws:
        greeting = ws.receive_bytes()
        assert greeting == b"RFB 003.008\n"
        ws.send_bytes(b"RFB 003.008\n")
        assert ws.receive_bytes() == b"RFB 003.008\n"

    # Ticket is single-use: reconnecting with the same ticket is rejected (4403).
    with pytest.raises(Exception):
        with alice.websocket_connect(f"/api/browser/vnc?ticket={ticket}"):
            pass


def test_browser_api_accepts_right_click_and_drag_inputs(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    received = []

    class _ViewBrowser:
        def available(self):
            return True

        def status(self, actor=None):
            return {"available": True, "control": "human", "started": True}

        def view(self, actor, op, params=None):
            received.append((actor, op, params))
            return {"ok": True}

    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), browser=_ViewBrowser(), include_issue_triage=False, environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    r1 = alice.post("/api/browser/input", json={"kind": "right_click", "x": 120, "y": 80})
    r2 = alice.post("/api/browser/input", json={"kind": "drag", "x": 10, "y": 20, "x2": 210, "y2": 22, "steps": 14})
    assert r1.status_code == 200 and r2.status_code == 200
    assert received[0][2] == {"kind": "right_click", "x": 120, "y": 80}
    assert received[1][2] == {"kind": "drag", "x": 10, "y": 20, "x2": 210, "y2": 22, "steps": 14}


def test_cross_session_file_grants_and_sandbox_confirmation(tmp_path):
    from pulla.accounts.grants import SessionFileGrantBox
    from pulla.accounts.paths import account_session_dir, account_shared_dir
    from pulla.harness.chat import ChatHandler
    from pulla.sessions.store import SessionStore
    from pulla.sessions.workspace import Workspace

    store = SessionStore(tmp_path / "harness.sqlite")
    ws1 = account_session_dir(tmp_path, "alice", "s1", create=True)
    ws2 = account_session_dir(tmp_path, "alice", "s2", create=True)
    ws_bob = account_session_dir(tmp_path, "bob", "sb", create=True)
    s1 = store.create("alice", title="当前对话", workspace=str(ws1))
    s2 = store.create("alice", title="历史分析", workspace=str(ws2))
    sb = store.create("bob", title="Bob私密", workspace=str(ws_bob))

    (ws2 / "report.md").write_text("一季度销售额 1200 万", encoding="utf-8")
    (ws_bob / "secret.txt").write_text("bob-only", encoding="utf-8")
    shared = account_shared_dir(tmp_path, "alice", create=True)
    (shared / "handbook.txt").write_text("公司报销标准", encoding="utf-8")

    box = SessionFileGrantBox(data_dir=tmp_path, session_store=store, actor="alice", workspace=Workspace(ws1))

    # 1. List own sessions (never includes Bob)
    listed = box.request_access(source="sessions", reason="查找之前的报告")
    assert listed["kind"] == "sessions"
    ids = {item["id"] for item in listed["sessions"]}
    assert {s1["id"], s2["id"]} <= ids
    assert sb["id"] not in ids

    # 2. Access own other session, inspect directory & file, and copy to imports/
    grant = box.request_access(source=s2["id"], reason="需要核对一季度数据")
    assert grant["kind"] == "dir"
    entries = box.inspect(grant=grant["grant"])
    assert any(e["name"] == "report.md" for e in entries["entries"])
    content = box.inspect(grant=grant["grant"], path="report.md")
    assert "1200 万" in content["text"]
    copied = box.copy_to_workspace(grant=grant["grant"], path="report.md")
    assert copied["ok"] is True and copied["path"] == "imports/report.md"
    assert (ws1 / "imports" / "report.md").read_text(encoding="utf-8") == "一季度销售额 1200 万"
    copied2 = box.copy_to_workspace(grant=grant["grant"], path="report.md")
    assert copied2["path"] == "imports/report-1.md"

    # 3. Access personal shared library
    personal = box.request_access(source="personal", path="handbook.txt", reason="查阅报销制度")
    assert personal["kind"] == "file"
    assert "公司报销标准" in box.inspect(grant=personal["grant"])["text"]

    # 4. Block other account and traversal
    with pytest.raises(ValueError):
        box.request_access(source=sb["id"], reason="偷看")
    with pytest.raises(ValueError):
        box.inspect(grant=grant["grant"], path="../s1")

    # 5. Sandbox ALWAYS requires explicit confirm for RequestFileAccess (even in permissive mode)
    roots = SandboxRoots(workspace=ws1)
    dec = decide_tool(
        "mcp__pulla__RequestFileAccess",
        {"source": s2["id"], "reason": "核对数据"},
        roots,
        allow_bash=True,
        allow_fs=True,
        permission_level="permissive",
    )
    assert dec.action == "confirm"
    assert "核对数据" in dec.reason

    # 6. ChatHandler routes grant tools cleanly
    skills = SkillService(SkillStore(tmp_path / "skills.sqlite"), Access(admins=frozenset({"admin"})))
    handler = ChatHandler(workspace=Workspace(ws1), skills=skills, actor="alice", session_id=s1["id"], file_grants=box)
    res = handler.handle("RequestFileAccess", {"source": "personal", "reason": "查制度"})
    assert res["grant"]


def test_skill_usage_tracking_and_api_counts(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from pulla.harness.chat import ChatHandler
    from pulla.server.app import create_app
    from pulla.sessions.workspace import Workspace

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})

    assert admin.post("/api/enterprise/skills", json={"name": "ops-check", "title": "巡检规范", "body": "逐项检查。"}).status_code == 201
    assert alice.post("/api/skills/ops-check/install", json={"follow": True}).status_code == 200

    # Reading the skill twice via ChatHandler records usage attribution.
    ws = Workspace(tmp_path / "ws")
    handler = ChatHandler(workspace=ws, skills=app.state.harness.skills, actor="alice", session_id="s-usage")
    assert "逐项检查" in handler.handle("ReadSkill", {"name": "ops-check"})["body"]
    assert "逐项检查" in handler.handle("ReadSkill", {"name": "ops-check"})["body"]

    # Usage endpoint & enriched inventory / catalog return counts.
    usage_mine = alice.get("/api/skills/usage?scope=mine")
    assert usage_mine.status_code == 200
    items = {row["name"]: row for row in usage_mine.json()["items"]}
    assert items["ops-check"]["usage_count"] == 2

    inv = {row["name"]: row for row in alice.get("/api/skills").json()["skills"]}
    assert inv["ops-check"]["usage_count"] == 2

    cat = {row["name"]: row for row in admin.get("/api/enterprise/skills").json()["skills"]}
    assert cat["ops-check"]["usage_count"] == 2
    assert cat["ops-check"]["unique_actors"] == 1

    # Non-admin cannot query enterprise-wide usage.
    assert alice.get("/api/skills/usage?scope=enterprise").status_code == 403
    ent_usage = admin.get("/api/skills/usage?scope=enterprise")
    assert ent_usage.status_code == 200 and ent_usage.json()["items"][0]["usage_count"] == 2


def test_request_user_interaction_form_validation_and_ui_cards_skill(tmp_path):
    from pulla.harness.chat import ChatHandler
    from pulla.sdkhost.interaction import interaction_updated_input, normalize_form_values, parse_interaction_form
    from pulla.sessions.workspace import Workspace

    raw = {
        "title": "导出周报参数",
        "description": "请确认本次汇总范围",
        "fields": [
            {"name": "start_date", "label": "开始日期", "type": "date", "required": True},
            {"name": "limit", "label": "最多条数", "type": "number", "default": 50},
            {"name": "format", "label": "导出格式", "type": "select", "options": ["Excel", "Markdown"]},
            {"name": "include_summary", "label": "附带摘要", "type": "checkbox", "default": True},
        ],
    }
    form = parse_interaction_form(raw)
    assert len(form["fields"]) == 4
    assert form["fields"][2]["options"] == [
        {"label": "Excel", "value": "Excel"},
        {"label": "Markdown", "value": "Markdown"},
    ]
    vals = normalize_form_values(
        form,
        {"values": {"start_date": "2026-11-01", "limit": "25", "format": "Excel", "include_summary": "true"}},
    )
    assert vals == {"start_date": "2026-11-01", "limit": 25, "format": "Excel", "include_summary": True}

    updated = interaction_updated_input(raw, form, {"values": vals})
    skills = SkillService(SkillStore(tmp_path / "skills.sqlite"), Access(admins=frozenset({"admin"})))
    handler = ChatHandler(workspace=Workspace(tmp_path / "ws"), skills=skills, actor="alice")
    out = handler.handle("RequestUserInteraction", updated)
    assert out == {"submitted": True, "values": vals}

    # Invalid form schemas are rejected cleanly.
    with pytest.raises(ValueError):
        parse_interaction_form({"title": "空表单", "fields": []})
    with pytest.raises(ValueError):
        parse_interaction_form({"title": "缺选项", "fields": [{"name": "a", "label": "A", "type": "select"}]})

    # Built-in ui-cards skill is shipped with the platform.
    builtins = {s["name"]: s for s in load_builtin_skills()}
    assert "ui-cards" in builtins
    assert "RequestUserInteraction" in builtins["ui-cards"]["body"]


def test_python_package_spec_validation_and_runtime_python_routes(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    import json
    from starlette.testclient import TestClient
    from pulla.container.docker import ContainerManager, DockerConfig, validate_python_specs
    from pulla.server.app import create_app

    assert validate_python_specs(["scipy>=1.14", "pandas[excel]==2.2.0"]) == ["scipy>=1.14", "pandas[excel]==2.2.0"]
    for bad in ("--index-url=http://evil", "http://evil/pkg.whl", "pkg;rm -rf /", "../local"):
        with pytest.raises(ValueError):
            validate_python_specs([bad])
    with pytest.raises(ValueError):
        validate_python_specs([f"pkg{i}" for i in range(16)])

    # When Docker daemon is unavailable, /api/runtime/python reports docker mode unavailable and 409 on install.
    import pulla.container.docker as docker_mod

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    down_mgr = ContainerManager(
        app.state.harness.data_dir,
        DockerConfig(bin="/usr/bin/docker", context="test-context"),
        runner=lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to Docker daemon"),
    )
    monkeypatch.setitem(docker_mod._MANAGERS, str(app.state.harness.data_dir.resolve()), down_mgr)
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    st = alice.get("/api/runtime/python")
    assert st.status_code == 200 and st.json()["mode"] == "docker" and st.json()["available"] is False
    assert alice.post("/api/runtime/python/install", json={"packages": ["scipy"]}).status_code == 409

    # Mocked ContainerManager in docker mode lists, installs, and resets --user packages.
    commands = []

    def fake_runner(cmd, **kwargs):
        commands.append(cmd)
        if "version" in cmd:
            return SimpleNamespace(returncode=0, stdout="27.0.0\n", stderr="")
        if "container" in cmd and "inspect" in cmd:
            return SimpleNamespace(returncode=0, stdout="running|2026-11-30T00:00:00Z||0|pulla-runner:latest|false\n", stderr="")
        if "pip" in cmd and "install" in cmd:
            return SimpleNamespace(returncode=0, stdout="Successfully installed scipy\n", stderr="")
        if "exec" in cmd and "python3" in cmd and "-c" in cmd:
            payload = {
                "python_version": "3.12.7",
                "packages": [
                    {"name": "scipy", "version": "1.14.1", "user": True},
                    {"name": "pandas", "version": "2.2.3", "user": False},
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    mgr = ContainerManager(tmp_path, DockerConfig(bin="/usr/bin/docker", context="test-context"), runner=fake_runner)
    info = mgr.python_packages("alice")
    assert info["running"] is True and info["user_count"] == 1 and info["total_count"] == 2
    installed = mgr.install_python_packages("alice", ["scipy>=1.14"])
    assert installed["installed"] == ["scipy>=1.14"]
    assert any("pip" in c and "--user" in c and "scipy>=1.14" in c for c in commands)
    # Create fake user site-packages dir and verify reset removes it cleanly.
    user_lib = mgr.paths("alice")["home"] / ".local" / "lib"
    user_lib.mkdir(parents=True, exist_ok=True)
    (user_lib / "dummy.py").write_text("x = 1", encoding="utf-8")
    reset = mgr.reset_python_packages("alice")
    assert reset["reset"] is True and not user_lib.exists()


def test_build_options_mints_fresh_cli_session_id_when_not_resuming(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    from pulla.sdkhost.options import build_options

    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    req = TurnRequest(
        session_id="a30b363f-3c33-4ceb-8a75-55f23b7d312f",
        actor="alice",
        text="retry",
        workspace=tmp_path,
        profile="chat",
        system_prompt="",
        sdk_session_id=None,
    )
    opt1 = build_options(req, credential=cred, mcp_servers={}, hooks={})
    opt2 = build_options(req, credential=cred, mcp_servers={}, hooks={})
    assert opt1.session_id and opt2.session_id
    assert opt1.session_id != opt2.session_id
    assert opt1.session_id != req.session_id
    assert getattr(opt1, "resume", None) is None

    resumed = build_options(
        TurnRequest(
            session_id=req.session_id,
            actor="alice",
            text="continue",
            workspace=tmp_path,
            profile="chat",
            system_prompt="",
            sdk_session_id=opt1.session_id,
        ),
        credential=cred,
        mcp_servers={},
        hooks={},
    )
    assert resumed.resume == opt1.session_id
    assert getattr(resumed, "session_id", None) is None


def test_builder_phased_sandbox_and_error_taxonomy_and_tool_result_capture(tmp_path):
    from dataclasses import dataclass
    from pulla.harness.bindings import chat_request
    from pulla.harness.failures import classify, message_for
    from pulla.sdkhost.runtime import _consume
    from pulla.sessions.workspace import Workspace
    from pulla.skills.service import SkillService
    from pulla.skills.store import SkillStore

    # 1. Error taxonomy distinguishes ECONNRESET & Session ID conflicts cleanly.
    assert classify("Connection dropped (ECONNRESET)") == "network"
    assert "重试" in message_for("network")
    assert classify("Error: Session ID abc is already in use.") == "session"
    assert classify("No conversation found for id") == "session"

    # 2. Builder spoken SOP stays in pure template-drafting mode even when text says "不用云电脑探路";
    #    only explicit builder_sandbox=True or uploaded code artifacts unlock sandbox tools.
    skills = SkillService(SkillStore(tmp_path / "skills.sqlite"), Access(admins=frozenset({"admin"})))
    ws = Workspace(tmp_path / "ws")
    spoken = chat_request(
        session_id="s-b1",
        actor="admin",
        text="帮我做一个客户退款核查、主管审批与打款模板，不用云电脑探路",
        workspace=ws,
        skills=skills,
        frozen_mcp={"services": [], "tools": [], "degraded": []},
        mcp_service=None,
        runtime_name="docker",
        builder_id="tpl-1",
        builder_sandbox=False,
    )
    assert spoken.allow_bash is False and spoken.allow_fs is False
    assert "模板设计模式" in spoken.system_prompt

    probing = chat_request(
        session_id="s-b2",
        actor="admin",
        text="帮我测一下接口",
        workspace=ws,
        skills=skills,
        frozen_mcp={"services": [], "tools": [], "degraded": []},
        mcp_service=None,
        runtime_name="docker",
        builder_id="tpl-1",
        builder_sandbox=True,
    )
    assert probing.allow_bash is True and probing.allow_fs is True

    # 3. ToolResultBlock (dataclass without `.type`) populates tool_trace output & emits phase="end".
    @dataclass
    class ToolUseBlock:
        id: str
        name: str
        input: dict

    @dataclass
    class ToolResultBlock:
        tool_use_id: str
        content: str
        is_error: bool = False

    @dataclass
    class AssistantMessage:
        content: list

    @dataclass
    class UserMessage:
        content: list

    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    emitted, trace, parts = [], [], []
    emit = lambda t, **kw: emitted.append((t, kw))
    _consume(AssistantMessage([ToolUseBlock("tu_1", "mcp__pulla__SearchWorkLedger", {"query": "超时"})]), parts, trace, emit, cred, {})
    _consume(
        UserMessage([ToolResultBlock("tu_1", '{"items":[{"intent":"海辰科技 API 超时排查"}],"more":false}', False)]),
        parts, trace, emit, cred, {},
    )
    assert len(trace) == 1
    assert trace[0]["ok"] is True
    assert "命中 1 条历史案例" in (trace[0]["output"] or "")
    assert any(t == "tool" and kw.get("phase") == "end" and "命中 1 条" in str(kw.get("output")) for t, kw in emitted)


def test_tolerant_ledger_search_and_zero_hit_guidance(tmp_path):
    from pulla.work.ledger import Ledger, parse_search_tokens
    from pulla.work.registry import Registry
    from pulla.work.service import WorkService
    from pulla.packs.issue_triage import issue_triage_pack
    from pulla.packs.issue_triage.backend import MemoryTicket

    sem, ids = parse_search_tokens("INC-QH-1002 海辰科技 API超时 403")
    assert ids == ["INC-QH-1002"]
    assert "海辰科技" in sem and "API" in sem and "超时" in sem and "403" in sem

    backend = MemoryTicket()
    work = WorkService(tmp_path / "work", Registry([issue_triage_pack(backend)]))
    ledger = Ledger(work, Access(admins=frozenset({"admin"})))
    order = work.open("alice", "issue_triage", "海辰科技 API 超时排查（INC-QH-1001）", {"ticket_id": "INC-QH-1001", "goal": "report"}, approved_goal="report")
    oid = order["order_id"]
    work.capture("alice", "issue_triage", oid, "snapshot")
    work.put(
        "alice",
        "issue_triage",
        oid,
        "evidence",
        data={"summary": "本地复现接口 2000ms 超时，返回 504"},
        uploads={"evidence.log": b"504 timeout 2000ms\n"},
    )
    rep = work.put(
        "alice",
        "issue_triage",
        oid,
        "report",
        data={"summary": "海辰科技 API 超时定位报告"},
        uploads={"report.md": b"# report\n"},
    )
    assert rep["goal_met"] is True

    # Narrow multi-term query with a DIFFERENT new ticket ID still hits the archived case!
    found = ledger.search("bob", scope="enterprise", q="INC-QH-1002 海辰科技 API 超时")
    assert len(found["items"]) == 1
    assert found["items"][0]["order_id"] == oid
    assert found["items"][0].get("matches")


def test_sdk_resume_failure_auto_rotates_to_fresh_session(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    seen_options = []

    class _FlakyResumeClient:
        def __init__(self, options):
            seen_options.append(options)
            self._options = options

        async def connect(self):
            if getattr(self._options, "resume", None):
                raise RuntimeError("Error: Session ID stale-id is already in use.")

        async def disconnect(self):
            pass

        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield {"type": "assistant", "content": [{"type": "text", "text": "已自动恢复继续办理"}]}
            yield {"type": "result", "session_id": "fresh-sid-123", "usage": {"input_tokens": 10, "output_tokens": 5}}

    runtime = SdkRuntime(credential=cred, client_factory=_FlakyResumeClient)
    events = []
    req = TurnRequest(
        session_id="s-heal",
        actor="alice",
        text="继续",
        workspace=tmp_path,
        profile="chat",
        system_prompt="",
        sdk_session_id="stale-id",
        history=[{"role": "user", "text": "上一轮消息"}],
    )
    res = runtime.run(req, TurnController(emit=events.append))
    assert res["status"] == "done"
    assert "已自动恢复继续办理" in res["text"]
    assert res["sdk_session_id"] == "fresh-sid-123"
    assert len(seen_options) == 2
    assert getattr(seen_options[0], "resume", None) == "stale-id"
    assert getattr(seen_options[1], "resume", None) is None
    assert getattr(seen_options[1], "session_id", None)
    assert any(e.type == "status" and e.data.get("phase") == "recovering" for e in events)


def test_p1_1_effective_cwd_relative_paths_and_denied_scope_memory(tmp_path):
    from pulla.accounts.file_access import FileAccess
    from pulla.accounts.paths import account_session_dir
    from pulla.sdkhost.sandbox import SandboxRoots, bash_requires_explicit_confirm, decide_tool
    from pulla.sessions.store import SessionStore

    store = SessionStore(tmp_path / "sessions.db")
    created = store.create("alice", title="p1-1", workspace=str(tmp_path))
    sid = created["id"]
    ws = account_session_dir(tmp_path, "alice", sid, create=True)
    store.set_workspace("alice", sid, str(ws))
    (ws / "work").mkdir(parents=True, exist_ok=True)
    (ws / "uploads").mkdir(parents=True, exist_ok=True)
    (ws / "uploads" / "a.csv").write_text("col\n1\n")
    other = account_session_dir(tmp_path, "alice", "other_session", create=True)
    (other / "secret.txt").write_text("top-secret")

    access = FileAccess(tmp_path, "alice", sid, ws, store)
    roots = SandboxRoots(workspace=ws, data_root=tmp_path)

    # 1. `cd work && python3 run.py ../uploads/a.csv` resolves INSIDE workspace -> no cross-dir approval!
    in_ws_cmd = "cd work && python3 run.py ../uploads/a.csv"
    assert access.needs("Bash", {"command": in_ws_cmd}) == []
    assert bash_requires_explicit_confirm(in_ws_cmd, container_envelope=True) is False
    dec_in_container = decide_tool(
        "Bash",
        {"command": in_ws_cmd},
        roots,
        allow_bash=True,
        allow_fs=True,
        container_envelope=True,
        file_access=access,
    )
    assert dec_in_container.action == "allow"
    dec_in_local = decide_tool(
        "Bash",
        {"command": in_ws_cmd},
        roots,
        allow_bash=True,
        allow_fs=True,
        permission_level="full_auto",
        container_envelope=False,
    )
    assert dec_in_local.action == "allow"

    # 2. `cd work && cat ../../other_session/secret.txt` escapes workspace -> STILL triggers approval!
    escape_cmd = "cd work && cat ../../other_session/secret.txt"
    needed = access.needs("Bash", {"command": escape_cmd})
    assert needed == [("/pulla/sessions/other_session/secret.txt", "read")]
    assert bash_requires_explicit_confirm(escape_cmd, container_envelope=True) is True
    dec_escape = decide_tool(
        "Bash",
        {"command": escape_cmd},
        roots,
        allow_bash=True,
        allow_fs=True,
        container_envelope=True,
        file_access=access,
    )
    assert dec_escape.action == "confirm"

    # 3. Once user denies a scope, repeating the same scope returns immediate deny (no re-prompt)
    access.deny("/pulla/sessions/other_session/secret.txt", "read")
    assert access.is_denied("/pulla/sessions/other_session/secret.txt", "read") is True
    # Even a fresh FileAccess instance for the same session remembers the denial!
    access2 = FileAccess(tmp_path, "alice", sid, ws, store)
    dec_denied = decide_tool(
        "Bash",
        {"command": escape_cmd},
        roots,
        allow_bash=True,
        allow_fs=True,
        container_envelope=True,
        file_access=access2,
    )
    assert dec_denied.action == "deny"
    assert "用户已拒绝访问" in dec_denied.reason
    dec_req_denied = decide_tool(
        "RequestFileAccess",
        {"source": "container", "path": "/pulla/sessions/other_session/secret.txt", "mode": "read"},
        roots,
        allow_bash=True,
        allow_fs=True,
        container_envelope=True,
        file_access=access2,
    )
    assert dec_req_denied.action == "deny"

    # Explicit grant clears the denial
    access2.grant("/pulla/sessions/other_session/secret.txt", "read")
    assert access2.is_denied("/pulla/sessions/other_session/secret.txt", "read") is False
    assert access2.needs("Bash", {"command": escape_cmd}) == []


def test_p1_3_progress_events_and_interrupt_summary(tmp_path):
    import threading
    import time as _time
    from pulla.server.app import create_app
    from pulla.templates.access import Access

    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    sessions = app.state.harness.sessions
    sess = sessions.create("alice", title="长任务进度测试")
    sid = sess["id"]
    oid = app.state.work.open(
        "alice", "issue_triage", "排查超时", {"goal": "verified", "ticket_id": "INC-1001"}, approved_goal="verified"
    )["order_id"]
    app.state.work.capture("alice", "issue_triage", oid, "snapshot")
    app.state.work.put("alice", "issue_triage", oid, "evidence", uploads={"evidence.txt": b"log"})
    app.state.work.put("alice", "issue_triage", oid, "report", uploads={"report.md": b"report"})
    app.state.work.prepare_action("alice", "issue_triage", oid, "writeback", {"comment": "preview only"})
    sessions.bind_work("alice", sid, "issue_triage", oid)

    started_evt = threading.Event()
    release_evt = threading.Event()

    class _SlowProgressRuntime:
        name = "sdk"

        def run(self, request, controller):
            controller.emit("status", phase="retrying", retry_reason="模型限流，自动重试（第 1 次）", retry_count=1)
            controller.emit("tool", phase="start", name="Write", arguments={"file_path": "outputs/recon.xlsx"})
            controller.emit("tool", phase="end", name="Write", arguments={"file_path": "outputs/recon.xlsx"}, ok=True)
            started_evt.set()
            release_evt.wait(timeout=5)
            return {"text": "", "status": "stopped", "tool_trace": [], "runtime": "sdk"}

        def interrupt(self, session_id):
            release_evt.set()

    sessions._runtime = lambda cred=None: _SlowProgressRuntime()
    turn = sessions.start_turn("alice", sid, "开始对账")
    tid = turn["turn_id"]
    assert started_evt.wait(timeout=3)

    # Mid-turn session fetch exposes live turn_progress + preview_not_sent external state
    mid = sessions.get("alice", sid)
    assert mid["turn_progress"]["retry_reason"] == "模型限流，自动重试（第 1 次）"
    assert "recon.xlsx" in mid["turn_progress"]["produced_files"]
    assert mid["turn_progress"]["pending_external"]["state"] == "preview_not_sent"

    # Turn event stream contains structured progress events
    ev_page = sessions.turn_events("alice", sid, tid, 0)
    prog_events = [e for e in ev_page["events"] if e["type"] == "progress"]
    assert prog_events
    assert any("recon.xlsx" in (e["data"].get("produced_files") or []) for e in prog_events)
    assert any(e["data"].get("retry_reason") for e in prog_events)

    # Stopping persists interrupt_summary so reloading the session shows exact external state
    sessions.interrupt("alice", sid, tid)
    _time.sleep(0.05)
    after = sessions.get("alice", sid)
    summary = after["last_interrupt_summary"]
    assert summary["status"] == "stopped"
    assert "recon.xlsx" in summary["produced_files"]
    assert summary["external_state"] == "preview_not_sent"
    assert summary["pending_external"]["step"] == "writeback"




