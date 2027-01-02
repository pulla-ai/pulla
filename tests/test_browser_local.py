"""Item 10: local browser runtime contract, pane routes, controlled web access.

No Chrome is started: the worker process is a tiny Python stand-in that
speaks the same newline JSON protocol as worker.mjs.
"""

import asyncio
import json
import os
import sys
import urllib.error
from pathlib import Path

import pytest

from pulla.browser import net
from pulla.browser.local import LocalBrowser
from pulla.browser.net import Http, NetError, WebAccess, html_to_text, parse_bing
from pulla.browser.runtime import bind_browser
from pulla.browser.session import BrowserRuntimeError, BrowserWorker

FAKE_WORKER = r'''
import json, sys
state = {"available": True, "started": False, "tabs": [], "control": "agent", "reason": ""}
for line in sys.stdin:
    m = json.loads(line)
    op, p, ws = m["op"], m.get("params") or {}, m.get("workspace")
    try:
        if op in {"open", "execute"}: state["control"] = "agent"
        if op == "initialize":
            out = {"initialized": True, "state_dir": p["state_dir"]}
        elif op == "open":
            state.update(started=True, tabs=[{"id": "tab-1", "url": p["url"], "active": True}])
            out = {"url": p["url"], "workspace": ws, "state": dict(state)}
        elif op == "ensure_view":
            state["started"] = True
            out = dict(state)
        elif op == "preview":
            if not state["started"] and not p.get("start"):
                out = {"started": False}
            else:
                state["started"] = True
                out = {"started": True, "url": "https://example.com/", "data": "AAAA", "mime": "image/jpeg",
                       "tabs": [{"id": "page", "url": "https://example.com/"}], "active_tab": "page", "after": p.get("after"),
                       "viewport": {"width": int(p.get("width", 1280)), "height": int(p.get("height", 720))}, "control": state["control"]}
        elif op == "takeover":
            state["control"] = "human"; out = dict(state)
        elif op == "release":
            state["control"] = "agent"; out = dict(state)
        elif op == "human":
            if state["control"] != "human":
                raise RuntimeError("请先接管浏览器再操作。")
            out = {"ok": True, "kind": p["kind"]}
        elif op == "status":
            out = dict(state)
        elif op == "handoff":
            state["control"] = "human"; state["started"] = True; state["reason"] = p.get("reason", ""); out = dict(state)
        elif op == "execute":
            out = {"output": "ran", "workspace": ws, "aliases": p["_file_policy"].get("aliases", {})}
        else:
            if state["control"] == "human":
                raise RuntimeError("Browser is controlled by the user.")
            out = {"op": op, "workspace": ws, "state": dict(state)}
        print(json.dumps({"id": m["id"], "result": out}), flush=True)
    except Exception as exc:
        print(json.dumps({"id": m["id"], "error": str(exc)}), flush=True)
'''


@pytest.mark.parametrize("initialized", [False, True])
def test_worker_exit_retains_stage_stderr_and_code(tmp_path, initialized):
    script = """
import json, sys
request = json.loads(sys.stdin.readline())
if sys.argv[1] == "True":
    print(json.dumps({"id": request["id"], "result": {}}), flush=True)
    sys.stdin.readline()
print("worker failed", file=sys.stderr)
sys.exit(17)
"""

    async def run():
        worker = BrowserWorker(state_dir=tmp_path, env=os.environ,
                               command=[sys.executable, "-u", "-c", script, str(initialized)])
        try:
            with pytest.raises(BrowserRuntimeError) as err:
                await worker.request("preview", {"start": True}, workspace=str(tmp_path))
            message = str(err.value)
            assert "worker failed" in message and "退出码 17" in message
            assert ("启动失败" in message) is not initialized
            assert ("页面脚本变量已丢失" in message) is initialized
        finally:
            await worker.close()

    asyncio.run(run())


@pytest.fixture
def runtime(tmp_path):
    worker = tmp_path / "fake_worker.py"
    worker.write_text(FAKE_WORKER, encoding="utf-8")
    browser = LocalBrowser(tmp_path / "data", node=sys.executable, worker=worker, environ={})
    yield browser
    browser.shutdown()


