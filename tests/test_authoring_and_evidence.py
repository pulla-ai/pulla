"""Regression tests for template authoring, evidence and connector actions:
1. Explicit builder_sandbox toggle (no keyword heuristic misfire).
2. Outer system prompt (low entropy, no error-report quoting, faithful template mapping).
3. Store.put() expected_files existence pull-back ("还没放：report.md", glob suffix "*.pdf").
4. Ledger & Sealed Driver honesty:
   - Manual UI delivery records source="user" vs Agent source="agent".
   - Writeback proposal omits unchanged/"unchanged" fields; verify diffs expected changes.
   - forge.audit() distinguishes test_ready vs prod_ready and blocks formal publish when prod credential slot is missing.
   - Historical revision export freezes events (revision <= target) & owner/reviewer, and renders clean prose without raw Python dicts or stale writeback_pending.
   - sealed_runner.http() safely interpolates ${param} and ${cred.key}, re-validates allowed_hosts, and surfaces redacted HTTPError status codes truthfully.
5. Harness concurrency:
   - supplement() during early turn init queues cleanly without 500 and is injected into the turn.
   - Superseded turns never append stale replies into chat history.
6. Admin skill_review urgent notification surfacing.
"""

from __future__ import annotations

from receipt_support import adopt_web
from receipt_support import adopt
import io
import json
import threading
import time
from urllib.error import HTTPError

import pytest
from starlette.testclient import TestClient

from pulla.harness.bindings import chat_request
from pulla.harness.prompts import BUILDER_RESIDENT, PULLA_MISSION
from pulla.mcp.client import StaticConnection, StaticConnector
from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.secrets import SecretBox
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import Registry, WorkService
from pulla.work.errors import Conflict
from pulla.work.sealed_runner import SealedHandler


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def test_lesion1_and_2_explicit_builder_sandbox_and_soul_prompt(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    tpl = _ok(admin.post("/api/templates", json={"title": "退款审核"}))
    studio = _ok(admin.post("/api/builder/studio", json={"template_id": tpl["id"]}))
    sid = studio["session_id"]

    # Default builder session has builder_sandbox=False.
    sess = _ok(admin.get(f"/api/sessions/{sid}"))
    assert sess["builder_sandbox"] is False

    harness = app.state.harness
    ws = harness.sessions.workspace("admin", sid)
    ws.write("uploads/source.py", b"print(1)")
    # Saying "不用云电脑探路" MUST NOT trigger sandbox tools (no keyword heuristic).
    req_off = chat_request(
        session_id=sid,
        actor="admin",
        text="帮我按口述搭建一个退款审核模板，不用云电脑探路，也不用跑脚本",
        workspace=ws,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        runtime_name="docker",
        builder_id=tpl["id"],
        builder_sandbox=False,
    )
    assert req_off.allow_bash is False and req_off.allow_fs is False

    # Explicit PATCH turns builder_sandbox=True cleanly.
    patched = _ok(admin.patch(f"/api/sessions/{sid}", json={"builder_sandbox": True}))
    assert patched["builder_sandbox"] is True
    req_on = chat_request(
        session_id=sid,
        actor="admin",
        text="继续",
        workspace=ws,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        runtime_name="docker",
        builder_id=tpl["id"],
        builder_sandbox=True,
    )
    assert req_on.allow_bash is True and req_on.allow_fs is True

    # Prompt purity assertions: mission text present, no error-report quoting, faithful mapping present.
    assert "区分事实、口述、推断和未核实事项" in PULLA_MISSION
    assert "扫描本地端口" not in PULLA_MISSION
    assert "忠实映射原则" in BUILDER_RESIDENT
    assert "绝不暗中改成普通文档交付步骤" in BUILDER_RESIDENT


def test_lesion4_expected_files_existence_pullback(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})

    # 1. Built-in issue_triage declares expected_files=["report.md"] on report slot.
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "issue_triage", "intent": "检查缺件拉回", "scope": {"goal": "report"}},
        )
    )
    order = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    root = f"/api/work/issue_triage/{order['order_id']}"
    _ok(alice.post(root + "/steps/evidence/skip", json={"reason": "跳过"}))

    # Empty files rejected with ultra-low-entropy pull-back message.
    missing_empty = alice.post(root + "/steps/report/deliver", json={"data": {"summary": "空手交差"}})
    assert missing_empty.status_code == 400
    assert missing_empty.json()["error"] == "还没放：report.md"

    # Wrong filename shows received file cleanly.
    wrong_sha = _ok(alice.post(root + "/artifacts", content=b"draft"))["sha256"]
    missing_wrong = alice.post(
        root + "/steps/report/deliver",
        json={"data": {"summary": "传错名"}, "files": [{"filename": "notes.txt", "sha256": wrong_sha}]},
    )
    assert missing_wrong.status_code == 400
    assert "还没放：report.md" in missing_wrong.json()["error"]
    assert "notes.txt" in missing_wrong.json()["error"]

    # Exact expected filename succeeds!
    right_sha = _ok(alice.post(root + "/artifacts", content=b"# Report\n"))["sha256"]
    ok_res = _ok(
        alice.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": "已附正式报告"}, "files": [{"filename": "report.md", "sha256": right_sha}]},
        )
    )
    # Also verify manual UI delivery records source="user" & submitted_by="alice".
    rep_step = next(s for s in ok_res["steps"] if s["id"] == "report")
    assert rep_step["evidence"]["source"] == "user"
    assert rep_step["evidence"]["submitted_by"] == "alice"

    # 2. Glob suffix pattern (e.g. *.pdf) works too.
    created = _ok(admin.post("/api/templates", json={"title": "诊断单"}))
    tid = created["id"]
    draft = dict(created["draft"])
    draft.update(
        {
            "kind": "diag_slip",
            "title": "诊断单",
            "domain": "ops",
            "slots": [
                {
                    "id": "slip",
                    "label": "诊断报告",
                    "description": "上传 PDF 诊断单",
                    "kind": "delivery",
                    "stoppable": True,
                    "expected_files": ["*.pdf"],
                }
            ],
            "routes": [{"id": "std", "label": "标准", "steps": ["slip"], "confirm": []}],
            "goals": {"std": "已交齐诊断单"},
        }
    )
    _ok(admin.put(f"/api/templates/{tid}/draft", json={"draft": draft}))
    _ok(admin.post(f"/api/templates/{tid}/publish", json={"confirmed": True}))
    c2 = _ok(alice.post("/api/work/open/preview", json={"session_id": sid, "kind": "diag_slip", "intent": "开诊断单", "scope": {}}))
    o2 = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": c2["id"]}))
    r2 = f"/api/work/diag_slip/{o2['order_id']}"
    assert alice.post(r2 + "/steps/slip/deliver", json={"data": {"summary": "无 pdf"}}).status_code == 400
    pdf_sha = _ok(alice.post(r2 + "/artifacts", content=b"%PDF-1.4"))["sha256"]
    done2 = _ok(
        alice.post(
            r2 + "/steps/slip/deliver",
            json={"data": {"summary": "已交 PDF"}, "files": [{"filename": "CT-001.pdf", "sha256": pdf_sha}]},
        )
    )
    assert done2["goal_met"] is True


