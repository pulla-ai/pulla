"""Slim Issue Triage six-slot pack: work order executes write/verify; no company clients."""

from receipt_support import adopt
import pytest

from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.work import Conflict, Registry, WorkService


def make(tmp_path, ticket=None):
    ticket = ticket or MemoryTicket()
    ticket.ensure("INC-1", summary="客户问题", description="原描述")
    svc = WorkService(tmp_path, Registry([issue_triage_pack(ticket)]))
    return svc, ticket


def open_issue_triage(svc, goal="verified", repair=False, key="INC-1"):
    scope = {"goal": goal, "with_fix": repair}
    if key:
        scope["ticket_id"] = key
    return svc.open("alice", "issue_triage", "处理反馈", scope, approved_goal=goal, request_id="issue_triage-1")


def test_six_slots_appear_in_order_when_a_ticket_key_is_present(tmp_path):
    svc, _ = make(tmp_path)
    view = open_issue_triage(svc, repair=True)
    assert [s["id"] for s in view["steps"]] == [
        "snapshot",
        "evidence",
        "report",
        "fix_log",
        "writeback",
        "verified",
    ]
    assert view["steps"][0]["kind"] == "capture"
    assert view["steps"][4]["kind"] == "action"
    assert view["actions"]["ReadTicketSnapshot"]["order_id"] == view["order_id"]


def test_without_a_ticket_key_the_line_is_evidence_and_report(tmp_path):
    svc, _ = make(tmp_path)
    view = svc.open(
        "alice",
        "issue_triage",
        "只调查",
        {"goal": "report"},
        approved_goal="report",
        request_id="local",
    )
    assert [s["id"] for s in view["steps"]] == ["evidence", "report"]
    assert view["steps"][1]["needs_confirm"] is True


def test_agent_can_put_expected_file_into_capture_slot_when_resolving_directly(tmp_path):
    svc, _ = make(tmp_path)
    oid = open_issue_triage(svc)["order_id"]
    with pytest.raises(ValueError, match="还没放"):
        svc.put("alice", "issue_triage", oid, "snapshot", data={"ticket": {}})
    svc.put(
        "alice",
        "issue_triage",
        oid,
        "snapshot",
        uploads={"snapshot.json": b'{"ticket": {"key": "INC-MANUAL"}}'},
    )
    view = svc.read("alice", "issue_triage", oid)
    assert view["steps"][0]["state"] == "done"


def test_work_order_captures_the_ticket_then_accepts_deliveries_then_writes(tmp_path):
    svc, ticket = make(tmp_path)
    view = open_issue_triage(svc, repair=True)
    oid = view["order_id"]
    view = adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    assert view["steps"][0]["state"] == "done"
    assert view["steps"][0]["evidence"]["ticket"]["key"] == "INC-1"
    svc.put("alice", "issue_triage", oid, "evidence", data={"note": "截图已附"}, uploads={"evidence.txt": b"evidence"})
    svc.put(
        "alice",
        "issue_triage",
        oid,
        "report",
        data={"summary": "根因已明确", "reply": "已修复，请验收"},
        uploads={"report.md": b"# Report\n"},
    )
    svc.put("alice", "issue_triage", oid, "fix_log", data={"method": "重启服务"}, uploads={"fix_log.log": b"ok"})
    with pytest.raises(ValueError, match="还没放"):
        svc.put("alice", "issue_triage", oid, "writeback", data={"comment": "no"})
    prepared = svc.prepare_action(
        "alice", "issue_triage", oid, "writeback", {"comment": "已修复，请验收", "status": "Done"}
    )
    with pytest.raises(Conflict, match="本人在确认卡上提交"):
        svc.submit_action("alice", "issue_triage", oid, "writeback", token=prepared["token"])
    view = adopt(svc, "alice", svc.submit_action(
        "alice", "issue_triage", oid, "writeback", token=prepared["token"], user_confirmed=True
    ))
    assert view["steps"][4]["state"] == "done"
    assert ticket.issues["INC-1"]["status"] == "Done"
    assert ticket.issues["INC-1"]["comments"][-1]["body"] == "已修复，请验收"
    view = adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "verified"))
    assert view["goal_met"]
    assert view["steps"][-1]["receipts"][0]["raw_body"]["ticket"]["comments"][-1]["body"] == "已修复，请验收"