def test_profile_lives_under_account_and_files_in_session(runtime, tmp_path):
    ws = tmp_path / "data" / "accounts" / "alice" / "sessions" / "s1"
    ws.mkdir(parents=True)
    bound = bind_browser(runtime, actor="alice", workspace=ws)
    assert bound.available()
    result = bound.call("Browser", {"action": "open", "params": {"url": "https://example.com"}})
    assert result["workspace"] == str(ws)
    from pulla.accounts import account_browser_dir

    assert runtime._workers["alice"].state_dir == account_browser_dir(tmp_path / "data", "alice")
    assert runtime.status("alice")["started"] is True
    executed = bound.call("BrowserExecute", {"code": "1"})
    assert executed["output"] == "ran"
    aliases = executed["aliases"]
    assert aliases["/pulla/shared"] == aliases["/pulla/files"]
    assert list(aliases).index("/pulla/shared") < list(aliases).index("/pulla")
    # Another account never shares the worker / profile.
    bind_browser(runtime, actor="bob", workspace=tmp_path / "b").call("Browser", {"action": "status"})
    assert runtime._workers["bob"].state_dir != runtime._workers["alice"].state_dir


def test_bad_arguments_are_reported_not_raised(runtime, tmp_path):
    bound = runtime.for_session(actor="alice", workspace=tmp_path)
    assert "timeout_s" in bound.call("Browser", {"action": "open", "timeout_s": 5000})["error"]
    assert "不支持" in bound.call("Browser", {"action": "rm -rf"})["error"]


def test_takeover_input_and_release(runtime, tmp_path):
    assert runtime.view("alice", "preview", {})["started"] is False  # no launch from a passive poll
    assert runtime.view("alice", "takeover")["control"] == "human"
    assert runtime.view("alice", "input", {"kind": "type", "text": "secret"})["ok"] is True
    assert runtime.view("alice", "release")["control"] == "agent"
    assert "error" in runtime.view("alice", "input", {"kind": "click", "x": 1, "y": 1})


def test_agent_reclaims_for_actions_but_status_preserves_human_control(runtime, tmp_path):
    bound = runtime.for_session(actor="alice", workspace=tmp_path)
    runtime.view("alice", "takeover")
    assert bound.call("Browser", {"action": "status"})["control"] == "human"
    assert bound.call("Browser", {"action": "open", "params": {"url": "https://example.com"}})["state"]["control"] == "agent"


def test_handoff_returns_without_blocking_the_turn(runtime, tmp_path):
    import time
    bound = runtime.for_session(actor="alice", workspace=tmp_path)
    start = time.monotonic()
    result = bound.call("Browser", {"action": "handoff", "params": {"reason": "请登录"}})
    assert time.monotonic() - start < 2
    assert result["control"] == "human"
    assert runtime.view("alice", "preview", {})["started"] is True
    assert bound.call("Browser", {"action": "open", "params": {"url": "https://example.com"}})["state"]["control"] == "agent"


