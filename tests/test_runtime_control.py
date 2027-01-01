"""Regression tests for turn control: stop, stream de-dup, error masking, template session id, delete."""

import asyncio
import threading
import time
import uuid

import pytest

pytest.importorskip("claude_agent_sdk")
starlette = pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest  # noqa: E402
from pulla.server.app import create_app  # noqa: E402
from pulla.templates.access import Access  # noqa: E402
from pulla.sdkhost.runtime import USER_ERROR, SdkRuntime  # noqa: E402


CRED = ModelCredential(api_key="ark-test-key-not-real", base_url="https://example.invalid", model="m")


def _request(tmp_path):
    from pulla.accounts.paths import account_session_dir
    workspace = account_session_dir(tmp_path, "alice", "ws", create=True)
    return TurnRequest(
        session_id=str(uuid.uuid4()),
        actor="alice",
        text="写长一点",
        workspace=workspace,
        profile="chat",
        system_prompt="test",
        credential=CRED,
        data_root=tmp_path,
        secrets_root=tmp_path / "secrets",
        config_root=tmp_path / "sdk-config",
    )


class _Client:
    def __init__(self, messages, *, endless=False, fail=None):
        self.messages = messages
        self.endless = endless
        self.fail = fail
        self.interrupted = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def query(self, prompt):
        if self.fail:
            raise RuntimeError(self.fail)

    async def interrupt(self):
        self.interrupted = True

    async def receive_response(self):
        for message in self.messages:
            yield message
        while self.endless:
            await asyncio.sleep(0.05)
            yield {"type": "stream_event", "event": {"delta": {"text": "一"}}}


def _run(runtime, request, should_stop=lambda: False):
    events = []
    controller = TurnController(emit=lambda e: events.append(e), should_stop=should_stop)
    return runtime.run(request, controller), events


def test_stream_deltas_are_not_repeated_by_the_final_block(tmp_path):
    messages = [
        {"type": "stream_event", "event": {"delta": {"text": "你"}}},
        {"type": "stream_event", "event": {"delta": {"text": "好"}}},
        {"type": "assistant", "content": [{"type": "text", "text": "你好"}]},
    ]
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: _Client(messages))
    result, events = _run(runtime, _request(tmp_path))
    streamed = "".join(e.data.get("text", "") for e in events if e.type == "text_delta")
    assert streamed.strip() == "你好"
    assert result["text"] == "你好"
    assert result["status"] == "done"


def test_stop_interrupts_a_running_turn_quickly(tmp_path):
    client = _Client([], endless=True)
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: client)
    flag = threading.Event()
    threading.Timer(0.4, flag.set).start()
    started = time.monotonic()
    result, events = _run(runtime, _request(tmp_path), should_stop=flag.is_set)
    assert time.monotonic() - started < 4
    assert result["status"] == "stopped"
    assert "已停止" in result["text"]
    assert result["text"].startswith("一")  # partial text before the stop is kept
    assert client.interrupted is True
    assert any(e.type == "stopped" for e in events)


def test_runtime_errors_are_shown_in_user_language(tmp_path):
    client = _Client([], fail="Command failed with exit code 1 Error output: Check stderr output for details")
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: client)
    result, events = _run(runtime, _request(tmp_path))
    from pulla.harness.failures import message_for

    assert result["text"] == message_for("internal")
    assert result["status"] == "error"
    assert "模型配置" not in result["text"]
    for event in events:
        text = str(event.data)
        assert "stderr" not in text and "exit code" not in text


def test_template_request_uses_a_uuid_session_id(tmp_path):
    from pulla.server.app import create_app as _create  # noqa: F401  (import order)
    from pulla.harness.bindings import template_request

    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), environ={})
    service = app.state.templates if hasattr(app.state, "templates") else None
    request = template_request(
        template_id="t-1", actor="admin", text="你好", service=service, workspace=tmp_path,
        runtime_name="sdk", sdk_session_id="should-be-ignored",
    )
    uuid.UUID(request.session_id)
    assert request.sdk_session_id is None
    assert "不能发布、开单或执行外部能力" in request.system_prompt
    assert "不要出现 kind" in request.system_prompt


def _admin(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=True, model=None, environ={})
    return TestClient(app, headers={"X-Pulla-Actor": "admin"})


def test_admin_can_delete_an_unpublished_template(tmp_path):
    admin = _admin(tmp_path)
    keep = admin.post("/api/templates", json={"title": "保留"}).json()
    gone = admin.post("/api/templates", json={"title": "删掉"}).json()
    admin.post(
        f"/api/templates/{gone['id']}/materials",
        files={"file": ("note.txt", b"material", "text/plain")},
    )
    admin.post(f"/api/templates/{gone['id']}/messages", json={"text": "你好"})
    deleted = admin.delete(f"/api/templates/{gone['id']}")
    assert deleted.status_code == 200
    assert admin.get(f"/api/templates/{gone['id']}").status_code == 404
    ids = [item["id"] for item in admin.get("/api/templates").json()["templates"]]
    assert keep["id"] in ids and gone["id"] not in ids


def test_non_admin_cannot_delete_templates(tmp_path):
    admin = _admin(tmp_path)
    created = admin.post("/api/templates", json={"title": "x"}).json()
    other = TestClient(admin.app, headers={"X-Pulla-Actor": "bob"})
    assert other.delete(f"/api/templates/{created['id']}").status_code == 403


