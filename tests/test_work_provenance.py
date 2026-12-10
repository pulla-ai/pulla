"""Source labels follow write paths, while file substitutes remain freely revisable."""

from dataclasses import replace

import pytest

from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.server.builder import _format_friction_brief
from pulla.work import Conflict, Registry, WorkService
from pulla.work.ledger import Ledger, markdown, result_summary
from pulla.work.view import _slot_provenance


KIND = "issue_triage"
ACTOR = "alice"


@pytest.fixture
def work(tmp_path, backend):
    ticket = MemoryTicket()
    ticket.ensure("INC-1")
    return WorkService(tmp_path, Registry([issue_triage_pack(ticket)])), ticket


def open_order(service):
    return service.open(
        ACTOR, KIND, "核对并交付", {"goal": "verified", "ticket_id": "INC-1"},
        approved_goal="verified",
    )["order_id"]


def step(view, sid):
    return next(s for s in view["steps"] + view.get("closed_steps", []) if s["id"] == sid)


def ready_action(service, oid):
    service.capture(ACTOR, KIND, oid, "snapshot")
    service.put(ACTOR, KIND, oid, "evidence", uploads={"evidence.txt": b"logs"})
    service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"report"})


def dispatch(service, oid, *, pending=False):
    prepared = service.prepare_action(
        ACTOR, KIND, oid, "writeback", {"comment": "checked", "simulate_pending": pending},
    )
    return service.submit_action(
        ACTOR, KIND, oid, "writeback", token=prepared["token"], user_confirmed=True,
    )


def stored(service, oid):
    return service.store(KIND).read(ACTOR, oid)


@pytest.mark.parametrize("sid,filename,fallback", [
    ("snapshot", "snapshot.json", True),
    ("report", "report.md", False),
    ("writeback", "writeback_receipt.json", True),
])
def test_direct_files_cannot_claim_system_or_manual_provenance(work, sid, filename, fallback):
    service, _ = work
    oid = open_order(service)
    if sid != "snapshot":
        ready_action(service, oid)
    for claim in ("system_issued", "manual_verified"):
        service.put(
            ACTOR, KIND, oid, sid,
            data={"provenance": claim, "source": "fake", "manual_resolution": "confirmed_done"},
            uploads={filename: claim.encode()},
        )
        row = step(service.read(ACTOR, KIND, oid), sid)
        assert row["provenance"] == "self_reported"
        assert row["is_fallback"] is fallback
        assert stored(service, oid)["slots"][sid]["provenance"] == "self_reported"
        event = service.history(ACTOR, KIND, oid)[0]
        assert event["action"] == "slot_changed"
        assert event["provenance"] == "self_reported"
        assert event["slot_kind"] == row["kind"]
        assert event["fallback"] is fallback


def test_capture_persists_authoritative_provenance_and_source_only_changes(work):
    service, _ = work
    oid = open_order(service)
    captured = service.capture(ACTOR, KIND, oid, "snapshot")
    assert step(captured, "snapshot")["provenance"] == "system_issued"
    assert not step(captured, "snapshot")["is_fallback"]
    event = service.history(ACTOR, KIND, oid)[0]
    assert (event["provenance"], event["slot_kind"], event["fallback"]) == ("system_issued", "capture", False)

    # The same fact must still save when its authoritative source changes.
    store = service.store(KIND)
    with store.tx() as db:
        doc = store.load(db, ACTOR, oid)
        doc["slots"]["snapshot"]["provenance"] = "self_reported"
        store.save(db, doc, "fixture", {})
        rev = doc["revision"]
        upgraded = store.capture_in(db, doc, "snapshot")
    assert upgraded["revision"] == rev + 1
    assert stored(service, oid)["slots"]["snapshot"]["provenance"] == "system_issued"
    with store.tx() as db:
        doc = store.load(db, ACTOR, oid)
        assert store.capture_in(db, doc, "snapshot")["revision"] == upgraded["revision"]