def test_pane_routes_are_per_account(runtime, tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    from pulla.server.app import create_app
    from pulla.templates.access import Access

    app = create_app(tmp_path / "data", access=Access(admins=frozenset({"admin"})), include_issue_triage=False, browser=runtime, environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    status = alice.get("/api/browser/status").json()
    assert status["available"] is True and status["runtime"] == "local"
    assert "web" in status
    assert alice.get("/api/browser/preview").json()["started"] is False
    assert alice.post("/api/browser/takeover").json()["control"] == "human"
    frame = alice.get("/api/browser/preview").json()
    assert frame["started"] is True and frame["data"]
    cached = alice.get("/api/browser/status").json()
    assert cached["active_tab"] == "page" and cached["tabs"] == frame["tabs"]
    assert "data" not in runtime._workers["alice"].state
    response = alice.get("/api/browser/preview?width=540&height=630&after=frame-1")
    assert response.headers["cache-control"] == "no-store"
    resized = response.json()
    assert resized["after"] == "frame-1"
    assert resized["viewport"] == {"width": 540, "height": 630}
    assert alice.post("/api/browser/input", json={"kind": "press", "key": "Enter"}).json()["ok"] is True
    assert alice.post("/api/browser/input", json={"kind": "shell"}).status_code == 400
    # Bob's browser is untouched and he cannot type into Alice's.
    assert bob.post("/api/browser/input", json={"kind": "type", "text": "x"}).status_code == 409
    assert alice.post("/api/browser/release").json()["control"] == "agent"
    assert TestClient(app).get("/api/browser/preview").status_code == 401


def test_unavailable_runtime_routes_say_so(tmp_path):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    from pulla.browser.runtime import UnavailableBrowser
    from pulla.server.app import create_app
    from pulla.templates.access import Access

    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, browser=UnavailableBrowser(), environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    response = alice.get("/api/browser/preview")
    assert response.status_code == 503
    assert response.json()["available"] is False


# -- controlled web access ---------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.1.2.3", "192.168.0.8", "172.20.0.1", "169.254.169.254", "100.100.1.1", "::1", "printer.local"])
def test_private_hosts_are_refused(host):
    with pytest.raises(NetError):
        net._host_allowed(host)


def test_public_and_fake_ip_hosts_pass(monkeypatch):
    net._host_allowed("93.184.216.34")
    with pytest.raises(NetError):
        net._host_allowed("198.18.0.12")
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("198.18.0.12", 80))])
    net._host_allowed("www.example.com")


def test_direct_fetch_rechecks_changed_dns_before_connecting(monkeypatch):
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", (next(answers), 80))])
    with pytest.raises(NetError, match="内网"):
        Http(getproxies=lambda: {}).get("http://public.example/")


class _Response:
    def __init__(self, status, body, headers):
        self.status, self._body, self.headers = status, body, headers

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_redirect_into_private_network_is_refused(monkeypatch):
    class Opener:
        def open(self, request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 302, "Found", {"Location": "http://127.0.0.1:8780/api/sessions"}, None)

    monkeypatch.setattr(net, "_opener", lambda proxies: Opener())
    http = Http(getproxies=lambda: {})
    with pytest.raises(NetError):
        http.get("https://93.184.216.34/")


def test_proxy_failure_falls_back_to_direct(monkeypatch):
    seen = []

    class Opener:
        def __init__(self, proxies):
            self.proxies = proxies

        def open(self, request, timeout=None):
            seen.append(dict(self.proxies))
            if self.proxies:
                raise urllib.error.URLError("proxy down")
            return _Response(200, b"<html><title>T</title><body><p>Hi</p></body></html>", {"Content-Type": "text/html; charset=utf-8"})

    monkeypatch.setattr(net, "_opener", lambda proxies: Opener(proxies))
    http = Http(getproxies=lambda: {"https": "http://127.0.0.1:7890"}, check_host=lambda h: None)
    page = WebAccess(http=http, environ={}).fetch("https://example.com")
    assert page["title"] == "T" and "Hi" in page["text"]
    assert seen == [{"https": "http://127.0.0.1:7890"}, {}]


class FakeHttp:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, *, timeout=None, headers=None):
        self.calls.append(url)
        for key, value in self.pages.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return 200, {"Content-Type": "text/html; charset=utf-8"}, value.encode(), url
        raise NetError("unreachable")


BING = '<li class="b_algo"><h2><a href="https://playwright.dev/">Playwright</a></h2><div class="b_caption"><p>Fast &amp; reliable</p></div></li>'


def test_search_falls_back_and_remembers_engine():
    http = FakeHttp({"bing.com": NetError("timeout"), "baidu.com": '<div class="result c-container" mu="https://a.cn/"><h3 class="t"><a href="https://www.baidu.com/link?url=x">甲</a></h3><span class="content-right_1">摘要</span></div><div id="page">'})
    web = WebAccess(http=http, environ={})
    found = web.search("测试")
    assert found["engine"] == "baidu"
    assert found["results"][0] == {"title": "甲", "url": "https://a.cn/", "snippet": "摘要"}
    assert web._engine_order()[0] == "baidu"


def test_search_reports_all_failures():
    web = WebAccess(http=FakeHttp({}), environ={})
    result = web.handle("SearchWeb", {"query": "x"})
    assert "内置浏览器" in result["error"]


