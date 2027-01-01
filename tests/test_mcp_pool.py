"""MCP enterprise pool, subscriptions, freeze and degradation."""

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall
from pulla.mcp.client import McpError, StaticConnection, StaticConnector
from pulla.server.app import create_app
from pulla.templates.access import Access


def _app(tmp_path, model=None, connectors=None):
    return create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        model=model,
        connectors=connectors or {},
        environ={},
    )


def test_subscribe_from_catalog_and_reject_private_urls(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    registered = admin.post(
        "/api/enterprise/mcp",
        json={
            "name": "search",
            "title": "搜索",
            "transport": "stdio",
            "command": "python",
            "args": ["-m", "demo"],
            "auth_schema": [{"key": "token", "label": "令牌", "env": "SEARCH_TOKEN"}],
            "tools": [{"name": "query", "description": "搜索"}],
        },
    )
    assert registered.status_code == 201
    assert alice.post("/api/enterprise/mcp", json={"name": "x", "transport": "stdio", "command": "x"}).status_code == 403
    refused = alice.post(
        "/api/mcp/subscriptions",
        json={"service": "search", "url": "https://evil.example", "credentials": {"token": "secret-token"}},
    )
    assert refused.status_code == 409
    subscribed = alice.post(
        "/api/mcp/subscriptions",
        json={"service": "search", "credentials": {"token": "secret-token"}, "tools": ["query"]},
    )
    assert subscribed.status_code == 201
    body = subscribed.json()
    assert body["has_credentials"] is True
    assert body["credential_keys"] == ["token"]
    assert "secret-token" not in str(body)
    listed = alice.get("/api/mcp").json()["subscriptions"]
    assert "secret-token" not in str(listed)
    assert alice.get("/api/me").text.find("secret-token") == -1


def test_freeze_exposes_tools_and_degrades_on_failure(tmp_path):
    live = StaticConnection(tools=[{"name": "query", "description": "搜索"}], results={"query": {"hits": 2}})
    dead = StaticConnection(fail="服务掉线了")
    app = _app(tmp_path, connectors={"search": StaticConnector(live), "dead": StaticConnector(dead)})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    admin.post(
        "/api/enterprise/mcp",
        json={"name": "search", "transport": "stdio", "command": "searchd", "tools": [{"name": "query"}]},
    )
    admin.post(
        "/api/enterprise/mcp",
        json={"name": "dead", "transport": "stdio", "command": "deadd", "tools": []},
    )
    alice.post("/api/mcp/subscriptions", json={"service": "search"})
    alice.post("/api/mcp/subscriptions", json={"service": "dead"})
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("mcp__search__query", {"q": "发票"})]),
            ModelTurn(text="找到两条。"),
        ]
    )
    app.state.harness.sessions._model_override = model
    session = alice.post("/api/sessions", json={"title": "查一下"}).json()
    result = alice.post(f"/api/sessions/{session['id']}/messages", json={"text": "搜发票"})
    assert result.status_code == 200
    freeze = result.json()["freeze"]
    assert any(item["name"] == "mcp__search__query" for item in freeze["tools"])
    assert any(item["service"] == "dead" for item in freeze["degraded"])
    trace = result.json()["tool_trace"]
    call = next(item for item in trace if item["name"] == "mcp__search__query")
    assert call["ok"] is True
    assert call["output"]["hits"] == 2
    assert live.calls == [("query", {"q": "发票"})]


def test_chat_works_without_any_subscription(tmp_path):
    model = ScriptedModel([ModelTurn(text="没有 MCP 也可以聊。")])
    app = _app(tmp_path, model=model)
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={}).json()
    result = alice.post(f"/api/sessions/{session['id']}/messages", json={"text": "你好"})
    assert result.json()["text"] == "没有 MCP 也可以聊。"
    assert result.json()["freeze"]["tools"] == []


