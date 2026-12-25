"""Executor surface: refusals pull attention back to whatever is still missing."""

from receipt_support import adopt
from pulla.executor import Delivery, EngineSurface, Rejection, focus
from pulla.harness.adapter import HarnessAdapter, after_compaction
from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.work import Registry, WorkService


def setup_service(tmp_path):
    ticket = MemoryTicket()
    ticket.ensure("INC-1", summary="客户问题")
    svc = WorkService(tmp_path, Registry([issue_triage_pack(ticket)]))
    view = svc.open(
        "alice",
        "issue_triage",
        "处理反馈",
        {"goal": "verified", "ticket_id": "INC-1"},
        approved_goal="verified",
        request_id="ex-1",
    )
    return svc, EngineSurface(svc), view["order_id"]


def test_submit_before_the_current_slot_returns_a_rejection_with_attention(tmp_path):
    svc, surface, oid = setup_service(tmp_path)
    result = surface.submit(
        "alice", Delivery(order_id=oid, slot="evidence", data={"note": "还早"}, kind="issue_triage")
    )
    assert isinstance(result, Rejection)
    assert result.reason == "blocked"
    assert result.missing == ["snapshot"]
    assert "原单快照" in result.message
    assert "原单快照" in result.attention
    assert result.view["steps"][0]["state"] == "todo"


def test_read_and_compaction_hook_repeat_what_is_missing(tmp_path):
    svc, surface, oid = setup_service(tmp_path)
    view = surface.read("alice", oid, kind="issue_triage")
    reminder = focus(view)
    assert "原单快照" in reminder
    adapter = HarnessAdapter(surface)
    pulled = after_compaction(adapter, "alice", oid, kind="issue_triage")
    assert pulled["attention"] == reminder
    handled = adapter.handle("alice", "ReadWork", {"order_id": oid, "kind": "issue_triage"})
    assert handled["attention"] == reminder
    # After the work order captures the ticket, attention moves to evidence.
    adopt(svc, "alice", svc.capture("alice", "issue_triage", oid, "snapshot"))
    handled = adapter.handle(
        "alice",
        "PutWorkSlot",
        {"order_id": oid, "kind": "issue_triage", "slot": "evidence", "data": {"note": "材料"}, "uploads": {"evidence.txt": b"ev"}},
    )
    assert handled["rejected"] is False
    assert "补充证据" not in handled["attention"] or "排查报告" in handled["attention"]
    assert "排查报告" in handled["attention"]


def test_put_through_the_adapter_is_rejected_with_attention_when_blocked(tmp_path):
    _, surface, oid = setup_service(tmp_path)
    adapter = HarnessAdapter(surface)
    handled = adapter.handle(
        "alice",
        "PutWorkSlot",
        {"order_id": oid, "kind": "issue_triage", "slot": "report", "data": {"summary": "还早"}},
    )
    assert handled["rejected"] is True
    assert handled["missing"] == ["snapshot"]
    assert "还缺" in handled["attention"] or "原单快照" in handled["attention"]