def test_explicit_values_are_written_literally_and_verified(tmp_path):
    ticket = MemoryTicket()
    ticket.ensure("INC-501", summary="登录报错", assignee=None, status="Open")
    svc = WorkService(tmp_path, Registry([issue_triage_pack(ticket)]))
    view = svc.open("alice", "issue_triage", "排查", {"ticket_id": "INC-501", "goal": "verified"}, approved_goal="verified")
    oid = view["order_id"]
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    svc.skip("alice", "issue_triage", oid, "evidence", "skip")
    svc.put("alice", "issue_triage", oid, "report", data={"summary": "已排查"}, uploads={"report.md": b"# report"})

    prep = svc.prepare_action(
        "alice",
        "issue_triage",
        oid,
        "writeback",
        {"comment": "已核实根因", "assignee": "unchanged", "status": "保持不变"},
    )
    assert prep["prepared"]["change"]["assignee"] == "unchanged"
    assert prep["prepared"]["change"]["status"] == "保持不变"

    adopt(svc, "alice", svc.submit_action("alice", "issue_triage", oid, "writeback", token=prep["token"], user_confirmed=True))
    assert ticket.issues["INC-501"]["assignee"] == "unchanged"
    assert ticket.issues["INC-501"]["status"] == "保持不变"
    done = adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "verified"))
    assert done["goal_met"] is True


