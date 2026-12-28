"""Regression tests for 2026-12-28v1 pre-v0.4.0 hardening items."""

from __future__ import annotations

import io
import threading
from datetime import UTC, datetime

import openpyxl
import pytest
from starlette.testclient import TestClient

from pulla.harness.failures import classify, message_for
from pulla.mcp_server.tools import Context, call as mcp_call
from pulla.schedule.service import JobService
from pulla.schedule.store import JobStore
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work.errors import StaleReceipt


def _xlsx_bytes(rows: list[list[object]], sheet: str = "明细") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_w01_template_manager_can_import_csv_and_xlsx_materials(tmp_path):
    app = create_app(tmp_path, environ={"PULLA_DESIGNERS": "manager"})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("boss", "local-test-password")
    accounts.set_password("manager", "local-test-password")
    accounts.set_password("staff", "local-test-password")
    boss = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("boss")})
    manager = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("manager")})
    staff = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("staff")})

    # Verify manager has template_admin ONLY (not super_admin).
    me = manager.get("/api/me").json()
    assert me["roles"] == ["template_admin"] and not me["is_super_admin"]

    created = manager.post("/api/templates", json={"title": "采购对账模板"})
    assert created.status_code == 201
    tid = created.json()["id"]

    # Manager (template_admin, NOT super_admin) can upload CSV and XLSX reference materials.
    csv_resp = manager.post(
        f"/api/templates/{tid}/import",
        files={"file": ("sample.csv", "sku,qty\nA1,10\n".encode("utf-8"), "text/csv")},
    )
    assert csv_resp.status_code == 200, csv_resp.text
    assert csv_resp.json()["materials"][0]["filename"] == "sample.csv"

    xlsx_raw = _xlsx_bytes([["单号", "金额"], ["PO-001", 880]], sheet="采购清单")
    xlsx_resp = manager.post(
        f"/api/templates/{tid}/import",
        files={"file": ("ledger.xlsx", xlsx_raw, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert xlsx_resp.status_code == 200, xlsx_resp.text
    mat = xlsx_resp.json()["materials"][0]
    assert mat["filename"] == "ledger.xlsx.txt"
    stored = app.state.templates.material("manager", tid, mat["sha256"])
    assert "采购清单" in stored["text"] and "PO-001" in stored["text"] and "880" in stored["text"]

    # Normal employee without template_admin is still blocked with 403.
    denied = staff.post(
        f"/api/templates/{tid}/import",
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert denied.status_code == 403
    assert boss.get(f"/api/templates/{tid}").status_code == 200


def test_w09_quota_and_rate_limit_messages_are_honest_and_redacted():
    # Plain 429 rate limit
    assert classify(RuntimeError("HTTP 429 Too Many Requests: rate limit reached")) == "rate_limit"
    msg_429 = message_for("rate_limit")
    assert "HTTP 429" in msg_429 and "核对当前工单与文件状态" in msg_429
    assert "外部未确认动作未发出" not in msg_429

    # 429 / explicit quota phrases -> quota
    err_quota = {"status_code": 429, "message": "insufficient_quota: You exceeded your current quota"}
    assert classify(err_quota) == "quota"
    assert classify(RuntimeError("账户余额不足，请充值")) == "quota"
    assert classify(RuntimeError("insufficient_balance")) == "quota"
    msg_quota = message_for("quota")
    assert "额度不足" in msg_quota and "外部未确认动作未发出" not in msg_quota

    # Generic words must NEVER be misclassified as quota!
    assert classify(RuntimeError("Insufficient disk space on /var")) == "internal"
    assert classify(RuntimeError("Load balancer timed out")) == "timeout"
    assert classify(RuntimeError("credit check failed")) == "internal"

    # Non-429 upstream error
    assert classify(RuntimeError("HTTP 503 Service Unavailable")) == "upstream"
    msg_up = message_for("upstream")
    assert "上游模型服务暂时不可用" in msg_up and "外部未确认动作未发出" not in msg_up

    # message_for never accepts or echoes raw exception text / headers like x-api-key.
    for code in ("quota", "rate_limit", "upstream", "model", "internal"):
        assert "x-api-key" not in message_for(code) and "sk-" not in message_for(code)


def test_w16_once_job_records_running_state_during_execution(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    entered = threading.Event()
    release = threading.Event()
    observed: dict = {}

    def runner(actor, *, prompt, session_id=None, title=""):
        observed["job_while_running"] = store.get(actor, job["id"])
        observed["runs_while_running"] = store.runs(actor, job["id"])
        entered.set()
        release.wait(timeout=5)
        return ("sess-once-1", "已完成汇报")

    svc = JobService(store, clock=lambda: datetime(2026, 12, 28, 9, 0, tzinfo=UTC), runner=runner)
    job = svc.create("alice", {"title": "单次汇报", "prompt": "生成今日简报", "schedule": "at 2026-12-28 09:00"})

    result_box = []
    worker = threading.Thread(target=lambda: result_box.append(svc.run_one("alice", job["id"])))
    worker.start()
    assert entered.wait(timeout=5)
    release.set()
    worker.join(timeout=5)

    # While executing, the job shows running=True and a running job_run record already exists.
    assert observed["job_while_running"]["running"] is True
    assert len(observed["runs_while_running"]) == 1
    assert observed["runs_while_running"][0]["status"] == "running"

    # After finishing, the one-time job is disabled with no next_run_at, running=False, and 1 ok run.
    after = store.get("alice", job["id"])
    runs = store.runs("alice", job["id"])
    assert after["enabled"] is False
    assert after["running"] is False
    assert after["next_run_at"] is None
    assert after["last_run_at"] is not None
    assert len(runs) == 1 and runs[0]["status"] == "ok" and runs[0]["session_id"] == "sess-once-1"


def test_w16_startup_recovery_clears_orphaned_running_runs_after_crash(tmp_path):
    db_path = tmp_path / "jobs_crash.sqlite"
    store1 = JobStore(db_path)
    svc1 = JobService(store1, clock=lambda: datetime(2026, 12, 28, 9, 0, tzinfo=UTC))
    once_job = svc1.create("alice", {"title": "崩前单次任务", "prompt": "hi", "schedule": "at 2026-12-28 09:00"})
    repeat_job = svc1.create("alice", {"title": "崩前循环任务", "prompt": "hi", "schedule": "every 1h"})
    # Simulate process crash mid-execution: next_run_at cleared for once_job, running rows left in job_run.
    store1.update("alice", once_job["id"], {"next_run_at": None})
    store1.add_run({"job_id": once_job["id"], "started_at": "2026-12-28T09:00:00+00:00", "status": "running"})
    store1.add_run({"job_id": repeat_job["id"], "started_at": "2026-12-28T09:00:00+00:00", "status": "running"})
    assert store1.get("alice", once_job["id"])["running"] is True
    assert store1.get("alice", repeat_job["id"])["running"] is True

    # Simulate server restart: creating a fresh JobStore settles orphaned running rows on initialize().
    store2 = JobStore(db_path)
    once_after = store2.get("alice", once_job["id"])
    repeat_after = store2.get("alice", repeat_job["id"])
    assert once_after["running"] is False and once_after["enabled"] is False
    assert repeat_after["running"] is False and repeat_after["enabled"] is True

    once_runs = store2.runs("alice", once_job["id"])
    assert len(once_runs) == 1 and once_runs[0]["status"] == "error"
    assert "服务重启中断" in (once_runs[0]["error"] or "") and once_runs[0]["finished_at"]
    repeat_runs = store2.runs("alice", repeat_job["id"])
    assert len(repeat_runs) == 1 and repeat_runs[0]["status"] == "error"


def test_m09_m12_m13_mcp_error_and_search_hints(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"alice"})), environ={})
    ctx = Context(app.state.harness.sessions.workbench, {"id": "tok-1", "actor": "alice", "allow_admin": True}, "http://test")

    # M13: top-level route / goal on pulla_open_order points directly to scope.route / scope.goal.
    with pytest.raises(ValueError, match=r"scope\.route.*scope\.goal"):
        mcp_call(ctx, "pulla_open_order", {"kind": "issue_triage", "intent": "查单", "route": "full", "goal": "report"}, {})
    with pytest.raises(ValueError, match=r"scope\.goal"):
        mcp_call(ctx, "pulla_open_order", {"kind": "issue_triage", "intent": "查单", "goal": "report"}, {})

    # M12: search_orders returning 0 items under default status="active" includes a clear hint.
    empty = mcp_call(ctx, "pulla_search_orders", {"q": "完全不存在的关键词"}, {})
    assert empty["items"] == []
    assert empty["status"] == "active"
    assert "status=\"all\"" in empty.get("hint", "") and "pulla_search_archive" in empty.get("hint", "")

    empty_all = mcp_call(ctx, "pulla_search_orders", {"q": "完全不存在的关键词", "status": "all"}, {})
    assert "hint" not in empty_all

    # M09: duplicate filename in get_order lists each candidate's full sha256, 12-char prefix, step, and adopted flag.
    opened = mcp_call(ctx, "pulla_open_order", {"kind": "issue_triage", "intent": "同名文件测试", "scope": {"goal": "report"}}, {})
    oid = opened["order_id"]
    rev = opened["revision"]
    s1 = mcp_call(ctx, "pulla_submit_step", {
        "order_id": oid, "kind": "issue_triage", "step": "evidence", "revision": rev,
        "files": [
            {"filename": "evidence.txt", "content_text": "ev"},
            {"filename": "notes.md", "content_text": "first version"},
        ],
    }, {})
    sha1 = next(f["sha256"] for f in s1["steps"][0]["files"] if f["filename"] == "notes.md")
    s2 = mcp_call(ctx, "pulla_submit_step", {
        "order_id": oid, "kind": "issue_triage", "step": "report", "revision": s1["revision"],
        "files": [
            {"filename": "report.md", "content_text": "rep"},
            {"filename": "notes.md", "content_text": "second version"},
        ],
    }, {})
    sha2 = next(
        f["sha256"]
        for f in next(s for s in s2["steps"] if s["id"] == "report")["files"]
        if f["filename"] == "notes.md"
    )
    assert sha1 != sha2

    with pytest.raises(ValueError) as excinfo:
        mcp_call(ctx, "pulla_get_order", {"order_id": oid, "kind": "issue_triage", "filename": "notes.md"}, {})
    err_text = str(excinfo.value)
    assert sha1 in err_text and sha1[:12] in err_text
    assert sha2 in err_text and sha2[:12] in err_text
    assert "evidence" in err_text and "report" in err_text and "已采纳" in err_text

    # Picking one by sha256 works on the very next call.
    picked = mcp_call(ctx, "pulla_get_order", {"order_id": oid, "kind": "issue_triage", "filename": "notes.md", "sha256": sha2}, {})
    assert picked["file"]["content_text"] == "second version"


def test_m10_upstream_stale_receipt_behavior_remains_stable(tmp_path):
    from pulla.templates.forge import Forge
    from pulla.work import HandlerRegistry, Registry, WorkService
    from pulla.work.declaration import load_pack
    from pulla.work.sealed_runner import _Reply

    slots = [
        {"id": "input", "kind": "delivery", "label": "原始资料", "description": "上传", "expected_files": ["a.txt"]},
        {"id": "check", "kind": "capture", "label": "查账", "description": "查账", "expected_files": ["check.json"],
         "capabilities": [{"handler": "chk", "title": "查账", "kind": "capture"}]},
    ]
    body = {"kind": "stale_up", "title": "上游变更测试", "slots": slots, "goals": {"full": "完成"},
            "routes": [{"id": "full", "steps": ["input", "check"]}]}

    class Check:
        resolve_inputs = True
        spec = Forge.output_spec(body, "chk", {"connector_tool": "erp.chk", "output_file": "check.json"})

        def capture(self, doc, proposal=None):
            reply = _Reply({"ok": True}, http_status=200)
            reply.effective_inputs, reply.field_sources = proposal or {}, {}
            return reply

    handlers = HandlerRegistry()
    handlers.register_capture("chk", Check())
    svc = WorkService(tmp_path / "work3", Registry([load_pack(body, handlers=handlers)]))
    order = svc.open("alice", "stale_up", "测试", {"goal": "full"}, approved_goal="full")
    oid = order["order_id"]
    svc.put("alice", "stale_up", oid, "input", uploads={"a.txt": b"v1"})
    cap = svc.capture("alice", "stale_up", oid, "check", handler_name="chk")
    rid = cap["receipt"]["receipt_id"]
    # Redo upstream input step -> makes earlier capture receipt stale_upstream.
    svc.redo("alice", "stale_up", oid, "input", "更新材料")
    after_v2 = svc.put("alice", "stale_up", oid, "input", uploads={"a.txt": b"v2"})
    with pytest.raises(StaleReceipt):
        svc.put("alice", "stale_up", oid, "check", revision=after_v2["revision"], receipt_ids=[rid])
    ok = svc.put("alice", "stale_up", oid, "check", revision=after_v2["revision"], receipt_ids=[rid],
                 confirm_stale_receipt=True)
    assert ok["goal_met"] and ok["steps"][1]["stale_receipt_adopted"] is True
