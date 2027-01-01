"""File delivery, confirmation and runtime boundaries.

Coverage includes:
1. Physical file binding on delivery slots + built-in 1-lamp general_delivery pack + Pull wording.
2. Thermodynamic pending irreversibility: redo refused while pending, close archives unresolved_receipts,
   restore blocked until resolved, reconcile works on unresolved_receipts and unfreezes on absent,
   resolve-pending supports confirmed_done & confirmed_not_applied with required note.
3. Virtual container paths (/pulla/*), container capability envelope, zero host path leakage,
   desktop file listing in system prompt, and non-blocking scheduled jobs (0ms fail-fast).
4. Shannon SNR context: raw redacted friction reasons with counts (no keyword buckets),
   objective read-only reference trail in <work_context> & audit export,
   PrepareWorkAction auto-bound parameter visibility, and ForgeSealedHandler type validation.
5. Disabled job next_run_at=None (create / disable / manual run_one) + OpenWork card_id clarity.
"""

from __future__ import annotations

from receipt_support import adopt_web
from receipt_support import adopt
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from pulla.container.docker import (
    CONTAINER_BROWSER_DIR,
    CONTAINER_CLAUDE_DIR,
    CONTAINER_HOME_DIR,
    CONTAINER_SESSIONS_DIR,
    CONTAINER_SHARED_DIR,
    ContainerManager,
    DockerConfig,
)
from pulla.harness.bindings import chat_request
from pulla.harness.prompts import work_context_block
from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.schedule.service import JobService
from pulla.schedule.store import JobStore
from pulla.sdkhost.sandbox import SandboxRoots, decide_tool, resolve_in_workspace
from pulla.server.app import create_app
from pulla.server.builder import _format_friction_brief
from pulla.templates.access import Access
from pulla.templates.board import operate
from pulla.work.declaration import load_pack
from pulla.work.registry import Registry
from pulla.work.sealed_runner import SealedHandler, validate
from pulla.work.service import WorkService