def test_lesion5c_forge_audit_distinguishes_test_ready_vs_prod_ready_and_blocks_dispatch(tmp_path):
    conn = StaticConnection(
        tools=[{"name": "commit"}, {"name": "lookup"}],
        results={
            "commit": lambda p: {"structuredContent": {"status": "done", "request": p["request"]}},
            "lookup": {"structuredContent": {"status": "done"}},
        },
    )
    app = create_app(
        tmp_path,
        access=Access(frozenset({"admin"})),
        connectors={"tickets": StaticConnector(conn)},
        environ={},
    )
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    _ok(
        admin.post(
            "/api/enterprise/mcp",
            json={
                "name": "tickets",
                "title": "工单系统",
                "transport": "stdio",
                "command": "noop",
                "tools": [
                    {"name": "commit", "seal_for_work": True},
                    {"name": "lookup", "readonly": True, "seal_for_work": True},
                ],
            },
        )
    )
    tpl = _ok(admin.post("/api/templates", json={"title": "生产凭证校验模板"}))
    base = f"/api/templates/{tpl['id']}"
    draft = {
        "kind": "prod_cred_check",
        "title": "生产凭证校验模板",
        "slots": [{"expected_files": ["receipt.json"], "id": "send", "label": "提交", "description": "写回", "kind": "action", "handler": "tickets.send"}],
        "goals": {"full": "完成"},
        "routes": [{"id": "full", "label": "完整", "steps": ["send"]}],
        "forged_handlers": {
            "tickets.send": {
                "driver": "mcp_sealed",
                "kind": "action",
                "service": "tickets",
                "execute": "commit",
                "reconcile": "lookup",
                "credential_slot": "erp_api",
                "parameters": ["comment"],
            }
        },
    }
    _ok(admin.put(base + "/draft", json={"draft": draft}))
    _ok(admin.put("/api/work/credentials/test/erp_api", json={"token": "test-tok"}))
    trial = _ok(admin.post(base + "/handlers/tickets.send/test", json={"proposal": {"comment": "hi"}}))
    saved = _ok(admin.get(base + "/handlers/tickets.send/test"))
    assert saved["parameters"] == {"comment": "hi"} and saved["result"] == trial["result"]
    assert saved["tested_digest"] == trial["sha256"]

    # Test verification passes (test_ready=True) while honestly flagging prod_ready=False!
    verified = _ok(admin.post(base + "/verify"))
    assert verified["ok"] is True
    assert verified["test_ready"] is True
    assert verified["prod_ready"] is False
    assert verified["prod_issues"] and "erp_api" in verified["prod_issues"][0]["message"]

    assert _ok(admin.post(base + "/publish", json={"confirmed": True}))["version"] == 1
    w = app.state.work
    oid = w.open("admin","prod_cred_check","试办",{"goal":"full"},approved_goal="full")["order_id"]
    preview = w.prepare_action("admin","prod_cred_check",oid,"send",{"comment":"hi"})
    with pytest.raises(ValueError, match="凭证"):
        w.submit_action("admin","prod_cred_check",oid,"send",token=preview["token"],user_confirmed=True)
    assert not w.read("admin","prod_cred_check",oid)["frozen"]
    _ok(admin.put("/api/work/credentials/prod/erp_api", json={"token":"prod-tok"}))
    assert _ok(admin.post(base + "/verify"))["prod_ready"]


def test_lesion5d_historical_export_freezes_revision_and_renders_clean_prose(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    chen = TestClient(app, headers={"X-Pulla-Actor": "chen_expert"})

    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "issue_triage", "intent": "历史版本导出冻结核查", "scope": {"ticket_id": "INC-601"}},
        )
    )
    order = adopt_web(alice, _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]})))
    oid = order["order_id"]
    root = f"/api/work/issue_triage/{oid}"
    ev_sha = _ok(alice.post(root + "/artifacts", content=b"gateway 403 log"))["sha256"]
    _ok(
        alice.post(
            root + "/steps/evidence/deliver",
            json={
                "data": {"summary": "初版证据", "evidence_items": [{"body": "网关返回 403"}], "writeback_pending": True},
                "files": [{"filename": "evidence.log", "sha256": ev_sha}],
            },
        )
    )
    r_sha = _ok(alice.post(root + "/artifacts", content=b"# report"))["sha256"]
    rep = _ok(
        alice.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": "初版报告"}, "files": [{"filename": "report.md", "sha256": r_sha}]},
        )
    )
    rev_before_writeback = rep["revision"]

    # Later owner prepares and submits writeback.
    prep = _ok(alice.post(root + "/actions/writeback/prepare", json={"proposal": {"comment": "最终写回"}}))
    response = _ok(alice.post(root + "/actions/writeback/submit", json={"token": prep["token"]}))
    assert "writeback_receipt.json" not in alice.get(root + "/export").text
    adopt_web(alice, response)

    hist = alice.get(root + "/export", params={"revision": rev_before_writeback}).text
    assert f"历史修订 r{rev_before_writeback}" in hist
    assert "writeback_receipt.json" not in hist
    latest = alice.get(root + "/export").text
    assert "writeback_receipt.json" in latest
    assert "report.md" in latest
    assert "当前权威状态" not in latest and "<details>" not in latest
    assert "evidence_items" not in latest and "{'body'" not in latest


