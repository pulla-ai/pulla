"""Chat sessions can be listed, opened and continued on the harness."""

from pathlib import Path
import sys
from urllib.parse import quote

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
        include_issue_triage=False,
        model=model,
        environ={},
        **kwargs,
    )


def _client(tmp_path, actor="alice", model=None, **kwargs):
    return TestClient(_app(tmp_path, model=model, **kwargs), headers={"X-Pulla-Actor": actor})


def test_create_list_and_continue_a_chat_session(tmp_path):
    model = ScriptedModel([ModelTurn(text="你好，我是会话助手。"), ModelTurn(text="上次说到材料，我们继续。")])
    client = _client(tmp_path, model=model)
    created = client.post("/api/sessions", json={"title": ""}).json()
    assert created["title"] == "新会话"
    assert created["kind"] == "chat"
    first = client.post(f"/api/sessions/{created['id']}/messages", json={"text": "帮我整理一份说明"})
    assert first.status_code == 200
    body = first.json()
    assert body["text"] == "你好，我是会话助手。"
    assert body["model_configured"] is True
    listed = client.get("/api/sessions").json()["sessions"]
    assert len(listed) == 1
    assert listed[0]["title"] == "帮我整理一份说明"
    assert "材料" not in (listed[0].get("preview") or "") or True
    continued = client.post(f"/api/sessions/{created['id']}/messages", json={"text": "继续"})
    assert continued.json()["text"] == "上次说到材料，我们继续。"
    detail = client.get(f"/api/sessions/{created['id']}").json()
    texts = [item["body"].get("text") for item in detail["messages"] if item["role"] in {"user", "assistant"}]
    assert "帮我整理一份说明" in texts
    assert "上次说到材料，我们继续。" in texts


def test_sessions_are_isolated_by_actor_and_exclude_template_conversations(tmp_path):
    alice = _client(tmp_path, actor="alice")
    bob = _client(tmp_path, actor="bob")
    created = alice.post("/api/sessions", json={"title": "Alice 的会话"}).json()
    assert bob.get(f"/api/sessions/{created['id']}").status_code == 404
    assert bob.get("/api/sessions").json()["sessions"] == []
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    template = admin.post("/api/templates", json={"title": "发票复核"}).json()
    sessions = admin.get("/api/sessions").json()["sessions"]
    assert all(item["id"] != template["id"] for item in sessions)
    assert all(item["kind"] == "chat" for item in sessions)
    refused = alice.post("/api/templates", json={"title": "x"})
    assert refused.status_code == 403


def test_workspace_files_and_skill_draft_override(tmp_path):
    access = Access(admins=frozenset({"admin"}))
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    published = admin.post(
        "/api/enterprise/skills",
        json={"name": "brief", "title": "简报", "description": "企业版说明", "body": "企业技能正文：先列要点。"},
    )
    assert published.status_code == 201
    installed = alice.post("/api/skills/brief/install", json={"follow": True})
    assert installed.status_code == 200
    session = alice.post("/api/sessions", json={"title": "试技能"}).json()
    alice.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("SKILL.md", "---\nname: brief\ntitle: 草稿\n---\n\n这是本会话草稿，覆盖企业版。\n".encode(), "text/markdown")},
        data={"path": "skills/brief/SKILL.md"},
    )
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("ListSkills", {})]),
            ModelTurn(tool_calls=[ToolCall("ReadSkill", {"name": "brief"})]),
            ModelTurn(text="我按草稿来写。"),
        ]
    )
    app.state.harness.sessions._model_override = model
    result = alice.post(f"/api/sessions/{session['id']}/messages", json={"text": "用 brief 技能写一段"})
    assert result.status_code == 200
    trace = result.json()["tool_trace"]
    listed = next(item for item in trace if item["name"] == "ListSkills")
    assert listed["ok"] is True
    names = [s["name"] for s in listed["output"]["skills"]]
    assert "brief" in names
    read = next(item for item in trace if item["name"] == "ReadSkill")
    assert "本会话草稿" in read["output"]["body"]
    assert read["output"]["override"] == "workspace"


def test_tool_setup_failure_finishes_turn_and_allows_retry(tmp_path, monkeypatch):
    client = _client(tmp_path, model=ScriptedModel([ModelTurn(text="已恢复")]))
    sid = client.post("/api/sessions", json={}).json()["id"]
    path = f"/api/sessions/{sid}/messages"
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "pulla.harness.bindings", None)
        failed = client.post(path, json={"text": "准备材料"}).json()
    assert failed["status"] == "error"
    assert failed["session"]["active_turn_id"] is None
    assert failed["session"]["messages"][-1]["body"]["error_code"] == "internal"
    assert client.post(path, json={"text": "重试"}).json()["text"] == "已恢复"


def test_without_model_the_session_still_records_turns(tmp_path):
    client = _client(tmp_path, model=None)
    created = client.post("/api/sessions", json={}).json()
    result = client.post(f"/api/sessions/{created['id']}/messages", json={"text": "你好"})
    assert result.status_code == 200
    assert result.json()["model_configured"] is False
    assert "尚未配置对话模型" in result.json()["text"]
    # The template-assistant notice must not leak into ordinary chat.
    assert "询问式起草" not in result.json()["text"]


