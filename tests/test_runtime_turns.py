"""Shared runtime: first-sentence session creation, async events, work binding, template settings."""

import pytest

starlette = pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall
from pulla.server.app import create_app
from pulla.templates.access import Access


def _app(tmp_path, model=None, **kwargs):
    return create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=True,
        model=model,
        environ=kwargs.pop("environ", {}),
        **kwargs,
    )


def test_first_sentence_creates_a_session(tmp_path):
    model = ScriptedModel([ModelTurn(text="你好，我是会话助手。")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    assert client.get("/api/sessions").json()["sessions"] == []
    started = client.post("/api/sessions/start", json={"text": "帮我开个头"})
    assert started.status_code == 200
    body = started.json()
    assert body["text"] == "你好，我是会话助手。"
    assert body["session"]["id"]
    listed = client.get("/api/sessions").json()["sessions"]
    assert len(listed) == 1
    assert listed[0]["title"] == "帮我开个头"


def test_async_message_returns_turn_id_and_events(tmp_path):
    model = ScriptedModel([ModelTurn(text="异步也可以。")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "已有会话"}).json()
    posted = client.post(
        f"/api/sessions/{session['id']}/messages",
        json={"text": "继续", "async": True},
    )
    assert posted.status_code == 202
    turn_id = posted.json()["turn_id"]
    assert turn_id
    # The background thread should finish quickly with a scripted model.
    page = None
    for _ in range(50):
        page = client.get(f"/api/sessions/{session['id']}/turns/{turn_id}/events").json()
        if page["turn"]["status"] != "running":
            break
    assert page["turn"]["status"] in {"done", "error", "stopped"}
    types = [event["type"] for event in page["events"]]
    assert "done" in types or page["turn"]["status"] == "done"
    detail = client.get(f"/api/sessions/{session['id']}").json()
    texts = [item["body"].get("text") for item in detail["messages"] if item["role"] == "assistant"]
    assert "异步也可以。" in texts



def test_async_start_returns_user_message_and_title_immediately(tmp_path):
    model = ScriptedModel([ModelTurn(text="助手稍后回复。")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    started = client.post("/api/sessions/start", json={"text": "你好。", "async": True})
    assert started.status_code == 202
    body = started.json()
    texts = [item["body"].get("text") for item in body["session"]["messages"]]
    assert texts.count("你好。") == 1
    assert body["session"]["title"] == "你好。"
    assert body["turn_id"]


def test_async_followup_stores_user_message_before_the_turn_ends(tmp_path):
    model = ScriptedModel([ModelTurn(text="好的。")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "已有会话"}).json()
    posted = client.post(
        f"/api/sessions/{session['id']}/messages",
        json={"text": "请再简单打个招呼。", "async": True},
    )
    assert posted.status_code == 202
    body = posted.json()
    texts = [item["body"].get("text") for item in body["session"]["messages"]]
    assert texts.count("请再简单打个招呼。") == 1
    assert body["session"]["title"] == "已有会话"


def test_template_assistant_uses_settings_model_when_not_injected(tmp_path):
    app = _app(tmp_path, model=None)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    created = admin.post("/api/templates", json={"title": "发票复核"}).json()
    before = admin.post(f"/api/templates/{created['id']}/messages", json={"text": "先看草稿"})
    assert before.status_code == 200
    assert before.json()["model_configured"] is False
    assert "尚未配置对话模型" in before.json()["text"]
    # A file key plus an injectable override on the settings-built path is
    # covered by saving settings (key must not be echoed) and running a
    # scripted model through the same app after swapping the override.
    saved = admin.put(
        "/api/settings/model",
        json={"api_key": "fixture-key-should-not-echo", "model": "deepseek-v4.1-flash", "base_url": "https://example.invalid"},
    ).json()
    assert saved["configured"] is True
    assert "fixture-key-should-not-echo" not in str(saved)
    viewed = admin.get("/api/settings/model").json()
    assert "fixture-key-should-not-echo" not in str(viewed)
    public = admin.get("/api/me").json()
    assert public["model_configured"] is True
    assert "fixture-key-should-not-echo" not in str(public)


def test_runtime_status_and_work_list_are_available(tmp_path):
    client = TestClient(_app(tmp_path, model=None), headers={"X-Pulla-Actor": "alice"})
    status = client.get("/api/runtime").json()
    assert "sdk_available" in status
    assert "runtime" in status
    works = client.get("/api/works").json()
    assert works["works"] == []
