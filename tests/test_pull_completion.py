"""Pull-based order completion regressions:
1. OA subtraction: no assign-reviewer, transfer, collaborators, or pending_me scope; private vs enterprise_archive visibility; continues handoff.
2. Admin template-studio fast-path card (ProposeTemplateDesign) exposed only to admins + studio launch with title/brief/domain.
3. HTTP sealed handler fixes: no silent credential_headers overwrite of explicit Authorization header, native JSON types & dot-path slot_data, transparent receipt status error & recoverable request_id on forge.test failure.
4. End-to-end distill-skill -> save personal skill -> visible in personal skill list.
5. Honest template publish guidance in template_context_block when unbound external action exists.
"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from pulla.harness.prompts import template_context_block
from pulla.harness.work_tools import discovery_tools
from pulla.server.app import create_app
from pulla.secrets import SecretBox
from pulla.templates.access import Access
from pulla.work.errors import Conflict
from pulla.work.sealed_runner import SealedHandler


def _setup(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    return app, admin, alice, bob


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def test_oa_routes_removed_and_private_visibility_enforced(tmp_path):
    app, admin, alice, bob = _setup(tmp_path)
    # 1. pending_me scope rejected; collaborators endpoint removed.
    assert alice.get("/api/ledger", params={"scope": "pending_me"}).status_code == 400
    assert alice.get("/api/work/collaborators").status_code == 404

    # 2. Publish a private-visibility template and verify colleagues cannot see it even after completion,
    # while admin & owner can.
    created = _ok(admin.post("/api/templates", json={"title": "薪资个税核对"}))
    tid = created["id"]
    draft = dict(created["draft"])
    draft.update(
        {
            "kind": "private_payroll",
            "title": "薪资个税核对",
            "domain": "hr",
            "visibility": "private",
            "opening_fields": [],
            "slots": [
                {
                    "id": "summary",
                    "label": "核对结论",
                    "description": "填写核对结果",
                    "kind": "delivery",
                    "optional": False,
                    "stoppable": True,
                    "expected_files": ["summary.md"],
                }
            ],
            "routes": [{"id": "standard", "label": "标准路线", "steps": ["summary"], "confirm": []}],
            "goals": {"standard": "已完成薪资核对。", "summary": "完成核对"},
        }
    )
    _ok(admin.put(f"/api/templates/{tid}/draft", json={"draft": draft}))
    _ok(admin.post(f"/api/templates/{tid}/publish", json={"confirmed": True}))

    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(alice.post("/api/work/open/preview", json={"session_id": sid, "kind": "private_payroll", "intent": "12月薪资核对", "scope": {}}))
    order = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    oid = order["order_id"]
    root = f"/api/work/private_payroll/{oid}"
    sha = _ok(alice.post(root + "/artifacts", content=b"# Payroll Summary\n"))["sha256"]
    _ok(alice.post(root + "/steps/summary/deliver", json={"data": {"summary": "核对无误"}, "files": [{"filename": "summary.md", "sha256": sha}]}))

    # Colleague bob cannot see private archive; admin and owner can.
    assert bob.get(f"/api/ledger/private_payroll/{oid}/share").status_code == 404
    assert _ok(alice.get(f"/api/ledger/private_payroll/{oid}/share"))["goal_met"] is True
    assert _ok(admin.get(f"/api/ledger/private_payroll/{oid}/share"))["goal_met"] is True


def test_admin_template_studio_fast_path_card_and_launch(tmp_path):
    app, admin, alice, _ = _setup(tmp_path)
    board = app.state.harness.sessions.workbench
    sid_admin = _ok(admin.post("/api/sessions", json={}))["id"]
    sid_alice = _ok(alice.post("/api/sessions", json={}))["id"]

    # ProposeTemplateDesign is ONLY exposed to admins, never regular members.
    admin_tool_names = {t.name for t in discovery_tools(board, "admin", sid_admin)}
    alice_tool_names = {t.name for t in discovery_tools(board, "alice", sid_alice)}
    assert "ProposeTemplateDesign" in admin_tool_names
    assert "ProposeTemplateDesign" not in alice_tool_names

    # Calling ProposeTemplateDesign sets a clean template_design work_card on the admin's session.
    res = board.card(
        "admin",
        sid_admin,
        "ProposeTemplateDesign",
        {"title": "服务费核对制度", "brief": "核对渠道服务费账单、对比合同阶梯并归档审批结论", "domain": "finance"},
    )
    assert res["shown"] is True
    sess = _ok(admin.get(f"/api/sessions/{sid_admin}"))
    assert sess["work_card"]["type"] == "template_design"
    assert sess["work_card"]["title"] == "服务费核对制度"

    # Clicking the card calls /api/builder/studio with source_session_id + title/brief/domain.
    studio = _ok(
        admin.post(
            "/api/builder/studio",
            json={
                "source_session_id": sid_admin,
                "title": "服务费核对制度",
                "domain": "finance",
                "brief": "核对渠道服务费账单并归档",
            },
        )
    )
    assert studio["template_id"] and studio["session_id"]
    tpl = _ok(admin.get(f"/api/templates/{studio['template_id']}"))
    assert tpl["draft"]["body"]["title"] == "服务费核对制度"
    assert tpl["draft"]["body"]["domain"] == "finance"


def test_http_sealed_headers_no_overwrite_native_slot_data_and_recoverable_errors(tmp_path, monkeypatch):
    secrets = SecretBox(tmp_path / "secrets")
    secrets.put_json("work-test-refund_api", {"token": "secret-tok-777"})

    # 1. Explicit Authorization: Bearer ${cred.token} MUST NOT be overwritten by credential_headers["Authorization"].
    spec = {
        "driver": "http_declarative",
        "kind": "action",
        "credential_slot": "refund_api",
        "allowed_hosts": ["sandbox.internal.example.com"],
        "headers": {"Authorization": "Bearer ${cred.token}"},
        "credential_headers": {"Authorization": "token"},
        "reads_slots": ["calc"],
        "parameters": ["amount", "approved", "retries"],
        "input_bindings": {
            "amount": {"from": "slot_data", "slot": "calc", "path": "result.amount"},
            "approved": {"from": "slot_data", "slot": "calc", "key": "approved"},
            "retries": {"from": "const", "value": 3},
        },
        "test": {
            "execute": "https://sandbox.internal.example.com/api/refunds/execute",
            "reconcile": "https://sandbox.internal.example.com/api/refunds/receipt?request=${request}",
        },
    }
    handler = SealedHandler(spec, environment="test", secrets=secrets, mcp=None)
    doc = {"scope": {}, "slots": {"calc": {"data": {"result": {"amount": 1280.5}, "approved": True}, "files": []}}}
    resolved = handler.resolve_inputs(doc, {})
    assert resolved["amount"] == 1280.5 and isinstance(resolved["amount"], float)
    assert resolved["approved"] is True
    assert resolved["retries"] == 3 and isinstance(resolved["retries"], int)

    captured_headers = {}
    captured_body = {}

    class _FakeStream:
        def __init__(self, payload: bytes):
            self._payload = payload

        def read(self, n=-1):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _FakeOpener:
        def open(self, req, timeout=15):
            captured_headers.update(dict(req.header_items()))
            if req.data:
                captured_body.update(json.loads(req.data.decode("utf-8")))
            return _FakeStream(json.dumps({"status": "done", "request": captured_body.get("request")}).encode("utf-8"))

    monkeypatch.setattr("pulla.work.sealed_runner.build_opener", lambda *a, **kw: _FakeOpener())
    prepared = handler.prepare(doc, {})
    res = handler.execute(doc, prepared, "req-uuid-999")
    assert res.status == "done"
    assert captured_headers.get("Authorization") == "Bearer secret-tok-777"
    assert captured_body["amount"] == 1280.5
    assert captured_body["approved"] is True
    assert captured_body["retries"] == 3

    # 2. Invalid receipt status error clearly reports expected contract and request_id.
    with pytest.raises(ValueError) as exc_info:
        SealedHandler.outcome({"ok": True}, "req-uuid-404")
    err_msg = str(exc_info.value)
    assert "done / pending / absent / failed" in err_msg
    assert "req-uuid-404" in err_msg


def test_distill_skill_from_completed_order_saves_to_personal_skills(tmp_path):
    app, admin, alice, _ = _setup(tmp_path)
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "issue_triage", "intent": "排查网关超时", "scope": {"ticket_id": "INC-501", "goal": "report"}},
        )
    )
    order = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    root = f"/api/work/issue_triage/{order['order_id']}"
    _ok(alice.post(root + "/steps/evidence/skip", json={"reason": "样例"}))
    sha = _ok(alice.post(root + "/artifacts", content=b"# report\nok"))["sha256"]
    rep = _ok(
        alice.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": "排查完毕"}, "files": [{"filename": "report.md", "sha256": sha}]},
        )
    )
    if not rep["goal_met"]:
        _ok(alice.post(root + "/confirm", json={"step": "report", "revision": rep["revision"]}))

    draft = _ok(alice.post(root + "/distill-skill"))
    assert draft["name"] and draft["body"]
    saved = _ok(
        alice.post(
            "/api/skills",
            json={"name": draft["name"], "title": draft["title"], "description": draft.get("description") or "", "body": draft["body"]},
        )
    )
    assert saved["name"] == draft["name"]
    my_skills = _ok(alice.get("/api/skills"))["skills"]
    assert any(s["name"] == draft["name"] for s in my_skills)


def test_template_context_honestly_reports_unbound_publish_blockers():
    detail = {
        "title": "打款复核工单",
        "kind": "payout_review",
        "status": "draft",
        "draft": {
            "draft_no": 2,
            "body": {
                "title": "打款复核工单",
                "kind": "payout_review",
                "domain": "finance",
                "slots": [
                    {"expected_files": ["receipt.json"], "id": "payout", "label": "执行打款", "kind": "action", "description": "调用财务系统打款"},
                ],
                "routes": [{"id": "standard", "label": "标准路线", "steps": ["payout"], "confirm": []}],
            },
        },
        "issues": [{"code": "unbound_handler", "message": "「执行打款」尚未绑定外部封印能力"}],
    }
    ctx = template_context_block(detail)
    assert "暂不可正式发布" in ctx
    assert "在线预演" in ctx