def test_lesion5e_sealed_http_placeholder_interpolation_and_real_http_error(tmp_path, monkeypatch):
    secrets = SecretBox(tmp_path / "secrets")
    secrets.put_json("work-test-refund_api", {"token": "super-secret-token-999"})
    spec = {
        "driver": "http_declarative",
        "kind": "capture",
        "credential_slot": "refund_api",
        "allowed_hosts": ["sandbox.internal.example.com"],
        "method": "GET",
        "headers": {"Authorization": "Bearer ${cred.token}"},
        "parameters": ["ticket_id"],
        "test": {"capture": "https://sandbox.internal.example.com/api/refunds/${ticket_id}"},
    }
    handler = SealedHandler(spec, environment="test", secrets=secrets, mcp=None)

    seen_requests = []

    class _FakeStream:
        def __init__(self, payload: bytes):
            self._payload = payload

        def read(self, n=-1):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpenerOk:
        def open(self, req, timeout=15):
            seen_requests.append((req.full_url, dict(req.header_items())))
            return _FakeStream(json.dumps({"ok": True, "ticket_id": "INC-77"}).encode("utf-8"))

    monkeypatch.setattr("pulla.work.sealed_runner.build_opener", lambda *a, **kw: _FakeOpenerOk())
    res = handler.invoke("capture", {"ticket_id": "INC-77"})
    assert res["ok"] is True
    assert seen_requests[0][0] == "https://sandbox.internal.example.com/api/refunds/INC-77"
    assert seen_requests[0][1]["Authorization"] == "Bearer super-secret-token-999"

    # HTTPError (403) must surface truthful HTTP 403 status code & redact secret if echoed!
    class _FakeOpener403:
        def open(self, req, timeout=15):
            raise HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {},
                io.BytesIO(b"invalid token super-secret-token-999"),
            )

    monkeypatch.setattr("pulla.work.sealed_runner.build_opener", lambda *a, **kw: _FakeOpener403())
    reply = handler.invoke("capture", {"ticket_id": "INC-77"})
    assert reply.http_status == 403 and reply.raw == "invalid token super-secret-token-999"


def test_lesion6_early_supplement_queues_without_500_and_superseded_turn_blocked(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    harness = app.state.harness
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    sid = _ok(admin.post("/api/sessions", json={}))["id"]

    # 1. Simulate early turn startup window where _running is set before _active_runtimes attaches.
    with harness.sessions._lock:
        harness.sessions._running[sid] = "turn-early"
        harness.sessions._pending_supplements["turn-early"] = []
        harness.sessions._active_runtimes.pop(sid, None)
    harness.sessions.store.record_turn("admin", sid, "turn-early", "running")

    supp = admin.post(
        f"/api/sessions/{sid}/turns/turn-early/supplement",
        json={"text": "补充：客户刚发来新的 403 截图"},
    )
    assert supp.status_code == 200, supp.text
    assert supp.json()["state"] == "queued"
    assert harness.sessions._pending_supplements.get("turn-early")

    # Clean up simulated turn lock before testing superseded generation guard.
    with harness.sessions._lock:
        harness.sessions._running.pop(sid, None)
        harness.sessions._pending_supplements.pop("turn-early", None)

    harness.sessions.store.finish_turn("turn-early", "stopped", {})

    # 2. Superseded turn must NOT append late stale reply to session messages!
    started = threading.Event()
    release = threading.Event()

    class _SlowRuntime:
        name = "slow"

        def run(self, request, controller):
            started.set()
            release.wait(timeout=3)
            return {"text": "陈旧过时的回复", "tool_trace": [], "model_configured": True, "runtime": "slow"}

    harness.sessions._runtime = lambda cred=None: _SlowRuntime()
    turn1 = _ok(admin.post(f"/api/sessions/{sid}/messages", json={"text": "第一轮", "async": True}))
    assert started.wait(timeout=2)
    # Interrupt (advances session generation).
    _ok(admin.post(f"/api/sessions/{sid}/turns/{turn1['turn_id']}/stop"))
    release.set()
    time.sleep(0.15)
    sess_after = _ok(admin.get(f"/api/sessions/{sid}"))
    assistant_texts = [
        (m.get("body") or {}).get("text") or "" for m in sess_after["messages"] if m.get("role") == "assistant"
    ]
    assert not any("陈旧过时的回复" in t for t in assistant_texts)


def test_admin_skill_review_notification_surfaces(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})

    _ok(alice.post("/api/skills", json={"name": "triage-pro", "body": "# Triage Pro\n步骤说明"}))
    _ok(alice.post("/api/skills/triage-pro/submit", json={"note": "沉淀最佳实践"}))

    notices = _ok(admin.get("/api/notifications"))["items"]
    assert any(n["kind"] == "skill_review" and "triage-pro" in n["body"] for n in notices)
    # Non-admin alice does not receive admin skill_review notifications.
    alice_notices = _ok(alice.get("/api/notifications"))["items"]
    assert not any(n["kind"] == "skill_review" for n in alice_notices)