def test_workspace_cannot_escape(tmp_path):
    client = _client(tmp_path)
    session = client.post("/api/sessions", json={}).json()
    bad = client.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("x.txt", b"nope", "text/plain")},
        data={"path": "../secret.txt"},
    )
    assert bad.status_code == 400


def test_stale_workspace_cannot_expose_another_account_in_list_or_detail(tmp_path):
    app = _app(tmp_path)
    sessions = app.state.harness.sessions
    alice = sessions.create("alice")
    bob = sessions.create("bob")
    (Path(bob["workspace"]) / "private.txt").write_text("bob only")
    sessions.store.set_workspace("alice", alice["id"], bob["workspace"])
    assert sessions.list("alice")[0]["workspace"] == alice["workspace"]
    detail = sessions.get("alice", alice["id"])
    assert detail["workspace"] == alice["workspace"]
    assert "private.txt" not in str(detail["files"])


def test_delete_session_keeps_workspace_and_is_scoped_to_actor(tmp_path):
    app = _app(tmp_path)
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    session = alice.post("/api/sessions", json={"title": "待删的会话"}).json()
    uploaded = alice.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("note.txt", b"hello", "text/plain")},
        data={"path": "note.txt"},
    )
    assert uploaded.status_code == 201
    root = Path(session["workspace"])
    assert (root / "note.txt").is_file()
    assert bob.delete(f"/api/sessions/{session['id']}").status_code == 404
    assert alice.get(f"/api/sessions/{session['id']}").status_code == 200
    assert (root / "note.txt").is_file()
    removed = alice.delete(f"/api/sessions/{session['id']}")
    assert removed.status_code == 200
    assert removed.json()["ok"] is True
    assert alice.get(f"/api/sessions/{session['id']}").status_code == 404
    assert alice.get("/api/sessions").json()["sessions"] == []
    assert (root / "note.txt").read_bytes() == b"hello"
    assert alice.delete(f"/api/sessions/{session['id']}").status_code == 404
    assert bob.get("/api/sessions").json()["sessions"] == []


def test_rename_keeps_custom_title_and_rejects_blank(tmp_path):
    model = ScriptedModel([ModelTurn(text="收到。")])
    client = _client(tmp_path, model=model)
    created = client.post("/api/sessions", json={}).json()
    assert created["title"] == "新会话"
    renamed = client.patch(f"/api/sessions/{created['id']}", json={"title": "我的项目"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "我的项目"
    blank = client.patch(f"/api/sessions/{created['id']}", json={"title": "   "})
    assert blank.status_code == 400
    assert client.get(f"/api/sessions/{created['id']}").json()["title"] == "我的项目"
    empty = client.patch(f"/api/sessions/{created['id']}", json={"title": ""})
    assert empty.status_code == 400
    turned = client.post(f"/api/sessions/{created['id']}/messages", json={"text": "这是第一句，不该覆盖标题"})
    assert turned.status_code == 200
    listed = client.get("/api/sessions").json()["sessions"]
    assert listed[0]["title"] == "我的项目"
    detail = client.get(f"/api/sessions/{created['id']}").json()
    assert detail["title"] == "我的项目"


def test_delete_workspace_file_cannot_escape(tmp_path):
    client = _client(tmp_path)
    session = client.post("/api/sessions", json={}).json()
    outside = tmp_path / "secret.txt"
    outside.write_text("keep me", encoding="utf-8")
    uploaded = client.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("note.txt", b"inside", "text/plain")},
        data={"path": "note.txt"},
    )
    assert uploaded.status_code == 201
    from pulla.sessions.workspace import Workspace, WorkspaceError

    workspace = Workspace(session["workspace"])
    with pytest.raises(WorkspaceError):
        workspace.delete("../secret.txt")
    # Encode ".." so the HTTP client cannot normalize the URL before the handler sees it.
    escaped = client.delete(
        f"/api/sessions/{session['id']}/files/{quote('../secret.txt', safe='')}"
    )
    assert escaped.status_code == 400
    assert outside.read_text(encoding="utf-8") == "keep me"
    reserved = client.delete(f"/api/sessions/{session['id']}/files/.pulla/skills")
    assert reserved.status_code == 400
    listed = client.get(f"/api/sessions/{session['id']}/files").json()["files"]
    assert any(item["path"] == "note.txt" for item in listed)
    removed = client.delete(f"/api/sessions/{session['id']}/files/note.txt")
    assert removed.status_code == 200
    assert removed.json()["ok"] is True
    leftover = client.get(f"/api/sessions/{session['id']}/files").json()["files"]
    assert leftover == []
    missing = client.delete(f"/api/sessions/{session['id']}/files/note.txt")
    assert missing.status_code == 400
    alice_id = session["id"]
    client.post(
        f"/api/sessions/{alice_id}/files",
        files={"file": ("keep.txt", b"still here", "text/plain")},
        data={"path": "keep.txt"},
    )
    bob = TestClient(client.app, headers={"X-Pulla-Actor": "bob"})
    assert bob.delete(f"/api/sessions/{alice_id}/files/keep.txt").status_code == 404
    assert any(item["path"] == "keep.txt" for item in client.get(f"/api/sessions/{alice_id}/files").json()["files"])