def _setup(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    return app, admin, alice, bob


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def test_physical_file_binding_and_general_delivery_pack(tmp_path):
    app, admin, alice, bob = _setup(tmp_path)

    # 1. Built-in general_delivery pack is seeded and available in catalogue.
    catalogue = _ok(alice.get("/api/work/templates"))["templates"]
    gd = next((t for t in catalogue if t["kind"] == "general_delivery"), None)
    assert gd is not None
    assert gd["title"] == "通用成果留档"

    # 2. New template with delivery slot lacking expected_files is blocked from publish.
    created = _ok(admin.post("/api/templates", json={"title": "空口交付测试"}))
    tid = created["id"]
    bad_draft = {
        "kind": "no_file_tpl",
        "title": "空口交付测试",
        "slots": [{"id": "out", "label": "结论", "description": "写结论", "kind": "delivery"}],
        "routes": [{"id": "default", "label": "默认", "steps": ["out"], "confirm": ["out"]}],
        "goals": {"default": "已达到本单目标"},
    }
    saved = _ok(admin.put(f"/api/templates/{tid}/draft", json={"draft": bad_draft}))
    assert saved["ready"] is False
    assert any("文件名或文件格式后缀" in i["message"] for i in saved["issues"])
    assert admin.post(f"/api/templates/{tid}/publish", json={"confirmed": True}).status_code == 409

    # Reserved kind general_delivery cannot be hijacked.
    hijack = dict(bad_draft, kind="general_delivery")
    hijack["slots"] = [{**bad_draft["slots"][0], "expected_files": ["*.md"]}]
    _ok(admin.put(f"/api/templates/{tid}/draft", json={"draft": hijack}))
    pub_hijack = admin.post(f"/api/templates/{tid}/publish", json={"confirmed": True})
    assert pub_hijack.status_code == 409

    # 3. End-to-end general_delivery: empty file delivery is refused; real file -> confirm -> goal_met -> colleague read & continue.
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "general_delivery", "intent": "Q4 竞品调研备忘录", "scope": {}},
        )
    )
    order = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    oid = order["order_id"]
    root = f"/api/work/general_delivery/{oid}"

    # Empty files refused!
    no_file = alice.post(root + "/steps/delivery/deliver", json={"data": {"summary": "口头交付"}})
    assert no_file.status_code == 400

    sha = _ok(alice.post(root + "/artifacts", content=b"# Q4 Competitive Memo\nKey findings."))["sha256"]
    delivered = _ok(
        alice.post(
            root + "/steps/delivery/deliver",
            json={"data": {"summary": "Q4 竞品分析定稿"}, "files": [{"filename": "memo.md", "sha256": sha}]},
        )
    )
    assert delivered["steps"][0]["waiting_confirm"] is True
    confirmed = _ok(alice.post(root + "/confirm", json={"step": "delivery", "revision": delivered["revision"]}))
    assert confirmed["goal_met"] is True

    # Export uses Pull completion wording 「已达到本单目标」.
    md = alice.get(root + "/export", params={"mode": "report"}).text
    assert "已交付 · 已归档" in md

    # Colleague bob reads archive and opens a continuation order cleanly.
    share = _ok(bob.get(f"/api/ledger/general_delivery/{oid}/share"))
    assert share["goal_met"] is True
    sid_bob = _ok(bob.post("/api/sessions", json={}))["id"]
    cont_card = _ok(
        bob.post(
            "/api/work/open/preview",
            json={
                "session_id": sid_bob,
                "kind": "general_delivery",
                "intent": "基于 Q4 竞品备忘录整理定价建议",
                "scope": {},
                "continues": oid,
                "continues_kind": "general_delivery",
            },
        )
    )
    cont_order = _ok(bob.post("/api/work/open", json={"session_id": sid_bob, "card_id": cont_card["id"]}))
    assert cont_order["continues"]["order_id"] == oid


