"""MCP discovery (list_tools), health checks, read/write flags, per-tool subscription toggles."""

import sys
from pathlib import Path

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.bindings import chat_request
from pulla.mcp.client import StaticConnection, StaticConnector
from pulla.mcp.service import merge_tools
from pulla.server.app import create_app
from pulla.templates.access import Access

STUB = str(Path(__file__).parent / "fixtures" / "mcp_stub_server.py")


def _app(tmp_path, connectors=None):
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        connectors=connectors or {},
        environ={},
    )
    from pulla.mcp.client import StdioConnection, HttpConnection
    def protocol_fixture(service, credentials):
        service = {k:v for k,v in service.items() if k != "_data_dir"}
        return (StdioConnection if service["transport"] == "stdio" else HttpConnection).open(service, credentials)
    app.state.harness.mcp.hub.factory = protocol_fixture
    return app


def _stub(name="stub", *args):
    return {"name": name, "title": "测试桩", "transport": "stdio", "command": sys.executable, "args": [STUB, *args]}


def test_discover_stdio_pulls_tools_with_readonly_inference(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(admin.app, headers={"X-Pulla-Actor": "alice"})
    assert alice.post("/api/enterprise/mcp/discover", json=_stub()).status_code == 403
    found = admin.post("/api/enterprise/mcp/discover", json=_stub())
    assert found.status_code == 200, found.text
    body = found.json()
    assert body["ok"] is True and body["status"] == "ok"
    tools = {item["name"]: item for item in body["tools"]}
    assert set(tools) == {"search_docs", "create_ticket", "delete_all"}  # follows nextCursor
    assert tools["search_docs"]["readonly"] is True and tools["search_docs"]["readonly_source"] == "annotation"
    assert tools["create_ticket"]["readonly"] is False and tools["create_ticket"]["destructive"] is False
    assert tools["delete_all"]["readonly"] is False and tools["delete_all"]["readonly_source"] == "default"
    assert tools["search_docs"]["description"] == "搜索文档"
    assert tools["search_docs"]["input_schema"]["properties"]["q"]["type"] == "string"
    # Discovery alone does not register anything.
    assert admin.get("/api/enterprise/mcp").json()["services"] == []


def test_discover_content_length_framing(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    payload = _stub("legacy", "--content-length")
    payload["framing"] = "content-length"
    body = admin.post("/api/enterprise/mcp/discover", json=payload).json()
    assert body["ok"] is True
    assert len(body["tools"]) == 3


def test_discover_failure_reports_reason_without_secret(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    payload = _stub("crash", "--crash")
    payload["auth_schema"] = [{"key": "token", "env": "STUB_TOKEN"}]
    payload["credentials"] = {"token": "fixture-key-very-secret-123"}
    body = admin.post("/api/enterprise/mcp/discover", json=payload).json()
    assert body["ok"] is False
    assert "进程已结束" in body["error"]
    assert "fixture-key-very-secret-123" not in str(body)
    assert "***" in body["error"]
    missing = admin.post(
        "/api/enterprise/mcp/discover",
        json={"name": "nope", "transport": "stdio", "command": "/definitely/not/here"},
    ).json()
    assert missing["ok"] is False and "无法启动" in missing["error"]
    down = admin.post(
        "/api/enterprise/mcp/discover",
        json={"name": "web", "transport": "http", "url": "http://127.0.0.1:9/mcp"},
    ).json()
    assert down["ok"] is False and "无法连接" in down["error"]


def test_silent_server_times_out(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    payload = _stub("silent", "--silent")
    payload["config"] = {"timeout": 1}
    payload["timeout"] = 1
    # stdio config only keeps command/args; use service config timeout via register path
    from pulla.mcp.client import StdioConnection, McpError

    service = {"name": "silent", "transport": "stdio", "config": {"command": sys.executable, "args": [STUB, "--silent"]}}
    with pytest.raises(McpError, match="没有响应"):
        StdioConnection.open(service, {}, timeout=1)


def test_register_check_sync_and_admin_override_survives(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    tools = admin.post("/api/enterprise/mcp/discover", json=_stub()).json()["tools"]
    # Admin marks delete_all... and create_ticket as read-only by mistake, then fixes one.
    for item in tools:
        if item["name"] == "create_ticket":
            item["readonly"] = True
            item["readonly_source"] = "admin"
    payload = {**_stub(), "tools": [t for t in tools if t["name"] != "delete_all"]}
    created = admin.post("/api/enterprise/mcp", json=payload)
    assert created.status_code == 201
    assert created.json()["health"]["status"] == "unknown"
    checked = admin.post("/api/enterprise/mcp/stub/check", json={}).json()
    assert checked["ok"] is True
    assert checked["added"] == ["delete_all"]
    assert checked["health"]["status"] == "ok" and checked["health"]["checked_at"]
    synced = admin.post("/api/enterprise/mcp/stub/check", json={"sync": True}).json()
    by_name = {t["name"]: t for t in synced["service"]["tools"]}
    assert set(by_name) == {"search_docs", "create_ticket", "delete_all"}
    assert by_name["create_ticket"]["readonly"] is True  # admin choice kept
    assert by_name["search_docs"]["readonly"] is True
    health = admin.get("/api/enterprise/mcp/health").json()["health"]
    assert health["stub"]["status"] == "ok"
    listed = admin.get("/api/enterprise/mcp").json()["services"][0]
    assert listed["health"]["status"] == "ok"


def test_check_degraded_when_declared_tool_missing(tmp_path):
    live = StaticConnection(tools=[{"name": "query"}])
    admin = TestClient(_app(tmp_path, {"svc": StaticConnector(live)}), headers={"X-Pulla-Actor": "admin"})
    admin.post("/api/enterprise/mcp", json={"name": "svc", "transport": "stdio", "command": "x", "tools": ["query", "gone"]})
    body = admin.post("/api/enterprise/mcp/svc/check", json={}).json()
    assert body["status"] == "degraded" and "gone" in body["error"]
    dead = StaticConnection(fail="服务掉线了")
    admin2 = TestClient(_app(tmp_path / "b", {"svc": StaticConnector(dead)}), headers={"X-Pulla-Actor": "admin"})
    admin2.post("/api/enterprise/mcp", json={"name": "svc", "transport": "stdio", "command": "x", "tools": ["query"]})
    body = admin2.post("/api/enterprise/mcp/svc/check", json={}).json()
    assert body["status"] == "down" and body["health"]["error"] == "服务掉线了"


def test_subscription_toggles_single_tools_and_readonly_auto_allow(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    tools = admin.post("/api/enterprise/mcp/discover", json=_stub()).json()["tools"]
    admin.post("/api/enterprise/mcp", json={**_stub(), "tools": tools})
    alice.post("/api/mcp/subscriptions", json={"service": "stub"})
    bad = alice.patch("/api/mcp/subscriptions/stub", json={"tools": ["nope"]})
    assert bad.status_code == 400
    ok = alice.patch("/api/mcp/subscriptions/stub", json={"tools": ["search_docs", "create_ticket"]})
    assert ok.status_code == 200 and ok.json()["tools"] == ["search_docs", "create_ticket"]
    mcp = app.state.harness.mcp
    frozen = mcp.freeze("alice")
    try:
        names = {item["name"]: item for item in frozen["tools"]}
        assert set(names) == {"mcp__stub__search_docs", "mcp__stub__create_ticket"}
        assert names["mcp__stub__search_docs"]["readonly"] is True
        assert names["mcp__stub__create_ticket"]["readonly"] is False
        public = mcp.public_freeze(frozen)
        assert {t["name"]: t["readonly"] for t in public["tools"]}["mcp__stub__search_docs"] is True
        assert mcp.call(frozen, "mcp__stub__search_docs", {"q": "x"})["content"][0]["text"] == "called search_docs"
        from pulla.mcp.client import McpError

        with pytest.raises(McpError):
            mcp.call(frozen, "mcp__stub__delete_all", {})

        class _Skills:
            def resolve_all(self, actor, workspace=None):
                return []

        class _Ws:
            root = tmp_path

        request = chat_request(
            session_id="s", actor="alice", text="hi", workspace=_Ws(), skills=_Skills(),
            frozen_mcp=frozen, mcp_service=mcp,
        )
        allow = {tool.name: tool.auto_allow for tool in request.tools if tool.name.startswith("mcp__stub__")}
        assert allow == {"mcp__stub__search_docs": True, "mcp__stub__create_ticket": False}
    finally:
        mcp.close_freeze(frozen)
    # Session freeze records health too.
    assert admin.get("/api/enterprise/mcp/health").json()["health"]["stub"]["status"] == "ok"


def test_merge_tools_prefers_live_but_keeps_admin_flag():
    merged = merge_tools(
        [{"name": "a", "description": "new", "annotations": {"readOnlyHint": False}}, {"name": "b"}],
        [{"name": "a", "readonly": True, "readonly_source": "admin"}, {"name": "c"}],
    )
    assert [t["name"] for t in merged] == ["a", "b"]
    assert merged[0]["readonly"] is True and merged[0]["description"] == "new"