@pytest.mark.parametrize("completion,provenance", [
    ("execute", "system_issued"), ("reconcile", "system_issued"), ("manual", "manual_verified"),
])
def test_external_completion_stays_protected_and_survives_historical_reads(work, completion, provenance):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    result = dispatch(service, oid, pending=completion != "execute")
    if completion == "reconcile":
        result = service.reconcile(ACTOR, KIND, oid, "writeback")
    elif completion == "manual":
        result = service.resolve_pending(
            ACTOR, KIND, oid, "writeback", outcome="confirmed_done", note="已在外部查看到回执",
        )
    assert ticket.calls == 1
    assert step(result, "writeback")["state"] == "done"
    assert step(result, "writeback")["provenance"] == provenance
    assert not step(result, "writeback")["is_fallback"]
    assert stored(service, oid)["slots"]["writeback"]["provenance"] == provenance
    if completion == "manual":
        assert step(result, "writeback")["receipt_summary"].startswith("人工核实「回执写回」已落地")
    with pytest.raises(Conflict, match="已向外部系统执行写入"):
        service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"changed"})
    with pytest.raises(Conflict, match="已向外部系统执行写入"):
        service.redo(ACTOR, KIND, oid, "report")
    # PutWorkSlot cannot overwrite an already-executed external action with a self-reported substitute.
    with pytest.raises(Conflict, match="不能用自述替代文件覆盖已签发回执"):
        service.put(ACTOR, KIND, oid, "writeback", uploads={"writeback_receipt.json": b"overwrite"})
    service.capture(ACTOR, KIND, oid, "verified")
    historical = service.read(ACTOR, KIND, oid, revision=result["revision"])
    assert step(historical, "writeback")["provenance"] == provenance
    assert not step(historical, "verified")["provenance"]


@pytest.mark.parametrize("completion,provenance", [("reconcile", "system_issued"), ("manual", "manual_verified")])
def test_closed_pending_actions_keep_source_and_originals_after_resolution(work, completion, provenance):
    service, _ = work
    oid = open_order(service)
    ready_action(service, oid)
    pending = dispatch(service, oid, pending=True)
    req = pending["frozen"]["request"]
    service.close_step(ACTOR, KIND, oid, "writeback")
    if completion == "reconcile":
        result = service.reconcile(ACTOR, KIND, oid, "writeback", request_id=req)
    else:
        result = service.resolve_pending(
            ACTOR, KIND, oid, "writeback", outcome="confirmed_done", note="人工查到已落地", request_id=req,
        )
    row = step(result, "writeback")
    assert row["state"] == "closed"
    assert row["provenance"] == provenance
    assert not row["is_fallback"]
    assert row["files"]
    assert service.get_artifact(ACTOR, KIND, oid, row["files"][0]["sha256"])
    assert result["unresolved_receipts"][0]["provenance"] == provenance
    restored = service.restore_step(ACTOR, KIND, oid, "writeback")
    assert step(restored, "writeback")["provenance"] == provenance
    with pytest.raises(Conflict):
        service.redo(ACTOR, KIND, oid, "report")


@pytest.mark.parametrize("edit", ["put", "redo"])
def test_fallback_action_does_not_lock_upstream_and_cascades_normally(work, edit):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    service.put(ACTOR, KIND, oid, "writeback", uploads={"writeback_receipt.json": b"alternative"})
    delivered = service.put(ACTOR, KIND, oid, "verified", uploads={"verify_receipt.json": b"readout"})
    assert delivered["goal_met"] and ticket.calls == 0
    if edit == "put":
        result = service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"changed"})
    else:
        result = service.redo(ACTOR, KIND, oid, "report")
    assert {"writeback", "verified"}.issubset(result["cleared"])
    result = service.read(ACTOR, KIND, oid)
    assert not step(result, "writeback")["files"]
    assert step(result, "writeback")["provenance"] is None
    assert not step(result, "writeback")["is_fallback"]
    # Original history remains honest after the current line is reset.
    historical = service.read(ACTOR, KIND, oid, revision=delivered["revision"])
    assert step(historical, "writeback")["is_fallback"]


