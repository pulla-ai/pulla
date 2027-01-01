"""Login, Chinese names, search, pinning, rewind, scheduler and tool timeline."""

import time
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.auth import AccountStore, bootstrap_admins
from pulla.harness.session import ModelTurn, ScriptedModel
from pulla.server.app import create_app
from pulla.sessions.store import SessionStore
from pulla.templates.access import Access


def _app(tmp_path, model=None, clock=None):
    return create_app(tmp_path, access=Access(admins=frozenset({"admin"})), model=model, environ={}, clock=clock)


def test_login_with_password_and_logout(tmp_path):
    app = _app(tmp_path)
    accounts = app.state.harness.accounts
    path = bootstrap_admins(accounts, {"admin"}, tmp_path / "secrets", environ={})
    assert path is not None and (path.stat().st_mode & 0o777) == 0o600
    password = path.read_text(encoding="utf-8").strip().splitlines()[-1].split("\t")[1]
    anon = TestClient(app)
    assert anon.get("/api/me").status_code == 401
    assert anon.get("/api/sessions").status_code == 401
    assert anon.post("/api/auth/login", json={"name": "admin", "password": "wrong-pass"}).status_code == 401
    ok = anon.post("/api/auth/login", json={"name": "admin", "password": password})
    assert ok.status_code == 200
    token = ok.json()["token"]
    authed = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    me = authed.get("/api/me").json()
    assert me["actor"] == "admin" and me["is_admin"] is True
    assert authed.post("/api/auth/logout").status_code == 200
    assert TestClient(app, headers={"Authorization": f"Bearer {token}"}).get("/api/me").status_code == 401
    # Bootstrapping again does not overwrite an existing password.
    assert bootstrap_admins(accounts, {"admin"}, tmp_path / "secrets", environ={}) is None


def test_chinese_account_name_works_through_token_and_encoded_header(tmp_path):
    app = _app(tmp_path)
    accounts: AccountStore = app.state.harness.accounts
    accounts.set_password("体验测试用户", "a-long-password")
    login = TestClient(app).post("/api/auth/login", json={"name": "体验测试用户", "password": "a-long-password"}).json()
    client = TestClient(app, headers={"Authorization": f"Bearer {login['token']}"})
    assert client.get("/api/me").json()["actor"] == "体验测试用户"
    assert client.get("/api/sessions").status_code == 200
    encoded = TestClient(app, headers={"X-Pulla-Actor": "%E4%BD%93%E9%AA%8C"})
    assert encoded.get("/api/me").status_code == 401


def test_legacy_actor_header_still_works(tmp_path):
    client = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    assert client.get("/api/me").json()["is_admin"] is True


def test_admin_creates_accounts(tmp_path):
    app = _app(tmp_path)
    accounts = app.state.harness.accounts
    accounts.set_password("admin", "admin-test-pass")
    admin = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("admin")})
    created = admin.post("/api/auth/accounts", json={"name": "小王", "password": "xiaowang-pass"})
    assert created.status_code == 201
    assert "小王" in [a["name"] for a in admin.get("/api/auth/accounts").json()["accounts"]]
    bob = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("小王")})
    assert bob.post("/api/auth/accounts", json={"name": "x", "password": "12345678"}).status_code == 403


def test_search_matches_title_and_message_body(tmp_path):
    model = ScriptedModel([ModelTurn(text="杭州有西湖。"), ModelTurn(text="好的。")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    a = client.post("/api/sessions", json={"title": "旅行"}).json()
    client.post(f"/api/sessions/{a['id']}/messages", json={"text": "介绍一下"})
    b = client.post("/api/sessions", json={"title": "别的"}).json()
    client.post(f"/api/sessions/{b['id']}/messages", json={"text": "你好"})
    found = client.get("/api/sessions", params={"q": "杭州"}).json()["sessions"]
    assert [s["id"] for s in found] == [a["id"]]
    assert "杭州" in found[0]["match"]
    assert client.get("/api/sessions", params={"q": "没有这个词"}).json()["sessions"] == []


def test_pin_session(tmp_path):
    client = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "alice"})
    first = client.post("/api/sessions", json={"title": "一"}).json()
    client.post("/api/sessions", json={"title": "二"})
    pinned = client.patch(f"/api/sessions/{first['id']}", json={"pinned": True}).json()
    assert pinned["pinned"] == 1 or pinned["pinned"] is True
    listed = client.get("/api/sessions").json()["sessions"]
    assert listed[0]["id"] == first["id"] and listed[0]["pinned"] is True


