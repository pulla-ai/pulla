"""Model settings never leak keys; browser is a platform boundary, not MCP."""

from pathlib import Path

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.browser.runtime import FakeBrowser, UnavailableBrowser
from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall
from pulla.server.app import create_app
from pulla.templates.access import Access


def test_settings_do_not_return_keys_and_do_not_source_dotenv(tmp_path):
    # A .env sitting next to the data dir must not be read by the program.
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-dotenv-file-should-be-ignored\n", encoding="utf-8")
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    viewed = alice.get("/api/settings/model").json()
    assert viewed["configured"] is False
    assert "api_key" not in viewed
    assert "from-dotenv" not in str(viewed)
    saved = alice.put(
        "/api/settings/model",
        json={"api_key": "fixture-key-user-supplied", "model": "deepseek-chat", "base_url": "https://api.deepseek.com/anthropic"},
    ).json()
    assert saved["configured"] is True
    assert saved["model"] == "deepseek-chat"
    assert "fixture-key-user-supplied" not in str(saved)
    again = alice.get("/api/settings/model").json()
    assert "fixture-key-user-supplied" not in str(again)
    # Env wins over the file, and still is not echoed.
    app2 = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_API_KEY": "fixture-key-from-env", "PULLA_MODEL": "env-model"},
    )
    bob = TestClient(app2, headers={"X-Pulla-Actor": "bob"})
    public = bob.get("/api/settings/model").json()
    assert public["source"] == "env"
    assert public["model"] == "env-model"
    assert "fixture-key-from-env" not in str(public)
    # The source file was not executed.
    src = Path(__file__).resolve().parents[1] / "src" / "pulla"
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "load_dotenv" not in text
        assert "source .env" not in text


def test_unavailable_browser_is_honest_and_not_an_mcp_tool(tmp_path):
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("Browser", {"action": "open", "params": {"url": "https://example.com"}})]),
            ModelTurn(text="浏览器还没就绪。"),
        ]
    )
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        model=model,
        browser=UnavailableBrowser(),
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    status = alice.get("/api/browser/status").json()
    assert status["available"] is False
    session = alice.post("/api/sessions", json={}).json()
    result = alice.post(f"/api/sessions/{session['id']}/messages", json={"text": "打开网页"})
    # The tool is not advertised when unavailable, so the scripted call is denied.
    trace = result.json()["tool_trace"]
    assert trace[0]["name"] == "Browser"
    assert trace[0]["ok"] is False


def test_injected_browser_can_be_called(tmp_path):
    browser = FakeBrowser()
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("Browser", {"action": "open", "params": {"url": "https://example.com"}})]),
            ModelTurn(text="已经打开示例页。"),
        ]
    )
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        model=model,
        browser=browser,
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    assert alice.get("/api/browser/status").json()["available"] is True
    session = alice.post("/api/sessions", json={}).json()
    result = alice.post(f"/api/sessions/{session['id']}/messages", json={"text": "打开 example.com"})
    assert result.json()["text"] == "已经打开示例页。"
    assert browser.pages == ["https://example.com"]