@pytest.mark.parametrize("evidence", ["confirmation", "history", "unknown"])
def test_legacy_actions_keep_conservative_upstream_protection(work, evidence):
    service, _ = work
    oid = open_order(service)
    ready_action(service, oid)
    dispatch(service, oid)
    store = service.store(KIND)
    with store.tx() as db:
        doc = store.load(db, ACTOR, oid)
        value = doc["slots"]["writeback"]
        value.pop("provenance")
        if evidence != "confirmation":
            value.pop("confirmation_mode")
        if evidence != "history":
            doc["history"] = []
        store.save(db, doc, "legacy_fixture", {})
    row = step(service.read(ACTOR, KIND, oid), "writeback")
    assert row["provenance"] == (None if evidence == "unknown" else "system_issued")
    assert not row["is_fallback"]
    with pytest.raises(Conflict):
        service.redo(ACTOR, KIND, oid, "report")


def test_legacy_file_sources_do_not_invent_system_certification():
    doc = {"history": []}
    assert _slot_provenance(doc, "step", "capture", {}) is None
    assert _slot_provenance(doc, "step", "capture", {"data": {"source": "agent"}}) is None
    assert _slot_provenance(doc, "step", "delivery", {"files": [{}]}) == "self_reported"
    assert _slot_provenance(doc, "step", "action", {
        "data": {"manual_resolution": "confirmed_done"}, "confirmation_mode": "manual",
    }) == "manual_verified"


def test_friction_deduplicates_fallback_orders_and_respects_template_version(work):
    service, _ = work
    ledger = Ledger(service, service.access)
    assert ledger.friction(KIND, 1)["orders"] == 0
    oid = open_order(service)
    for body in (b"substitute one", b"substitute two", b"substitute three"):
        service.put(ACTOR, KIND, oid, "snapshot", uploads={"snapshot.json": body})
    service.put(ACTOR, KIND, oid, "evidence", uploads={"evidence.txt": b"logs"})
    service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"report"})
    for body in (b"alternative one", b"alternative two"):
        service.put(ACTOR, KIND, oid, "writeback", uploads={"writeback_receipt.json": body})
    fresh = open_order(service)
    ready_action(service, fresh)
    dispatch(service, fresh)
    service.registry.register(replace(service.pack(KIND), version=2))
    another_version = open_order(service)
    service.put(ACTOR, KIND, another_version, "snapshot", uploads={"snapshot.json": b"v2"})
    stats = ledger.friction(KIND, 1)
    assert stats["orders"] == 2
    for sid in ("snapshot", "writeback"):
        assert stats["steps"][sid]["fallback"] == 1
        assert stats["steps"][sid]["fallback_rate"] == 0.5
    assert stats["steps"]["report"]["fallback_rate"] == 0
    assert ledger.friction(KIND, 2)["steps"]["snapshot"]["fallback_rate"] == 1
    assert "自述替代率 50.0%" in _format_friction_brief({}, 1, stats)


def test_markdown_labels_only_substituted_external_facts(work):
    service, _ = work
    oid = open_order(service)
    ready_action(service, oid)
    service.put(ACTOR, KIND, oid, "writeback", uploads={"writeback_receipt.json": b"alternative"})
    final = service.capture(ACTOR, KIND, oid, "verified")
    archived = Ledger(service, service.access).archived(ACTOR, KIND, oid)
    assert step(archived, "writeback")["is_fallback"]
    assert "自述替代说明" in archived["result_summary"]
    assert "已执行" not in archived["result_summary"]
    assert "已读回核验" not in archived["result_summary"]
    exported = markdown(archived)
    assert exported.count("> 来源：自述替代提交（非外部系统签发）") == 1
    assert "## 回执写回\n\n> 来源：自述替代提交（非外部系统签发）" in exported
    assert "来源：" not in markdown({"steps": [step(final, "report"), step(final, "snapshot")]})


def test_self_reported_readback_cannot_certify_an_executed_action():
    summary = result_summary([
        {"state": "done", "kind": "action", "label": "写回", "provenance": "system_issued", "evidence": {}},
        {"state": "done", "kind": "capture", "provenance": "self_reported", "evidence": {"verified": True}},
    ])
    assert summary == "已执行「写回」"