@pytest.mark.parametrize("late_receipt", ["absent", "done"])
def test_thermodynamic_pending_irreversibility_and_escape_hatches(tmp_path, late_receipt):
    # Case A: close pending -> archives unresolved_receipts -> blocks restore -> reconcile(request_id) -> unblocks restore.
    ticket = MemoryTicket()
    ticket.ensure("INC-900")
    ticket.mode = "pending"
    svc = WorkService(tmp_path / "w1", Registry([issue_triage_pack(ticket)]))
    oid = svc.open(
        "alice",
        "issue_triage",
        "热力学冻结测试",
        {"ticket_id": "INC-900", "goal": "verified"},
        approved_goal="verified",
        request_id="o-thermo-1",
    )["order_id"]
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    svc.put("alice", "issue_triage", oid, "evidence", data={"summary": "ok"}, uploads={"evidence.txt": b"1"})
    svc.put("alice", "issue_triage", oid, "report", data={"reply": "已处理"}, uploads={"report.md": b"# r"})
    prep = svc.prepare_action("alice", "issue_triage", oid, "writeback", {"comment": "已处理"})
    snapshot = prep["current_snapshot"]
    assert "INC-900" in str(snapshot) and "Open" in str(snapshot)
    assert svc.read("alice", "issue_triage", oid)["preview"]["current_snapshot"] == snapshot
    frozen = svc.submit_action("alice", "issue_triage", oid, "writeback", token=prep["token"], user_confirmed=True)
    req_id = frozen["frozen"]["request"]
    assert req_id

    # 1. Blind redo while pending is strictly refused!
    with pytest.raises(Exception, match="不能直接重做并重发"):
        svc.redo("alice", "issue_triage", oid, "writeback")

    # 2. Close pending step moves it off line and records unresolved_receipts.
    closed = svc.close_step("alice", "issue_triage", oid, "writeback", reason="暂不等外部回执")
    assert closed["frozen"] is None
    assert any(u["request"] == req_id and u["status"] == "unresolved" for u in closed["unresolved_receipts"])

    # 3. Restoring writeback while req_id is unresolved MUST be refused!
    with pytest.raises(Exception, match="未决外部请求"):
        svc.restore_step("alice", "issue_triage", oid, "writeback")

    if late_receipt == "done":
        ticket.writes[req_id] = {"status": "done", "request": req_id, "received": {"amount": 61}}
        args = ("alice", "issue_triage", oid)
        checked = svc.reconcile(*args, "writeback", request_id=req_id)
        receipt = next(r for r in checked["unresolved_receipts"] if r["request"] == req_id)
        lamp = next(s for s in checked["closed_steps"] if s["id"] == "writeback")
        assert receipt["status"] == "received" and not lamp["files"]
        assert receipt["files"] == lamp["receipts"][0]["files"]
        from pulla.work.ledger import Ledger
        ledger = Ledger(svc, svc.access)
        artifact = receipt["files"][0]
        assert b'"amount":61' in svc.get_artifact(*args, artifact["sha256"]).replace(b' ', b'')
        assert ledger.artifact(*args, artifact["sha256"]) == svc.get_artifact(*args, artifact["sha256"])
        assert svc.reconcile(*args, "writeback", request_id=req_id)["revision"] == checked["revision"]
        assert ticket.calls == 1
        return

    # 4. Simulate remote confirmed ABSENT (never applied): reconcile with request_id marks it resolved & unblocks restore!
    ticket.writes[req_id] = {"status": "absent"}
    reconciled = svc.reconcile("alice", "issue_triage", oid, "writeback", request_id=req_id)
    assert any(u["request"] == req_id and u["status"] == "received" and u["receipt"] == {"status": "absent"}
               for u in reconciled["unresolved_receipts"])
    restored = svc.restore_step("alice", "issue_triage", oid, "writeback")
    assert any(s["id"] == "writeback" and s["state"] == "todo" for s in restored["steps"])

    # Case B: HTTP resolve-pending (confirmed_done & confirmed_not_applied) and absent auto-unfreeze.
    app, _, alice, _ = _setup(tmp_path / "w2")
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "issue_triage", "intent": "人工核实闭环", "scope": {"ticket_id": "INC-901"}},
        )
    )
    order = _ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    order = adopt_web(alice, order)
    oid2 = order["order_id"]
    root2 = f"/api/work/issue_triage/{oid2}"
    _ok(alice.post(root2 + "/steps/evidence/skip", json={"reason": "skip"}))
    r_sha = _ok(alice.post(root2 + "/artifacts", content=b"# report"))["sha256"]
    _ok(alice.post(root2 + "/steps/report/deliver", json={"data": {"summary": "ok"}, "files": [{"filename": "report.md", "sha256": r_sha}]}))
    prep2 = _ok(alice.post(root2 + "/actions/writeback/prepare", json={"proposal": {"comment": "延迟回执", "simulate_pending": True}}))
    frozen2 = _ok(alice.post(root2 + "/actions/writeback/submit", json={"token": prep2["token"]}))
    assert frozen2["frozen"]["step"] == "writeback"

    # Blank note refused!
    assert alice.post(root2 + "/actions/writeback/resolve-pending", json={"outcome": "confirmed_not_applied", "note": ""}).status_code == 400
    # confirmed_not_applied unfreezes back to todo!
    unfrozen = _ok(
        alice.post(
            root2 + "/actions/writeback/resolve-pending",
            json={"outcome": "confirmed_not_applied", "note": "人工登录外部后台确认未生效"},
        )
    )
    assert unfrozen["frozen"] is None
    assert next(s for s in unfrozen["steps"] if s["id"] == "writeback")["state"] == "todo"

    # Freeze again and resolve as confirmed_done!
    prep3 = _ok(alice.post(root2 + "/actions/writeback/prepare", json={"proposal": {"comment": "再次延迟", "simulate_pending": True}}))
    _ok(alice.post(root2 + "/actions/writeback/submit", json={"token": prep3["token"]}))
    resolved_done = _ok(
        alice.post(
            root2 + "/actions/writeback/resolve-pending",
            json={"outcome": "confirmed_done", "note": "人工在外部后台核实已成功生效（单号 INC-901）"},
        )
    )
    assert resolved_done["frozen"] is None
    wb_done = next(s for s in resolved_done["steps"] if s["id"] == "writeback")
    assert wb_done["state"] == "done"
    assert wb_done["evidence"]["manual_resolution"] == "confirmed_done"


