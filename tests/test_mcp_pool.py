"""MCP enterprise pool, subscriptions, freeze and degradation."""

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall
from pulla.mcp.client import StaticConnection, StaticConnector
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
        json={"name": "dead", "transport": "stdio", "command": "deadd", "tools": [{"name": "noop"}]},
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
