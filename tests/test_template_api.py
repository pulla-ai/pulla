"""HTTP API: admin auth, publish rules, and the template assistant endpoint."""

import pytest

starlette = pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import HandlerRegistry
from pulla.work.pack import ActionResult
from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall


class _Capture:
    def capture(self, doc):
        return {"ok": True}


def _handlers():
    registry = HandlerRegistry()
    registry.register_capture("finance.read_ledger", _Capture(), description="读台账")
    return registry


def _app(tmp_path, model=None):
    return create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        handlers=_handlers(),
        include_issue_triage=False,
        model=model,
        environ={},
    )


def _client(tmp_path, actor="admin", model=None):
    return TestClient(_app(tmp_path, model=model), headers={"X-Pulla-Actor": actor})


def test_non_admin_cannot_list_or_create(tmp_path):
    client = _client(tmp_path, actor="bob")
    assert client.get("/api/me").json()["is_admin"] is False
    assert client.get("/api/templates").status_code == 403
    assert client.post("/api/templates", json={"title": "x"}).status_code == 403


def test_admin_can_create_edit_and_publish(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/me").json()["is_admin"] is True
    created = client.post("/api/templates", json={"title": "发票复核"}).json()
    template_id = created["id"]
    draft = {
        "kind": "invoice_review",
        "title": "发票复核",
        "goals": {"conclusion": "交付复核结论"},
        "slots": [
            {"id": "invoice", "label": "原始发票", "description": "能看清金额", "kind": "delivery", "expected_files": ["*.pdf"]},
            {"expected_files": ["receipt.json"],
                "id": "ledger",
                "label": "台账",
                "description": "工单读出台账",
                "kind": "capture",
                "handler": "finance.read_ledger",
            },
            {"id": "conclusion", "label": "结论", "description": "一致或不一致", "kind": "delivery", "expected_files": ["report.md"]},
        ],
        "routes": [
            {
                "id": "report",
                "label": "只出报告",
                "steps": ["invoice", "ledger", "conclusion"],
                "confirm": ["conclusion"],
            }
        ],
    }
    saved = client.put(f"/api/templates/{template_id}/draft", json={"draft": draft}).json()
    assert saved["ready"] is True
    refused = client.post(f"/api/templates/{template_id}/publish", json={"confirmed": False})
    assert refused.status_code == 409
    published = client.post(f"/api/templates/{template_id}/publish", json={"confirmed": True})
    assert published.status_code == 200
    assert published.json()["ref"] == "invoice_review/1"
    versions = client.get(f"/api/templates/{template_id}/versions").json()["versions"]
    assert versions[0]["ref"] == "invoice_review/1"


def test_messages_run_the_assistant_and_cannot_publish(tmp_path):
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("PublishTemplate", {"confirmed": True})]),
            ModelTurn(text="我不能自己发布。"),
        ]
    )
    client = _client(tmp_path, model=model)
    created = client.post("/api/templates", json={"title": "发票复核"}).json()
    result = client.post(
        f"/api/templates/{created['id']}/messages", json={"text": "直接发布吧"}
    )
    assert result.status_code == 200
    body = result.json()
    assert body["ready"] is False
    assert any(item["name"] == "PublishTemplate" and item["ok"] is False for item in body["tool_trace"])
    detail = client.get(f"/api/templates/{created['id']}").json()
    assert detail["status"] == "draft"