def test_parsers_and_text():
    assert parse_bing(BING) == [{"title": "Playwright", "url": "https://playwright.dev/", "snippet": "Fast & reliable"}]
    title, text = html_to_text("<html><head><title> A </title><script>x()</script></head><body><h1>B</h1><p>C</p></body></html>")
    assert title == "A" and "x()" not in text and text.splitlines()[0] == "B"


def test_chat_profile_advertises_web_tools(tmp_path):
    from pulla.harness.chat import ChatHandler, chat_profile

    profile = chat_profile(web_available=True)
    assert {"SearchWeb", "FetchWeb"} <= set(profile.allowed_tools)

    class Web:
        def available(self):
            return True

        def handle(self, name, arguments):
            return {"name": name, **arguments}

    class Skills:
        def resolve_all(self, *a, **k):
            return []

    from pulla.sessions.workspace import Workspace

    handler = ChatHandler(workspace=Workspace(tmp_path / "w"), skills=Skills(), actor="alice", web=Web())
    assert handler.handle("SearchWeb", {"query": "q"}) == {"name": "SearchWeb", "query": "q"}


def test_sdk_builtin_web_tools_stay_off_by_default():
    from pulla.sdkhost import options

    assert {"WebFetch", "WebSearch"} <= set(options.DISALLOWED)
    assert set(options.NETWORK_BUILTINS) == {"WebFetch", "WebSearch"}


def test_sdk_tool_result_carries_screenshot(tmp_path):
    from pulla.sdkhost.tools import _as_result

    png = tmp_path / "s.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert len(_as_result({"path": str(png), "mime": "image/png"})["content"]) == 1
    result = _as_result({"path": str(png), "mime": "image/png"}, workspace=png.parent)
    assert result["content"][1]["type"] == "image"
    assert json.loads(result["content"][0]["text"])["mime"] == "image/png"


def test_sdk_tool_failure_is_not_reported_as_success():
    from pulla.sdkhost.tools import _as_result

    from pulla.execution import ToolFailure

    data = {"error": "page.goto: Timeout 30000ms exceeded", "state": {"started": True}}
    assert not _as_result(data).get("is_error")
    result = _as_result(ToolFailure(data))
    assert result["is_error"] is True
    assert json.loads(result["content"][0]["text"])["state"]["started"] is True
    assert not _as_result({"text": "a log containing the word error"}).get("is_error", False)


def test_browser_error_survives_the_real_sdk_mcp_adapter():
    import asyncio
    from mcp import types
    from pulla.sdkhost.tools import build_mcp_servers
    from pulla.harness.runtime import InProcessTool

    from pulla.execution import ToolFailure
    server = build_mcp_servers([InProcessTool('Browser', 'test', {'type': 'object', 'properties': {}}, lambda args: ToolFailure(error='page timeout'))])['pulla']['instance']
    async def run():
        params = types.CallToolRequestParams(name='Browser', arguments={})
        if hasattr(server, '_request_handlers'):  # MCP 2.x
            result = await server._request_handlers['tools/call'].handler(None, params)
        else:
            result = (await server.request_handlers[types.CallToolRequest](types.CallToolRequest(method='tools/call', params=params))).root
        assert result.model_dump(by_alias=True)["isError"] is True
        assert 'page timeout' in result.content[0].text
    asyncio.run(run())


def test_existing_login_snapshot_is_made_owner_only(tmp_path):
    from pulla.browser.local import LocalBrowser, secure_login_snapshot

    profile = tmp_path / "accounts" / "alice" / "browser"
    profile.mkdir(parents=True)
    snap = profile / "storage.json"
    snap.write_text("{}", encoding="utf-8")
    snap.chmod(0o644)
    secure_login_snapshot(profile)
    assert (snap.stat().st_mode & 0o777) == 0o600
    # Opening the runtime also tightens any already-written snapshots.
    snap.chmod(0o644)
    LocalBrowser(tmp_path, environ={}, node="/usr/bin/true")
    assert (snap.stat().st_mode & 0o777) == 0o600