def test_a_write_without_receipt_freezes_the_order_until_reconcile_or_redo(tmp_path):
    ticket = MemoryTicket()
    ticket.ensure("INC-1")
    ticket.mode = "pending"
    svc, ticket = make(tmp_path, ticket)
    oid = open_issue_triage(svc)["order_id"]
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    svc.put("alice", "issue_triage", oid, "evidence", data={"note": "材料"}, uploads={"evidence.txt": b"ev"})
    svc.put("alice", "issue_triage", oid, "report", data={"reply": "处理中"}, uploads={"report.md": b"# Report\n"})
    prepared = svc.prepare_action("alice", "issue_triage", oid, "writeback", {"comment": "处理中"})
    view = svc.submit_action(
        "alice", "issue_triage", oid, "writeback", token=prepared["token"], user_confirmed=True
    )
    assert view["frozen"]["step"] == "writeback"
    with pytest.raises(Conflict, match="结果未知"):
        svc.put("alice", "issue_triage", oid, "report", data={"reply": "改一改"}, uploads={"report.md": b"# v2"})
    # Reconcile while remote is still pending leaves the freeze in place.
    assert svc.reconcile("alice", "issue_triage", oid, "writeback")["frozen"]["step"] == "writeback"
    # Blind redo while pending is refused; human must close or explicitly register external verification.
    with pytest.raises(Conflict, match="不能直接重做并重发"):
        svc.redo("alice", "issue_triage", oid, "writeback")
    view = svc.resolve_pending(
        "alice",
        "issue_triage",
        oid,
        "writeback",
        outcome="confirmed_not_applied",
        note="已在外部工单后台核实未写入",
    )
    assert view["frozen"] is None
    write = next(s for s in view["steps"] if s["id"] == "writeback")
    assert write["state"] == "todo"


def test_failed_write_returns_the_step_to_todo_and_keeps_the_attempt(tmp_path):
    ticket = MemoryTicket()
    ticket.ensure("INC-1")
    ticket.mode = "failed"
    svc, _ = make(tmp_path, ticket)
    oid = open_issue_triage(svc)["order_id"]
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    svc.put("alice", "issue_triage", oid, "evidence", data={"note": "材料"}, uploads={"evidence.txt": b"ev"})
    svc.put("alice", "issue_triage", oid, "report", data={"reply": "评论"}, uploads={"report.md": b"# Report\n"})
    prepared = svc.prepare_action("alice", "issue_triage", oid, "writeback", {"comment": "评论"})
    view = svc.submit_action(
        "alice", "issue_triage", oid, "writeback", token=prepared["token"], user_confirmed=True
    )
    assert view["frozen"] is None
    write = next(s for s in view["steps"] if s["id"] == "writeback")
    assert write["state"] == "todo"
    assert any(e["action"] == "receipt_recorded" for e in svc.history("alice", "issue_triage", oid))


def test_offline_capture_does_not_block_advance_or_redo_relay(tmp_path):
    from starlette.testclient import TestClient
    from pulla.server.app import create_app
    from pulla.templates.access import Access

    svc, ticket = make(tmp_path)
    oid = open_issue_triage(svc)["order_id"]
    svc.put(
        "alice",
        "issue_triage",
        oid,
        "snapshot",
        uploads={"snapshot.json": b'{"ticket": {"key": "INC-1"}}'},
    )

    # Simulate external capture handler timing out / failing.
    pack = svc.pack("issue_triage")
    orig_capture = pack.captures["snapshot"].capture

    def failing_capture(doc, *a, **kw):
        raise Conflict("系统对接接口连接失败或超时（capture）")

    pack.captures["snapshot"].capture = failing_capture
    try:
        svc.redo("alice", "issue_triage", oid, "snapshot", "重新整理")
        # advance_captures must return a valid view with capture_notice instead of raising Conflict.
        advanced = svc.advance_captures("alice", "issue_triage", oid)
        assert advanced["steps"][0]["state"] == "todo"
        assert advanced["capture_notice"]["step"] == "snapshot"
        assert "超时" in advanced["capture_notice"]["message"]
    finally:
        pack.captures["snapshot"].capture = orig_capture

    # HTTP redo endpoint must return HTTP 200 (never 409) so LampTrack immediately relays to Agent.
    app = create_app(tmp_path / "srv", access=Access(admins=frozenset({"admin"})), include_issue_triage=True, environ={})
    work_svc = app.state.work
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    opened = work_svc.open(
        "alice", "issue_triage", "排查", {"ticket_id": "INC-9", "goal": "report"}, approved_goal="report", request_id="r-redo"
    )
    order_id = opened["order_id"]
    work_svc.put("alice", "issue_triage", order_id, "snapshot", uploads={"snapshot.json": b'{"ok":true}'})
    work_svc.pack("issue_triage").captures["snapshot"].capture = failing_capture
    res = alice.post(f"/api/work/issue_triage/{order_id}/steps/snapshot/redo", json={"reason": "按新口径修订"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["steps"][0]["state"] == "todo"
    assert "snapshot" in body.get("cleared", [])