def test_stop_without_running_turn_does_not_stop_the_next_one(tmp_path):
    from pulla.harness.session import ModelTurn, ScriptedModel

    model = ScriptedModel([ModelTurn(text="第二轮正常。")])
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), model=model, environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "s"}).json()
    client.post(f"/api/sessions/{session['id']}/turns/current/stop")
    posted = client.post(f"/api/sessions/{session['id']}/messages", json={"text": "继续"}).json()
    assert posted["text"] == "第二轮正常。"


def test_session_preview_is_only_the_users_first_sentence(tmp_path):
    from pulla.harness.session import ModelTurn, ScriptedModel

    model = ScriptedModel([ModelTurn(text="很长的回复，里面提到 secret-file.txt 这个文件名。" * 3)])
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), model=model, environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "预览检查"}).json()
    client.post(f"/api/sessions/{session['id']}/messages", json={"text": "帮我看看这份很长很长很长很长很长很长的材料里写了什么"})
    listed = client.get("/api/sessions").json()["sessions"][0]
    assert "secret-file" not in listed["preview"]
    assert len(listed["preview"]) <= 25


def test_text_before_a_tool_survives_in_the_live_and_final_reply(tmp_path):
    messages = [
        {"type": "stream_event", "event": {"delta": {"text": "I'll start by checking what materials "}}},
        {"type": "stream_event", "event": {"delta": {"text": "and draft state already exist."}}},
        {"type": "assistant", "content": [
            {"type": "text", "text": "I'll start by checking what materials and draft state already exist."},
            {"type": "tool_use", "name": "ReadTemplateDraft", "input": {}},
        ]},
        {"type": "user", "content": [{"type": "tool_result", "content": "{}"}]},
        {"type": "stream_event", "event": {"delta": {"text": "草稿已按请假申请写好："}}},
        {"type": "assistant", "content": [{"type": "text", "text": "草稿已按请假申请写好："}]},
        {"type": "result", "result": "草稿已按请假申请写好："},
    ]
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: _Client(messages))
    result, events = _run(runtime, _request(tmp_path))
    assert result["text"] == messages[2]["content"][0]["text"] + "\n\n草稿已按请假申请写好："
    visible = ""
    for event in events:
        if event.type == "text_delta":
            visible += event.data["text"]
        elif event.type == "text":
            visible = event.data["text"]
    assert visible == result["text"]


def test_payment_warning_before_tool_is_preserved(tmp_path):
    messages = [
        {"type": "assistant", "content": [
            {"type": "text", "text": "我先说明结论，已付款 3 万元，不能再付。"},
            {"type": "tool_use", "name": "ListWorkspace", "input": {}},
        ]},
        {"type": "user", "content": [{"type": "tool_result", "content": "[]"}]},
        {"type": "assistant", "content": [{"type": "text", "text": "这场对话里还没有文件。"}]},
    ]
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: _Client(messages))
    result, _ = _run(runtime, _request(tmp_path))
    assert result["text"] == "我先说明结论，已付款 3 万元，不能再付。\n\n这场对话里还没有文件。"


def test_real_answer_before_tool_is_kept(tmp_path):
    draft = "请假申请要交齐三项：\n\n- 请假起止时间\n- 请假事由\n- 直属主管审批结论\n\n" + "每一项都由员工本人提交，主管在审批节点确认。" * 4
    messages = [
        {"type": "assistant", "content": [
            {"type": "text", "text": draft},
            {"type": "tool_use", "name": "WriteTemplateDraft", "input": {}},
        ]},
        {"type": "user", "content": [{"type": "tool_result", "content": "ok"}]},
        {"type": "assistant", "content": [{"type": "text", "text": "已写进草稿。"}]},
    ]
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: _Client(messages))
    result, _ = _run(runtime, _request(tmp_path))
    assert result["text"].startswith("请假申请要交齐三项")
    assert result["text"].endswith("已写进草稿。")


def test_plain_reply_without_tools_is_untouched(tmp_path):
    messages = [{"type": "assistant", "content": [{"type": "text", "text": "OK, sounds good."}]}]
    runtime = SdkRuntime(credential=CRED, client_factory=lambda options: _Client(messages))
    result, _ = _run(runtime, _request(tmp_path))
    assert result["text"] == "OK, sounds good."


def test_prompts_ask_for_direct_answers_in_the_users_language(tmp_path):
    from pulla.harness.chat import CHAT_PROMPT
    from pulla.harness.bindings import TEMPLATE_USER_LANGUAGE

    for prompt in (CHAT_PROMPT, TEMPLATE_USER_LANGUAGE):
        assert "直接回答" in prompt
        assert "不要叙述" in prompt


def test_sdk_pre_tool_hook_returns_an_explicit_denial_and_redirect(tmp_path):
    from pulla.harness.runtime import PermissionRefusal
    seen = []

    class Client(_Client):
        async def query(self, prompt):
            hook = self.options.hooks["PreToolUse"][0].hooks[0]
            response = await hook({"tool_name": "Bash", "tool_input": {"command": "python3 script.py"}})
            seen.append(response["hookSpecificOutput"])

    def factory(options):
        client = Client([{"type": "result", "subtype": "success", "result": "查完了"}])
        client.options = options
        return client

    ctrl = TurnController(emit=lambda e: None, decide=lambda *_: PermissionRefusal("只查现有文件"))
    req = _request(tmp_path)
    req.data_root = None  # Only exercise the injected client hook, no local runner.
    req.allow_bash = True
    SdkRuntime(credential=CRED, client_factory=factory).run(req, ctrl)
    assert seen[0]["permissionDecision"] == "deny"
    message = seen[0]["permissionDecisionReason"]
    assert "用户已拒绝" in message and message.count("只查现有文件") == 1