def test_virtual_container_paths_capability_envelope_and_desktop_listing(tmp_path):
    # 1. Virtual path mapping & shared read-only protection in SandboxRoots.
    ws = tmp_path / "accounts" / "alice" / "sessions" / "s-100"
    shared = tmp_path / "accounts" / "alice" / "shared"
    ws.mkdir(parents=True)
    shared.mkdir(parents=True)
    (ws / "draft.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (shared / "handbook.pdf").write_bytes(b"%PDF-1.4")

    roots = SandboxRoots(
        workspace=ws,
        data_root=tmp_path,
        readonly=(shared,),
        virtual_workspace=f"{CONTAINER_SESSIONS_DIR}/s-100",
        virtual_readonly=(CONTAINER_SHARED_DIR,),
    )
    assert resolve_in_workspace(f"{CONTAINER_SESSIONS_DIR}/s-100/draft.csv", roots) == (ws / "draft.csv").resolve()
    assert resolve_in_workspace(f"{CONTAINER_SHARED_DIR}/handbook.pdf", roots) == (shared / "handbook.pdf").resolve()

    # The explicit read-only mount permits reads and denies writes.
    assert (
        decide_tool("Read", {"file_path": f"{CONTAINER_SHARED_DIR}/handbook.pdf"}, roots, allow_bash=True, allow_fs=True).action
        == "allow"
    )
    assert (
        decide_tool("Write", {"file_path": f"{CONTAINER_SHARED_DIR}/x.txt"}, roots, allow_bash=True, allow_fs=True).action
        == "deny"
    )

    # 2. Container capability envelope: local workspace Python & pipes auto-allow; network/env/localhost/traversal still blocked/confirm!
    assert (
        decide_tool(
            "Bash",
            {"command": "python3 -c 'import csv; print(123)'"},
            roots,
            allow_bash=True,
            allow_fs=True,
            container_envelope=True,
        ).action
        == "allow"
    )
    assert (
        decide_tool(
            "Bash",
            {"command": "ls -la | wc -l"},
            roots,
            allow_bash=True,
            allow_fs=True,
            container_envelope=True,
        ).action
        == "allow"
    )
    for risky in (
        "curl https://example.com",
        "python3 -c 'import os; print(os.environ)'",
        "python3 -c 'import urllib.request; urllib.request.urlopen(\"http://127.0.0.1:8780\")'",
        "printenv",
        "cat ../secrets/key.txt",
    ):
        dec = decide_tool("Bash", {"command": risky}, roots, allow_bash=True, allow_fs=True, container_envelope=True)
        assert dec.action in {"confirm", "deny"}, f"expected confirm/deny for {risky}, got {dec}"

    # 3. System prompt NEVER leaks host path and injects desktop file listing.
    app, _, alice, _ = _setup(tmp_path / "app")
    harness = app.state.harness
    sess = harness.sessions.create("alice", title="桌面文件测试")
    ws_obj = harness.sessions.workspace("alice", sess["id"])
    ws_obj.write("invoice_list.csv", b"id,amt\n1,100\n")
    (ws_obj.root / "shared").mkdir(exist_ok=True) if not (ws_obj.root / "shared").exists() else None
    (ws_obj.root / "shared" / "policy.md").write_text("# Policy", encoding="utf-8")

    req = chat_request(
        session_id=sess["id"],
        actor="alice",
        text="处理表格",
        workspace=ws_obj,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work_service=app.state.work,
        board=harness.sessions.workbench,
    )
    assert str(tmp_path) not in req.system_prompt
    assert "invoice_list.csv" in req.system_prompt
    assert "policy.md" not in req.system_prompt  # outside files require explicit approval

    # 4. Non-interactive scheduled job fails fast (< 2s, never 300s hang) when permission is requested.
    class _AskPermissionRuntime:
        name = "legacy"

        def run(self, request, controller):
            choice = controller.decide("req-bg-1", "Bash", {"command": "curl https://example.com"})
            return {"text": f"choice={choice}", "status": "done", "tool_trace": [], "model_configured": True, "runtime": "legacy"}

    harness.sessions._runtime = lambda _cred=None: _AskPermissionRuntime()
    t0 = time.monotonic()
    _, out_text = harness.sessions.run_job("alice", prompt="自动抓取", title="后台任务")
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0
    assert "deny" in out_text


def test_shannon_snr_raw_friction_readonly_trail_and_action_params(tmp_path):
    app, admin, alice, bob = _setup(tmp_path)
    harness = app.state.harness
    board = harness.sessions.workbench

    # 1. Raw redacted redo reasons with counts in friction() & _format_friction_brief (NO 4 keyword buckets!).
    sid1 = _ok(alice.post("/api/sessions", json={}))["id"]
    card1 = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid1, "kind": "general_delivery", "intent": "标杆案例A", "scope": {}},
        )
    )
    o1 = _ok(alice.post("/api/work/open", json={"session_id": sid1, "card_id": card1["id"]}))
    oid1 = o1["order_id"]
    r1 = f"/api/work/general_delivery/{oid1}"
    sha1 = _ok(alice.post(r1 + "/artifacts", content=b"# v1"))["sha256"]
    _ok(alice.post(r1 + "/steps/delivery/deliver", json={"data": {"summary": "v1"}, "files": [{"filename": "a.md", "sha256": sha1}]}))
    _ok(
        alice.post(
            r1 + "/steps/delivery/redo",
            json={"reason": "缺少税率拆分表且金额未对齐，token=sk" "-1234567890abcdef1234"},
        )
    )
    _ok(alice.post(r1 + "/steps/delivery/deliver", json={"data": {"summary": "v2"}, "files": [{"filename": "a.md", "sha256": sha1}]}))
    _ok(alice.post(r1 + "/steps/delivery/redo", json={"reason": "缺少税率拆分表且金额未对齐，token=sk" "-1234567890abcdef1234"}))
    d1 = _ok(alice.post(r1 + "/steps/delivery/deliver", json={"data": {"summary": "v3"}, "files": [{"filename": "a.md", "sha256": sha1}]}))
    _ok(alice.post(r1 + "/confirm", json={"step": "delivery", "revision": d1["revision"]}))

    fric = board.ledger.friction("general_delivery", 1)
    assert fric["steps"]["delivery"]["redo"] == 2
    assert fric["steps"]["delivery"]["redo_rate"] == 1
    assert fric["redo_reasons"]
    top = fric["redo_reasons"][0]
    assert "缺少税率拆分表且金额未对齐" in top["reason"]
    assert ("sk" + "-1234567890abcdef1234") in top["reason"]
    assert top["count"] == 2
    # Must NOT have been collapsed into the old hardcoded bucket text!
    assert top["reason"] != "办理人要求重新核对交付"

    tpl_detail = next(t for t in _ok(admin.get("/api/templates"))["templates"] if t["kind"] == "general_delivery")
    full_tpl = _ok(admin.get(f"/api/templates/{tpl_detail['id']}"))
    brief = _format_friction_brief(full_tpl, 1, fric)
    assert "缺少税率拆分表且金额未对齐" in brief
    assert "2 次" in brief
    assert "请区分已知问题与猜想" in brief and "优先考虑合并" not in brief

    # 2. Objective read-only reference trail recorded on ReadArchivedWork & ReadSkill -> <work_context> & export <details>.
    _ok(admin.post("/api/enterprise/skills", json={"name": "audit-checklist", "title": "审计核验法", "body": "## 检查\n- 核对原件"}))
    _ok(bob.post("/api/skills/audit-checklist/install"))
    sid2 = _ok(bob.post("/api/sessions", json={}))["id"]
    card2 = _ok(
        bob.post(
            "/api/work/open/preview",
            json={"session_id": sid2, "kind": "general_delivery", "intent": "参考案例并续做", "scope": {}},
        )
    )
    o2 = _ok(bob.post("/api/work/open", json={"session_id": sid2, "card_id": card2["id"]}))
    oid2 = o2["order_id"]

    # Call ReadArchivedWork via Workbench.card and ReadSkill via chat_request tool handler.
    board.card("bob", sid2, "ReadArchivedWork", {"kind": "general_delivery", "order_id": oid1})
    ws2 = harness.sessions.workspace("bob", sid2)
    req2 = chat_request(
        session_id=sid2,
        actor="bob",
        text="阅读技能",
        workspace=ws2,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work={"kind": "general_delivery", "order_id": oid2},
        work_service=app.state.work,
        board=board,
    )
    read_skill_tool = next(t for t in req2.tools if t.name == "ReadSkill")
    read_skill_tool.handler({"name": "audit-checklist"})

    req2_after = chat_request(
        session_id=sid2,
        actor="bob",
        text="继续办理",
        workspace=ws2,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work={"kind": "general_delivery", "order_id": oid2},
        work_service=app.state.work,
        board=board,
    )
    assert "本单已只读查阅过：" in req2_after.system_prompt
    assert "标杆案例A" in req2_after.system_prompt
    assert "audit-checklist" in req2_after.system_prompt

    exported_audit = bob.get(f"/api/work/general_delivery/{oid2}/export", params={"mode": "audit"}).text
    assert "本单只读参考轨迹" not in exported_audit
    assert "audit-checklist" not in exported_audit

    # 3. PrepareWorkAction auto-bound parameter visibility in view & work_context_block.
    auto_spec = {
        "driver": "http_declarative",
        "kind": "action",
        "allowed_hosts": ["api.example.com"],
        "test": {"execute": "https://api.example.com/submit"},
        "sync_receipt": True,
        "parameters": ["ticket_id", "summary"],
        "input_bindings": {
            "ticket_id": {"from": "scope", "key": "ticket_id", "locked": True},
            "summary": {"from": "slot_data", "slot": "report", "key": "summary"},
        },
    }
    handler_obj = SealedHandler(auto_spec, environment="test", secrets=app.state.harness.secrets, mcp=None)
    from pulla.work.handlers import HandlerRegistry

    hreg = HandlerRegistry()
    hreg.register_action("demo.auto_write", handler_obj)
    pack = load_pack(
        {
            "kind": "auto_param_demo",
            "title": "自动参数演练",
            "slots": [
                {"id": "report", "label": "报告", "description": "交报告", "kind": "delivery", "expected_files": ["report.md"]},
                {"expected_files": ["receipt.json"], "id": "push", "label": "自动推送", "description": "推送结果", "kind": "action", "handler": "demo.auto_write"},
            ],
            "routes": [{"id": "default", "label": "默认", "steps": ["report", "push"], "confirm": []}],
            "goals": {"default": "已达到本单目标"},
        },
        handlers=hreg,
    )
    wsvc = WorkService(tmp_path / "auto_param_work", Registry([pack]))
    o_auto = wsvc.open("alice", "auto_param_demo", "测试自动绑定", {"ticket_id": "T-1", "goal": "default"}, approved_goal="default")
    wsvc.put("alice", "auto_param_demo", o_auto["order_id"], "report", data={"summary": "ok"}, uploads={"report.md": b"# ok"})
    v_auto = wsvc.read("alice", "auto_param_demo", o_auto["order_id"])
    push_step = next(s for s in v_auto["steps"] if s["id"] == "push")
    assert push_step["action_params"] == {
        "auto_bound": ["ticket_id", "summary"],
        "proposal_keys": [],
        "bound_preview": [
            {"name": "ticket_id", "label": "ticket_id", "value": "T-1"},
            {"name": "summary", "label": "summary", "value": "ok"},
        ],
    }
    ctx_auto = work_context_block(v_auto)
    assert "本步骤全部业务参数已由引擎自动绑定" in ctx_auto
    assert "proposal={}" in ctx_auto

    # 4. ForgeSealedHandler strict type validation (never leaks AttributeError: 'str' object has no attribute 'get').
    for bad_spec in (
        "not-a-dict",
        {"driver": "http_declarative", "kind": "action", "allowed_hosts": ["api.example.com"], "test": "https://api.example.com/x"},
        {"driver": "http_declarative", "kind": "action", "transport": "bad-transport"},
        {"driver": "python_isolated", "kind": "action", "source": 123},
    ):
        with pytest.raises(ValueError):
            validate(bad_spec)

    tpl_bad = _ok(admin.post("/api/templates", json={"title": "类型校验测试"}))
    with pytest.raises(ValueError, match="JSON"):
        operate(
            app.state.templates,
            "admin",
            tpl_bad["id"],
            "ForgeSealedHandler",
            {"draft_no": tpl_bad["draft"]["draft_no"], "name": "bad_h", "spec": "plain-string-not-json"},
            editor="assistant",
        )