def test_previously_archived_chats_are_visible_and_searchable_only_by_owner(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    sid = client.post("/api/sessions", json={"title": "旧对话"}).json()["id"]
    with app.state.harness.sessions.store.tx() as db:
        db.execute("ALTER TABLE chat_session ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE chat_session SET archived=1 WHERE id=?", (sid,))
    for path in ("/api/sessions", "/api/sessions?q=旧对话"):
        chats = client.get(path).json()["sessions"]
        assert [s["id"] for s in chats] == [sid] and "archived" not in chats[0]
        assert not client.get(path, headers={"X-Pulla-Actor": "bob"}).json()["sessions"]
    assert client.patch(f"/api/sessions/{sid}", json={"archived": True}).status_code == 400
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["title"] == "旧对话" and "archived" not in detail


def test_rewind_drops_later_messages(tmp_path):
    model = ScriptedModel([ModelTurn(text="一"), ModelTurn(text="二"), ModelTurn(text="三")])
    client = TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": "alice"})
    s = client.post("/api/sessions", json={"title": "x"}).json()
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "第一句"})
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "第二句"})
    detail = client.get(f"/api/sessions/{s['id']}").json()
    second_user = [m for m in detail["messages"] if m["role"] == "user"][1]
    after = client.post(f"/api/sessions/{s['id']}/rewind", json={"seq": second_user["seq"]}).json()
    assert [m["body"]["text"] for m in after["messages"]] == ["第一句", "一"]
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "改过的第二句"})
    texts = [m["body"]["text"] for m in client.get(f"/api/sessions/{s['id']}").json()["messages"]]
    assert texts == ["第一句", "一", "改过的第二句", "三"]


def test_background_scheduler_runs_a_due_at_job(tmp_path, backend):
    model = ScriptedModel([ModelTurn(text="定时回复。")])
    app = _app(tmp_path, model=model)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    when = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    job = client.post("/api/jobs", json={"title": "测一下", "schedule": f"at {when}", "prompt": "到点说一句"}).json()
    app.state.harness.start_scheduler(interval=0.2)
    deadline = time.time() + 10
    updated = None
    while time.time() < deadline:
        updated = client.get(f"/api/jobs/{job['id']}").json()
        if updated.get("last_run_at"):
            break
        time.sleep(0.2)
    assert updated and updated["last_run_at"], "scheduled job did not run"
    runs = client.get(f"/api/jobs/{job['id']}/runs").json()["runs"]
    assert runs and runs[0]["status"] == "ok" and runs[0]["session_id"]
    session = client.get(f"/api/sessions/{runs[0]['session_id']}").json()
    assert session["title"] == "定时任务：测一下"
    _, stop = app.state.harness._scheduler
    stop.set()


def test_tool_steps_are_persisted_with_duration(tmp_path):
    from pulla.sessions.service import _compact_trace

    trace = _compact_trace([
        {"name": "Bash", "arguments": {"command": "ls -la", "token": "x"}, "ok": True, "output": "a\nb" * 400, "duration_ms": 12},
    ])
    assert trace[0]["arguments"] == {"command": "ls -la"}
    assert trace[0]["duration_ms"] == 12
    assert len(trace[0]["output"]) <= 401