def test_synced_mcp_opens_once_on_first_use_and_rechecks_authority(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    calls, opened, closed = [], [], []
    tools = [{"name": "query", "readonly": True}, {"name": "removed", "readonly": True}]

    class Connection(StaticConnection):
        def close(self):
            closed.append(self)

    class Connector:
        def open(self, service, credentials):
            opened.append((service["_actor"], credentials["token"]))
            return Connection(tools=tools[:1], calls=calls, results={"query": {"ok": False}})

    mcp = _app(tmp_path, connectors={"data": Connector()}).state.harness.mcp
    mcp.register("admin", {"name": "data", "transport": "stdio", "command": "data", "tools": tools})
    for actor in ("alice", "bob"):
        mcp.subscribe(actor, {"service": "data", "credentials": {"token": actor}})
    query = "mcp__data__query"
    first, other = (mcp.freeze(a, readonly_only=True) for a in ("alice", "bob"))
    assert not opened and not closed and query in str(mcp.public_freeze(first))
    assert "alice" not in str(mcp.public_freeze(first))
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda _: mcp.call(first, query), range(3))) == [{"ok": False}] * 3
    assert opened == [("alice", "alice")] and len(calls) == 3
    with pytest.raises(McpError, match="未提供"):
        mcp.call(first, "mcp__data__removed")
    mcp.update_subscription("alice", "data", {"tools": []})
    with pytest.raises(McpError):
        mcp.call(first, query)
    mcp.set_tools("admin", "data", [{"name": "query", "readonly": False}])
    with pytest.raises(McpError):
        mcp.call(other, query)
    mcp.set_tools("admin", "data", [dict(tools[0], seal_for_work=True)])
    with pytest.raises(McpError, match="封印"):
        mcp.call(other, query)
    mcp.set_tools("admin", "data", tools)
    assert len(opened) == 1 and len(calls) == 3
    mcp.call(other, query)
    assert opened[-1] == ("bob", "bob")
    mcp.close_freeze(first)
    mcp.close_freeze(other)
    assert len(closed) == 2
    with pytest.raises(McpError):
        mcp.call(first, query)
    assert len(opened) == 2


def test_synced_mcp_unavailable_only_on_use_and_revocation_during_connect(tmp_path):
    tools = [{"name": "lookup", "readonly": True}]
    conn = StaticConnection(tools=tools, fail="服务离线")
    mcp = _app(tmp_path, connectors={"docs": StaticConnector(conn)}).state.harness.mcp
    mcp.register("admin", {"name": "docs", "transport": "stdio", "command": "docs", "tools": tools})
    name = "mcp__docs__lookup"
    frozen = mcp.freeze("alice", work_tools=[name], readonly_only=True)
    assert not frozen["degraded"] and frozen["tools"][0]["name"] == name
    with pytest.raises(McpError, match="服务离线"):
        mcp.call(frozen, name)
    mcp.close_freeze(frozen)
    mcp.subscribe("alice", {"service": "docs"})
    frozen = mcp.freeze("alice")
    conn.fail = None
    conn.list_tools = lambda: (mcp.unsubscribe("alice", "docs"), tools)[1]
    with pytest.raises(McpError, match="权限"):
        mcp.call(frozen, name)
    assert not conn.calls
    mcp.close_freeze(frozen)


def test_close_during_first_use_releases_late_mcp_without_call(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    opened, resume, closed = Event(), Event(), Event()

    class Slow(StaticConnection):
        def list_tools(self):
            opened.set()
            assert resume.wait(3)
            return self.tools

        def close(self):
            closed.set()

    conn = Slow(tools=[{"name": "send"}])
    mcp = _app(tmp_path, connectors={"mail": StaticConnector(conn)}).state.harness.mcp
    mcp.register("admin", {"name": "mail", "transport": "stdio", "command": "mail", "tools": conn.tools})
    mcp.subscribe("alice", {"service": "mail"})
    frozen = mcp.freeze("alice")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(mcp.call, frozen, "mcp__mail__send")
        try:
            assert opened.wait(2)
            mcp.close_freeze(frozen)
        finally:
            resume.set()
        with pytest.raises(McpError, match="已结束"):
            pending.result(timeout=2)
    assert closed.is_set() and not conn.calls