def test_disabled_job_next_run_at_and_openwork_card_id_clarity(tmp_path):
    # 1. Disabled job has next_run_at=None on create, on disable, and AFTER manual run_one!
    store = JobStore(tmp_path / "jobs.sqlite")
    svc = JobService(store, runner=lambda actor, **kw: ("sess-1", "ok"))
    disabled_job = svc.create("alice", {"title": "停用任务", "schedule": "every 1h", "prompt": "hi", "enabled": False})
    assert disabled_job["enabled"] is False
    assert disabled_job["next_run_at"] is None

    enabled_job = svc.create("alice", {"title": "启停任务", "schedule": "every 1h", "prompt": "hi", "enabled": True})
    assert enabled_job["next_run_at"] is not None
    turned_off = svc.set_enabled("alice", enabled_job["id"], False)
    assert turned_off["enabled"] is False
    assert turned_off["next_run_at"] is None

    # Manually running a disabled job must NOT resurrect a future next_run_at!
    svc.run_one("alice", turned_off["id"])
    after_manual = svc.get("alice", turned_off["id"])
    assert after_manual["enabled"] is False
    assert after_manual["next_run_at"] is None
    assert after_manual["last_run_at"] is not None

    # 2. OpenWork / preview returns clear card_id & note distinguishing it from formal order_id.
    app, _, alice, _ = _setup(tmp_path / "app2")
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "general_delivery", "intent": "测试 card_id 语义", "scope": {}},
        )
    )
    assert card["card_id"] == card["id"]
    assert "并非正式工单号" in card["note"]