def test_failures_are_classified_without_raw_text():
    from pulla.harness.failures import classify, message_for

    assert classify(TimeoutError("read timed out")) == "timeout"
    assert classify(RuntimeError("HTTP 401 invalid api key")) == "auth"
    assert classify(RuntimeError("429 rate limit")) == "rate_limit"
    assert classify(RuntimeError("boom")) == "internal"
    assert classify(RuntimeError("请求失败（500）")) == "upstream"
    assert classify(RuntimeError("Connection refused")) == "network"
    from pulla.harness.failures import classify_probe
    assert classify_probe({"ok": False, "status": 401, "message": "密钥无效或已过期"}) == "auth"
    assert classify_probe({"ok": False, "status": None, "message": "连接被拒绝，请检查接口地址和端口"}) == "network"
    assert classify_probe({"ok": False, "status": 500, "message": "模型服务暂时不可用（HTTP 500）"}) == "internal"
    assert classify_probe({"ok": True, "status": 200, "message": "连通正常"}) is None
    assert message_for("auth") == "密钥无效或已失效，请到个人设置检查"
    assert message_for("network") == "连不上服务，请检查网络后重试"
    assert message_for("internal") == "服务暂时出错，这一轮没完成，可点重试"
    assert message_for("interrupted") == "被中断，可重试"
    assert "500" not in message_for("internal") and "500" not in message_for("network")
    for code in ("network", "auth", "model", "internal", "interrupted"):
        assert "Traceback" not in message_for(code) and "模型配置" not in message_for(code)


def test_orphan_running_turn_is_closed_after_restart(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "孤儿"}).json()
    store = app.state.harness.sessions.store
    store.record_turn("alice", session["id"], "old-turn", "running")
    with store.tx() as db:
        db.execute("UPDATE chat_turn SET created_at = '2000-01-01T00:00:00+00:00' WHERE id = 'old-turn'")
    detail = client.get(f"/api/sessions/{session['id']}").json()
    assert not detail.get("active_turn_id")
    page = client.get(f"/api/sessions/{session['id']}/turns/old-turn/events").json()
    assert page["turn"]["status"] == "error"
    assert any(e["type"] == "error" and e["data"].get("code") == "interrupted" for e in page["events"])


def test_stop_with_nothing_running_closes_stale_turn(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = client.post("/api/sessions", json={"title": "停"}).json()
    app.state.harness.sessions.store.record_turn("alice", session["id"], "stale", "running")
    result = client.post(f"/api/sessions/{session['id']}/turns/stale/stop").json()
    assert result["running"] is False
    page = client.get(f"/api/sessions/{session['id']}/turns/stale/events").json()
    assert page["turn"]["status"] == "stopped"


def test_disabled_tool_is_denied_and_confirm_policy_asks():
    from pathlib import Path

    from pulla.sdkhost.sandbox import SandboxRoots, decide_tool

    roots = SandboxRoots(workspace=Path("/tmp/pulla-policy-ws"))
    denied = decide_tool("Bash", {"command": "ls"}, roots, allow_bash=True, allow_fs=True, tool_policy={"Bash": "deny"})
    assert denied.action == "deny"
    ask = decide_tool("ListSkills", {}, roots, allow_bash=True, allow_fs=True, tool_policy={"ListSkills": "confirm"})
    assert ask.action == "confirm"
    remembered = decide_tool(
        "Bash", {"command": "make build"}, roots, allow_bash=True, allow_fs=True,
        command_allows=[{"tool": "Bash", "pattern": "make"}],
    )
    assert remembered.action == "allow"


def test_tool_policy_and_command_allows_api(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    tools = client.get("/api/settings/tools").json()["tools"]
    bash = next(item for item in tools if item["id"] == "Bash")
    assert bash["title"] == "运行命令" and bash["policy"] == "confirm"
    updated = client.put("/api/settings/tools", json={"policies": {"Bash": "deny"}}).json()["tools"]
    assert next(item for item in updated if item["id"] == "Bash")["policy"] == "deny"
    assert client.put("/api/settings/tools", json={"policies": {"Bash": "maybe"}}).status_code == 400
    settings = app.state.harness.settings
    allows = settings.add_command_allow("alice", "Bash", {"command": "npm test"})
    assert allows[0]["pattern"] == "npm"
    listed = client.get("/api/settings/command-allows").json()["allows"]
    assert listed and listed[0]["id"] == "Bash:npm"
    left = client.delete("/api/settings/command-allows/Bash:npm").json()["allows"]
    assert left == []


def test_job_preview_and_continue_session_check(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    preview = client.post("/api/jobs/preview", json={"schedule": "0 9 * * *"}).json()
    assert preview["next_run_at"]
    bad = client.post("/api/jobs/preview", json={"schedule": "garbage"})
    assert bad.status_code == 400 and "2026" not in bad.json()["error"] or bad.status_code == 400
    missing = client.post("/api/jobs", json={"prompt": "x", "schedule": "every 1h", "session_mode": "continue", "session_id": "nope"})
    assert missing.status_code == 400


def test_job_sessions_are_tagged_and_filterable(tmp_path):
    model = ScriptedModel([ModelTurn(text="定时回复。")])
    app = _app(tmp_path, model=model)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    job = client.post("/api/jobs", json={"title": "日报", "schedule": "every 1h", "prompt": "写日报"}).json()
    run = client.post(f"/api/jobs/{job['id']}/run").json()
    assert run["status"] == "ok" and run["session_id"]
    client.post("/api/sessions", json={"title": "手聊"})
    jobs_only = client.get("/api/sessions?source=job").json()["sessions"]
    chats_only = client.get("/api/sessions?source=chat").json()["sessions"]
    assert [s["source"] for s in jobs_only] == ["job"]
    assert all(s["source"] == "chat" for s in chats_only) and chats_only


def test_recent_turns_only_excerpt_job_results(tmp_path, backend):
    store = SessionStore(tmp_path / "harness.sqlite")
    text = "日" * 139 + "报📄"
    for source in ("job", "chat"):
        session = store.create("alice", workspace=str(tmp_path), source=source)
        store.record_turn("alice", session["id"], source)
        store.finish_turn(source, "done", {"text": text})

    excerpts = {row["source"]: row["excerpt"] for row in store.recent_turns("alice")}
    assert excerpts == {"job": text[:140], "chat": None}


def test_folders_tags_and_auto_title(tmp_path):
    model = ScriptedModel([ModelTurn(text="杭州西湖是著名景区。它很美。")])
    app = _app(tmp_path, model=model)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    folder = client.post("/api/session-folders", json={"name": "旅行"}).json()
    renamed = client.patch(f"/api/session-folders/{folder['id']}", json={"name": "出行"}).json()
    assert renamed["name"] == "出行"
    started = client.post("/api/sessions/start", json={"text": "你好"}).json()
    sid = started["session"]["id"]
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["title"] == "你好"  # The assistant cannot replace the user’s own words.
    moved = client.patch(f"/api/sessions/{sid}", json={"folder_id": folder["id"], "tags": ["杭州"]}).json()
    assert moved["folder_id"] == folder["id"] and moved["tags"] == ["杭州"]
    client.patch(f"/api/sessions/{sid}", json={"title": "我自己的标题"})
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "我自己的标题"
    client.delete(f"/api/session-folders/{folder['id']}")
    assert client.get(f"/api/sessions/{sid}").json()["folder_id"] is None


def test_manual_compact_writes_progress_and_trims_history(tmp_path):
    from pulla.sessions.service import _after_compact

    model = ScriptedModel([ModelTurn(text="第一条回复。")])
    app = _app(tmp_path, model=model)
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    started = client.post("/api/sessions/start", json={"text": "记住数字 42"}).json()
    sid = started["session"]["id"]
    result = client.post(f"/api/sessions/{sid}/compact", json={}).json()
    assert result["path"] == ".pulla/progress.md"
    detail = client.get(f"/api/sessions/{sid}").json()
    from pathlib import Path

    progress = Path(detail["workspace"]) / ".pulla" / "progress.md"
    assert progress.is_file() and "42" in progress.read_text(encoding="utf-8")
    history = _after_compact(detail["messages"], detail["workspace"])
    assert history[0]["role"] == "assistant" and "progress.md" in history[0]["body"]["text"]
    assert all(m.get("role") != "user" or "42" not in m["body"]["text"] for m in history[1:])