def test_browser_docker_never_mkdirs_virtual_pulla_on_host_and_cascade_visibility_and_net_envelope(tmp_path):
    from pulla.browser.local import DockerBrowser
    from pulla.browser.session import BrowserWorker
    from pulla.sdkhost.sandbox import session_allow_key

    # 1. DockerBrowser translates host workspace/scratch -> /pulla/* virtual paths, and BrowserWorker never mkdirs /pulla on host.
    host_browser = tmp_path / "accounts" / "alice" / "browser"
    host_session = tmp_path / "accounts" / "alice" / "sessions" / "sess-42"
    host_session.mkdir(parents=True)
    host_browser.mkdir(parents=True)

    mgr = ContainerManager(tmp_path, DockerConfig(bin="/usr/bin/docker", context="test-context"))
    db = DockerBrowser(tmp_path, manager=mgr)
    assert db._container_workspace("alice", str(host_session)) == f"{CONTAINER_SESSIONS_DIR}/sess-42"
    assert db._container_workspace("alice", str(host_browser / "scratch")) == f"{CONTAINER_BROWSER_DIR}/scratch"

    worker = BrowserWorker(
        command=["/bin/true"],
        state_dir=Path(CONTAINER_BROWSER_DIR),
        host_state_dir=host_browser,
        env={},
        runtime_kind="docker",
    )
    assert worker.state_dir == Path(CONTAINER_BROWSER_DIR)
    assert worker.host_state_dir == host_browser

    # 2. Upstream modification exposes last_cascade in view even when triggered by Agent (PutWorkSlot),
    # and clears automatically once downstream steps are re-lit.
    ticket = MemoryTicket()
    ticket.ensure("INC-777")
    svc = WorkService(tmp_path / "w_cas", Registry([issue_triage_pack(ticket)]))
    oid = svc.open(
        "alice",
        "issue_triage",
        "灭灯可见性测试",
        {"ticket_id": "INC-777", "goal": "report"},
        approved_goal="report",
        request_id="o-cas-1",
    )["order_id"]
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    svc.put("alice", "issue_triage", oid, "evidence", data={"summary": "v1"}, uploads={"evidence.txt": b"1"})
    svc.put("alice", "issue_triage", oid, "report", data={"summary": "rep1"}, uploads={"report.md": b"# r1"})
    # Update upstream evidence -> report is cleared -> view exposes last_cascade!
    svc.put("alice", "issue_triage", oid, "evidence", data={"summary": "v2"}, uploads={"evidence.txt": b"2"})
    v = svc.read("alice", "issue_triage", oid)
    assert v["last_cascade"] is not None
    assert v["last_cascade"]["step"] == "evidence"
    assert "report" in v["last_cascade"]["cleared"]
    assert "排查报告与建议" in v["last_cascade"]["cleared_labels"]
    # Re-lighting report resolves last_cascade automatically!
    svc.put("alice", "issue_triage", oid, "report", data={"summary": "rep2"}, uploads={"report.md": b"# r2"})
    v2 = svc.read("alice", "issue_triage", oid)
    assert v2["last_cascade"] is None

    # 3. Container network policy: loopback probes are hard-denied (zero popup); public curl respects session_allows once approved!
    roots = SandboxRoots(workspace=host_session, data_root=tmp_path)
    loopback_dec = decide_tool(
        "Bash", {"command": "curl http://127.0.0.1:8780/api/me"}, roots, allow_bash=True, allow_fs=True, container_envelope=True
    )
    assert loopback_dec.action == "deny"
    assert "回环地址" in loopback_dec.reason

    pub_first = decide_tool(
        "Bash", {"command": "curl https://api.example.com/health"}, roots, allow_bash=True, allow_fs=True, container_envelope=True
    )
    assert pub_first.action == "confirm"

    allow_key = session_allow_key("Bash", {"command": "curl https://api.example.com/health"})
    pub_second = decide_tool(
        "Bash",
        {"command": "curl https://api.example.com/v2/items"},
        roots,
        allow_bash=True,
        allow_fs=True,
        session_allows={allow_key},
        container_envelope=True,
    )
    assert pub_second.action == "allow"
    # Even with curl allowed in session, loopback MUST still be hard-denied!
    loopback_after = decide_tool(
        "Bash",
        {"command": "curl http://127.0.0.1:8780/api/me"},
        roots,
        allow_bash=True,
        allow_fs=True,
        session_allows={allow_key},
        container_envelope=True,
    )
    assert loopback_after.action == "deny"
