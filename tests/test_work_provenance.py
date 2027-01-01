"""Source labels follow write paths, while file substitutes remain freely revisable."""

from receipt_support import adopt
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
    adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "snapshot"))
    service.put(ACTOR, KIND, oid, "evidence", uploads={"evidence.txt": b"logs"})
    service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"report"})


def dispatch(service, oid, *, pending=False):
    prepared = service.prepare_action(
        ACTOR, KIND, oid, "writeback", {"comment": "checked", "simulate_pending": pending},
    )
    result = service.submit_action(
        ACTOR, KIND, oid, "writeback", token=prepared["token"], user_confirmed=True,
    )
    return result if pending else adopt(service, ACTOR, result)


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
    captured = adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "snapshot"))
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
    assert stored(service, oid)["slots"]["snapshot"]["provenance"] == "self_reported"
    with store.tx() as db:
        doc = store.load(db, ACTOR, oid)
        assert store.capture_in(db, doc, "snapshot")["revision"] == upgraded["revision"] + 1
        assert len(doc["receipts"]["snapshot"]) == 3 and doc["slots"]["snapshot"]["provenance"] == "self_reported"


@pytest.mark.parametrize("completion,provenance", [
    ("execute", "system_issued"), ("reconcile", "system_issued"), ("manual", "manual_verified"),
])
def test_external_completion_stays_protected_and_survives_historical_reads(work, completion, provenance):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    result = dispatch(service, oid, pending=completion != "execute")
    if completion == "reconcile":
        result = adopt(service, ACTOR, service.reconcile(ACTOR, KIND, oid, "writeback"))
    elif completion == "manual":
        result = service.resolve_pending(
            ACTOR, KIND, oid, "writeback", outcome="confirmed_done", note="已在外部查看到回执",
        )
    assert ticket.calls == 1
    row = step(result, "writeback")
    if completion != "manual":
        assert row["sent_at"] and row["recorded_revision"] <= result["revision"]
        assert ("reconciled_at" in row) == (completion == "reconcile")
        assert "executed_at" not in row  # the provider did not attest a write time
    assert step(result, "writeback")["state"] == "done"
    assert step(result, "writeback")["provenance"] == provenance
    assert not step(result, "writeback")["is_fallback"]
    assert stored(service, oid)["slots"]["writeback"]["provenance"] == provenance
    if completion == "manual":
        assert step(result, "writeback")["receipt_summary"].startswith("人工核实「回执写回」已落地")
    with pytest.raises(Conflict, match="已采纳外部写入回执"):
        service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"changed"})
    with pytest.raises(Conflict, match="已采纳外部写入回执"):
        service.redo(ACTOR, KIND, oid, "report")
    # PutWorkSlot cannot overwrite an already-executed external action with a self-reported substitute.
    with pytest.raises(Conflict, match="与原件不一致"):
        service.put(ACTOR, KIND, oid, "writeback", uploads={"writeback_receipt.json": b"overwrite"})
    adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "verified"))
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
    closed = service.close_step(ACTOR, KIND, oid, "writeback")
    assert "unresolved" in closed["outcome"]["flags"]
    assert "提前结束" in markdown(closed) and "待核对，勿重发" in markdown(closed)
    if completion == "reconcile":
        result = service.reconcile(ACTOR, KIND, oid, "writeback", request_id=req)
    else:
        result = service.resolve_pending(
            ACTOR, KIND, oid, "writeback", outcome="confirmed_done", note="人工查到已落地", request_id=req,
        )
    row = step(result, "writeback")
    assert row["state"] == "closed"
    assert not row["is_fallback"]
    assert "unresolved" not in result["outcome"]["flags"] and "early_close" in result["outcome"]["flags"]
    assert row["receipts"][-1]["provenance"] == provenance
    assert service.get_artifact(ACTOR, KIND, oid, row["receipts"][-1]["sha256"])
    restored = service.restore_step(ACTOR, KIND, oid, "writeback")
    assert not row["files"] and row["provenance"] is None
    receipt = row["receipts"][-1]
    assert receipt["stale_upstream"] and not receipt["adopted"]
    restored = service.complete_step(
        ACTOR, KIND, oid, "writeback", receipt_ids=[receipt["receipt_id"]],
        confirm_stale_receipt=True, stale_receipt_note="已核对关闭前的请求",
    )
    assert step(restored, "writeback")["stale_receipt_adopted"]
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
    final = adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "verified"))
    assert "verified" not in step(final, "verified")["evidence"]
    archived = Ledger(service, service.access).archived(ACTOR, KIND, oid)
    assert step(archived, "writeback")["is_fallback"]
    assert "fallback" in archived["outcome"]["flags"]
    assert "已交付 · 已归档" not in markdown(archived)
    assert "自述替代说明" in archived["result_summary"]
    assert "已执行" not in archived["result_summary"]
    assert "已读回核验" not in archived["result_summary"]
    exported = markdown(archived)
    assert exported.count("> 来源：自述替代提交（非外部系统签发）") == 1
    assert "## 回执写回\n\n> 来源：自述替代提交（非外部系统签发）" in exported
    assert "来源：" not in markdown({"steps": [step(final, "report"), step(final, "snapshot")]})


def test_self_reported_readback_cannot_certify_an_executed_action():
    summary = result_summary([
        {"state": "done", "kind": "action", "label": "写回", "provenance": "system_issued", "evidence": {"request": "r1"}},
        {"state": "done", "kind": "capture", "provenance": "self_reported",
         "evidence": {"verified": True, "verified_request": "r1"}},
    ])
    assert summary == "已采纳「写回」回执"


def test_unrelated_capture_cannot_certify_an_executed_action():
    write = {"state": "done", "kind": "action", "label": "写回", "provenance": "system_issued",
             "evidence": {"request": "r1"}}
    for proof in ({"verified": True}, {"verified": True, "verified_request": "r2"}):
        read = {"state": "done", "kind": "capture", "provenance": "system_issued", "evidence": proof}
        assert result_summary([write, read]) == "已采纳「写回」回执"


def test_request_identity_and_provider_payload_are_separate(work):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    dispatch(service, oid, pending=True)
    request, = ticket.writes
    original = ticket.writes[request]
    ticket.writes[request] = dict(original, request="other")
    pending = service.reconcile(ACTOR, KIND, oid, "writeback")
    assert not pending["frozen"] and pending["receipt"]["request_id"] == request
    assert pending["receipt"]["raw_body"]["request"] == "other"
    assert step(pending, "writeback")["state"] == "todo"
    written = "2026-12-12T22:13:06Z"
    ticket.writes[request] = {"status": "done", "request": request, "received": {"id": 123, "executed_at": written}}
    reconciled = adopt(service, ACTOR, service.reconcile(ACTOR, KIND, oid, "writeback"))
    receipt = step(reconciled, "writeback")
    assert not receipt.get("executed_at") and receipt["reconciled_at"] != written
    assert receipt["evidence"]["received"]["executed_at"] == written
    ticket.writes[request] = dict(original, ticket=dict(original["ticket"], key="INC-2"))
    read = service.capture(ACTOR, KIND, oid, "verified")
    assert not read["goal_met"] and read["receipt"]["raw_body"]["ticket"]["key"] == "INC-2"
    ticket.writes[request] = original
    final = adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "verified"))
    assert step(final, "verified")["receipts"][-1]["raw_body"] == original
    assert ticket.calls == 1


def test_readback_leaves_field_comparison_to_agent(work):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    preview = service.prepare_action(ACTOR, KIND, oid, "writeback", {"fields": {"priority": "high"}})
    adopt(service, ACTOR, service.submit_action(ACTOR, KIND, oid, "writeback", token=preview["token"], user_confirmed=True))
    receipt, = ticket.writes.values()
    receipt["ticket"]["priority"] = "normal"
    view = service.capture(ACTOR, KIND, oid, "verified")
    assert view["receipt"]["raw_body"]["ticket"]["priority"] == "normal"
    assert not view["goal_met"]


def test_unknown_sources_do_not_certify_a_write_or_a_readback():
    write = {"state": "done", "kind": "action", "label": "写回", "evidence": {}}
    read = {"state": "done", "kind": "capture", "evidence": {"verified": True}}
    assert "来源不明" in result_summary([write])
    assert "已读回核验" not in result_summary([dict(write, provenance="system_issued"), read])


def test_compressed_history_retains_external_source_and_confirmation():
    from pulla.harness.adapter import agent_work_view
    steps = [
        {"kind": "capture", "provenance": "self_reported", "is_fallback": True},
        {"kind": "action", "provenance": "system_issued", "confirmation_mode": "full_auto"},
        {"kind": "delivery"}, {"kind": "delivery"},
    ]
    view = {"steps": [dict(s, id=str(i), label="step", state="done") for i, s in enumerate(steps)]}
    compact = agent_work_view(view)["steps"]
    assert compact[0]["is_fallback"] and compact[1]["confirmation_mode"] == "full_auto"
    assert compact[1]["provenance"] == "system_issued"


def test_p0_1_action_params_bound_preview_and_contract(tmp_path):
    from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec
    from pulla.work import parameters

    executed_calls = []

    class _TypedAction:
        spec = {
            "param_schema": parameters.schema([
                {"name": "statement_no", "label": "对账单号", "type": "string", "required": True},
                {"name": "api_token", "label": "令牌", "type": "string", "required": False},
                {"name": "amount", "label": "差额金额", "type": "number", "unit": "元", "required": True},
                {"name": "reason_code", "label": "原因分类", "type": "string", "options": ["shortage", "price_diff"], "required": False},
            ]),
            "input_bindings": {
                "statement_no": {"from": "scope", "key": "statement_no", "locked": True},
                "api_token": {"from": "const", "value": "sk-secret-value-1234567890"},
            },
        }

        def prepare(self, doc, proposal):
            allowed = {f["name"] for f in parameters.proposal_fields(self.spec)}
            if set(proposal) - allowed:
                raise ValueError("提案含未声明或已自动绑定的参数")
            merged = {"statement_no": doc["scope"]["statement_no"], **proposal}
            normalized = parameters.normalize(self.spec["param_schema"], merged)
            return {"summary": "对账调账预览", "after": normalized, "parameters": self.spec["param_schema"], "editable": list(allowed)}

        def execute(self, doc, prepared, request_id):
            executed_calls.append(request_id)
            return ActionResult("done", request_id, {"request": request_id, "external_id": "ADJ-001"})

        def reconcile(self, doc, request_id):
            return ActionResult("absent", request_id, {})

    class _AllBoundAction(_TypedAction):
        spec = {
            "param_schema": parameters.schema([
                {"name": "statement_no", "label": "对账单号", "type": "string", "required": True},
            ]),
            "input_bindings": {
                "statement_no": {"from": "scope", "key": "statement_no", "locked": True},
            },
        }

    pack_typed = BusinessPack(
        kind="typed_adjust",
        title="对账调账",
        slots=(SlotSpec("adjust", "提交调账", "提交调账申请", kind="action", expected_files=("receipt.json",)),),
        routes=(Route("default", "标准", ("adjust",)),),
        goals={"adjust": "调账完成"},
        actions={"adjust": _TypedAction()},
    )
    pack_bound = BusinessPack(
        kind="all_bound_adjust",
        title="全绑定调账",
        slots=(SlotSpec("adjust", "提交调账", "提交调账申请", kind="action", expected_files=("receipt.json",)),),
        routes=(Route("default", "标准", ("adjust",)),),
        goals={"adjust": "调账完成"},
        actions={"adjust": _AllBoundAction()},
    )
    svc = WorkService(tmp_path, Registry([pack_typed, pack_bound]))
    oid = svc.open(ACTOR, "typed_adjust", "调账", {"goal": "adjust", "statement_no": "DZ-3856"}, approved_goal="adjust")["order_id"]
    v = svc.read(ACTOR, "typed_adjust", oid)
    ap = step(v, "adjust")["action_params"]
    assert [f["name"] for f in ap["proposal_schema"]] == ["amount", "reason_code"]
    assert ap["proposal_schema"][0]["unit"] == "元"
    assert ap["proposal_schema"][1]["options"] == ["shortage", "price_diff"]
    assert ap["bound_preview"] == [{"name": "statement_no", "label": "对账单号", "value": "DZ-3856"},
                                    {"name": "api_token", "label": "令牌", "value": "sk-secret-value-1234567890"}]
    # Undeclared `{comment: ...}` fails cleanly with zero external writes
    with pytest.raises(ValueError, match="未声明"):
        svc.prepare_action(ACTOR, "typed_adjust", oid, "adjust", {"comment": "随意说明"})
    assert executed_calls == []
    # Valid structured proposal succeeds with zero external writes
    prev = svc.prepare_action(ACTOR, "typed_adjust", oid, "adjust", {"amount": 120.5, "reason_code": "shortage"})
    assert prev["prepared"]["after"]["amount"] == 120.5
    assert executed_calls == []

    # Empty proposal_schema accepts `{}` directly
    oid2 = svc.open(ACTOR, "all_bound_adjust", "全绑定", {"goal": "adjust", "statement_no": "DZ-9999"}, approved_goal="adjust")["order_id"]
    v2 = svc.read(ACTOR, "all_bound_adjust", oid2)
    ap2 = step(v2, "adjust")["action_params"]
    assert ap2["proposal_schema"] == []
    assert ap2["bound_preview"] == [{"name": "statement_no", "label": "对账单号", "value": "DZ-9999"}]
    prev2 = svc.prepare_action(ACTOR, "all_bound_adjust", oid2, "adjust", {})
    assert prev2["prepared"]["after"]["statement_no"] == "DZ-9999"
    assert executed_calls == []


def test_p0_2_manual_verification_separated_from_api_receipt(work):
    from pulla.executor.attention import focus
    from pulla.harness.adapter import agent_work_view
    from pulla.harness.prompts import work_context_block

    service, _ = work
    oid = open_order(service)
    ready_action(service, oid)
    dispatch(service, oid, pending=True)
    resolved = service.resolve_pending(
        ACTOR, KIND, oid, "writeback",
        outcome="confirmed_done",
        note="已在外部财务门户截图核实单号 WB-8801 已入账",
    )
    row = step(resolved, "writeback")
    ver = row["verification"]
    assert ver["source"] == "manual_verification"
    assert ver["has_api_receipt"] is False
    assert ver["verified_by"] == ACTOR
    assert ver["verified_at"]
    assert "WB-8801" in ver["note"]
    assert "外部系统尚未返回最终接口回执" in ver["statement"]

    # agent_work_view preserves verification verbatim
    ag = agent_work_view(resolved)
    assert step(ag, "writeback")["verification"]["has_api_receipt"] is False

    # attention.focus & work_context_block explicitly forbid claiming API confirmation
    att = focus(resolved)
    assert "人工核实登记" in att and "严禁表述为接口已确认" in att and "WB-8801" in att
    ctx = work_context_block(resolved)
    assert "人工核实登记" in ctx and "严禁表述为接口已确认" in ctx and ACTOR in ctx

    # Archive wrap-up and markdown export explicitly state manual verification without final API receipt
    final = adopt(service, ACTOR, service.capture(ACTOR, KIND, oid, "verified"))
    ctx_done = work_context_block(final)
    assert "涉及人工核实的结果必须明确交代核实人与核实依据，不得称接口已返回确认" in ctx_done
    exported = markdown(final)
    assert "人工核实登记（未收到外部接口终态回执）" in exported
    assert f"核实人：{ACTOR}" in exported
    assert "WB-8801" in exported

    # Legacy manual_resolution record without provenance maps to manual_verification
    store = service.store(KIND)
    with store.tx() as db:
        doc = store.load(db, ACTOR, oid)
        doc["slots"]["writeback"].pop("provenance", None)
        store.save(db, doc, "legacy_manual", {})
    legacy_view = service.read(ACTOR, KIND, oid)
    assert step(legacy_view, "writeback")["verification"]["source"] == "manual_verification"
    assert step(legacy_view, "writeback")["verification"]["has_api_receipt"] is False


def test_provider_conflict_is_preserved_without_guessing_owner(tmp_path):
    from pulla.executor.attention import focus
    from pulla.harness.adapter import agent_work_view
    from pulla.harness.prompts import work_context_block
    from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec

    calls = {"execute": 0, "reconcile": 0}

    class _ConflictAction:
        def prepare(self, doc, proposal):
            return {"summary": "发起补偿申请", **proposal}

        def execute(self, doc, prepared, request_id):
            calls["execute"] += 1
            if prepared.get("mode") == "fail409":
                return ActionResult(
                    "failed",
                    request_id,
                    {
                        "http_status": 409,
                        "conflict_reason": "该对账单已存在补偿申请",
                        "external_id": "BC-7E56A6C160",
                        "existing_operator": "同事A",
                    },
                )
            return ActionResult("pending", request_id)

        def reconcile(self, doc, request_id):
            calls["reconcile"] += 1
            if doc.get("scope", {}).get("with_operator"):
                return ActionResult(
                    "absent",
                    request_id,
                    {
                        "http_status": 409,
                        "external_id": "BC-7E56A6C160",
                        "existing_operator": "同事A",
                        "summary": "他人已提交同单号补偿申请",
                    },
                )
            return ActionResult(
                "absent",
                request_id,
                {"http_status": 409, "external_id": "BC-999999", "conflict_reason": "已存在重复记录"},
            )

    pack = BusinessPack(
        kind="comp_apply",
        title="补偿申请",
        slots=(SlotSpec("apply", "提交补偿申请", "向外部系统提交补偿申请", kind="action", expected_files=("receipt.json",)),),
        routes=(Route("default", "标准", ("apply",)),),
        goals={"apply": "提交完成"},
        actions={"apply": _ConflictAction()},
    )
    svc = WorkService(tmp_path, Registry([pack]))

    # Case 1: absent after reconcile with explicit existing colleague record
    oid = svc.open("chenyun", "comp_apply", "菱田 DZ-3856 补偿", {"goal": "apply", "with_operator": True}, approved_goal="apply")["order_id"]
    prev = svc.prepare_action("chenyun", "comp_apply", oid, "apply", {"amount": 500})
    pending = svc.submit_action("chenyun", "comp_apply", oid, "apply", token=prev["token"], user_confirmed=True)
    req_id = pending["frozen"]["request"]
    reconciled = svc.reconcile("chenyun", "comp_apply", oid, "apply")
    assert calls["execute"] == 1 and calls["reconcile"] == 1
    row = step(reconciled, "apply")
    assert not reconciled["frozen"] and not reconciled["goal_met"] and not row["files"]
    raw = row["receipts"][0]
    assert raw["request_id"] == req_id and raw["http_status"] is None
    assert raw["raw_body"] == {
        "http_status": 409, "external_id": "BC-7E56A6C160", "existing_operator": "同事A",
        "summary": "他人已提交同单号补偿申请",
    }
    assert "last_unapplied_action" not in row and "external_conflict" not in row
    assert raw["receipt_id"] in focus(reconciled)
    assert "BC-7E56A6C160" in work_context_block(agent_work_view(reconciled))
    changed = svc.prepare_action("chenyun", "comp_apply", oid, "apply", {"mode": "fail409", "amount": 600})
    second = svc.submit_action("chenyun", "comp_apply", oid, "apply", token=changed["token"], user_confirmed=True)
    assert len(second["steps"][0]["receipts"]) == 2 and not second["frozen"]
    assert second["receipt"]["raw_body"]["existing_operator"] == "同事A"



def test_read_only_refresh_preserves_original_preview_and_revision(work, monkeypatch):
    service, ticket = work
    oid = open_order(service)
    monkeypatch.setattr(ticket, "snapshot", lambda key: {"version": "v3", "status": "open"})
    ready_action(service, oid)
    store = service.store(KIND)
    initial = stored(service, oid)
    source = initial["slots"]["snapshot"]
    assert source["captured_at"] and source["recorded_revision"]
    preview = store.action_preview(initial, "writeback", {})
    assert preview["snapshot_metadata"]["captured_at"] == source["captured_at"]
    monkeypatch.setattr(ticket, "snapshot", lambda key: {"version": "v4", "status": "closed"})
    from pulla.harness.bindings import _work_tools
    refresh = next(t for t in _work_tools(service, ACTOR, KIND, oid) if t.name == "RefreshWorkSnapshot")
    fresh = refresh.handler({"step": "snapshot"})
    assert fresh["evidence"]["ticket"]["version"] == "v4"
    assert "snapshot_version" not in fresh and not fresh["original"].get("snapshot_version")
    assert fresh["original"]["captured_at"] == source["captured_at"]
    assert fresh["captured_at"] >= source["captured_at"] and not fresh["archived"]
    from types import SimpleNamespace
    from pulla.mcp_server.orders import handle_order
    from pulla.work.errors import Missing
    args = {"kind": KIND, "order_id": oid, "step": "snapshot"}
    ctx = SimpleNamespace(actor=ACTOR, access=service.access, work=service)
    current = handle_order(ctx, "refresh_snapshot", args)
    assert current["evidence"] == fresh["evidence"] and current["original"] == fresh["original"]
    ctx.actor = "not_the_owner"
    with pytest.raises(Missing):
        handle_order(ctx, "refresh_snapshot", args)
    assert stored(service, oid) == initial and ticket.calls == 0
    with pytest.raises(Conflict):
        store.refresh_snapshot(ACTOR, oid, "writeback")


@pytest.mark.parametrize("key", ["version", "revision", "executed_at", "snapshot_version", "external_id"])
def test_provider_metadata_does_not_set_receipt_metadata(work, monkeypatch, key):
    service, ticket = work
    oid = open_order(service)
    payload = {key: "business-value", "nested": {key: "other"}}
    monkeypatch.setattr(ticket, "snapshot", lambda _: payload)
    view = service.capture(ACTOR, KIND, oid, "snapshot")
    assert view["receipt"]["raw_body"]["ticket"] == payload
    assert not view["receipt"].get(key)
    after = adopt(service, ACTOR, view)
    assert step(after, "snapshot")["evidence"]["ticket"] == payload
    assert not step(after, "snapshot").get("snapshot_version")


def test_action_preview_parameter_sources_unit_and_token_stability(tmp_path, monkeypatch):
    from pulla.work.declaration import load_pack
    from pulla.work.sealed_runner import SealedHandler

    dispatched = []

    def fake_invoke(phase, payload, *, doc=None, credentials=None):
        dispatched.append((phase, dict(payload)))
        return {"status": "done", "request": payload["request"], "receipt_no": "R-001"}

    spec = {
        "driver": "http_declarative",
        "kind": "action",
        "sync_receipt": True,
        "connector_tool": "erp.post_rebate",
        "allowed_hosts": ["erp.example.com"],
        "test": {"execute": "https://erp.example.com/rebates"},
        "param_schema": [
            {"name": "customer", "label": "客户编码", "type": "string", "required": True},
            {"name": "sheet", "label": "底稿附件", "type": "file", "required": True},
            {"name": "currency", "label": "币种", "type": "string", "required": True},
            {"name": "amount_cents", "label": "返利金额", "type": "integer", "unit": "分", "required": True},
        ],
        "input_bindings": {
            "customer": {"from": "scope", "key": "customer_id"},
            "sheet": {"from": "slot_files", "slot": "draft", "filename": "rebate.csv"},
            "currency": {"from": "const", "value": "CNY"},
            "amount_cents": {"from": "proposal"},
        },
        "reads_slots": ["draft"],
    }
    handler = SealedHandler(spec, environment="test", secrets=None, mcp=None)
    monkeypatch.setattr(handler, "invoke", fake_invoke)
    decl = {
        "kind": "rebate_post",
        "title": "返利入账",
        "version": 1,
        "domain": "finance",
        "opening_fields": [{"name": "customer_id", "label": "客户编码", "type": "text", "required": True}],
        "slots": [
            {"id": "draft", "kind": "delivery", "label": "返利底稿", "description": "提交返利底稿", "expected_files": ["rebate.csv"]},
            {"id": "post", "kind": "action", "label": "发起入账", "description": "写入外部财务系统", "expected_files": ["receipt.json"]},
        ],
        "routes": [{"id": "full", "label": "入账", "steps": ["draft", "post"]}],
    }
    pack = replace(load_pack(decl, require_handlers=False), actions={"post": handler})
    svc = WorkService(tmp_path, Registry([pack]))

    oid = svc.open(ACTOR, "rebate_post", "12月返利入账", {"route": "full", "goal": "full", "customer_id": "C-100"}, approved_goal="full")["order_id"]
    svc.put(ACTOR, "rebate_post", oid, "draft", uploads={"rebate.csv": b"sku,cents\nS1,900\n"})
    prepared = svc.prepare_action(ACTOR, "rebate_post", oid, "post", {"amount_cents": 450})

    assert prepared["order_revision"] == prepared["revision"]
    sources = prepared["parameter_sources"]
    assert sources["customer"] == {"origin": "scope", "key": "customer_id"}
    assert sources["sheet"] == {
        "origin": "slot_files",
        "step": "draft",
        "step_label": "返利底稿",
        "filename": "rebate.csv",
    }
    assert sources["currency"] == {"origin": "const"}
    assert sources["amount_cents"] == {"origin": "proposal"}
    amount_field = next(f for f in prepared["prepared"]["parameters"] if f["name"] == "amount_cents")
    assert amount_field["unit"] == "分"

    # Token must remain strictly valid for submit_action despite display metadata enrichment.
    res = adopt(svc, ACTOR, svc.submit_action(ACTOR, "rebate_post", oid, "post", token=prepared["token"], user_confirmed=True))
    assert res["goal_met"] and len(dispatched) == 1 and dispatched[0][1]["amount_cents"] == 450

    # Slot-data binding and legacy previews without field_sources also work cleanly.
    store = svc.store("rebate_post")
    doc = store.read(ACTOR, oid)
    slot_data_preview = store.action_preview(
        doc,
        "post",
        {"after": {"total": 900}, "field_sources": {"total": {"origin": "slot_data", "step": "draft", "field": "total"}}},
    )
    assert slot_data_preview["parameter_sources"]["total"] == {
        "origin": "slot_data",
        "step": "draft",
        "step_label": "返利底稿",
        "field": "total",
    }
    legacy_preview = store.action_preview(doc, "post", {"after": {"total": 900}})
    assert "parameter_sources" not in legacy_preview and legacy_preview["order_revision"] == doc["revision"]


def test_any_file_contract_and_put_work_slot_file_validation(tmp_path):
    from pulla.work.declaration import load_pack
    from pulla.work.file_contract import (
        ANY_FILE,
        describe_files,
        missing_files,
        require_files,
        sample_names,
        valid_declaration,
    )

    assert valid_declaration(ANY_FILE)
    assert not valid_declaration("any_file|*.csv")
    assert not valid_declaration("*")
    assert require_files(["ANY_FILE"], "资料") == ("any_file",)
    assert describe_files([ANY_FILE]) == "任意 1 份真实原件"
    assert sample_names([ANY_FILE], "materials") == ["materials.md"]
    assert missing_files([ANY_FILE], []) == [ANY_FILE]
    assert missing_files([ANY_FILE], [{"filename": "summary.md", "generated_summary": True}]) == [ANY_FILE]
    assert missing_files([ANY_FILE], [{"filename": "PR261101-业务资料包.txt"}]) == []

    decl = {
        "kind": "any_material_check",
        "title": "资料接收",
        "version": 1,
        "domain": "general",
        "slots": [
            {"id": "materials", "kind": "delivery", "label": "业务资料", "description": "提交任意业务资料", "expected_files": [ANY_FILE]},
        ],
        "routes": [{"id": "full", "label": "交付", "steps": ["materials"]}],
    }
    svc = WorkService(tmp_path, Registry([load_pack(decl)]))
    oid = svc.open(ACTOR, "any_material_check", "接收资料", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]

    # Missing filename in files[] must produce a clear ValueError mentioning workspace_files (never KeyError).
    with pytest.raises(ValueError, match="workspace_files"):
        svc.put(ACTOR, "any_material_check", oid, "materials", files=[{"sha256": "abc"}])
    # Empty submission is still rejected.
    with pytest.raises(ValueError):
        svc.put(ACTOR, "any_material_check", oid, "materials", uploads={})
    # Any Chinese filename is accepted.
    svc.put(ACTOR, "any_material_check", oid, "materials", uploads={"PR261101-业务资料包.txt": b"payload"})
    view = svc.read(ACTOR, "any_material_check", oid)
    assert view["goal_met"] and view["steps"][0]["files"][0]["filename"] == "PR261101-业务资料包.txt"


def test_put_revision_guard_and_terminal_receipt_cannot_be_overwritten(tmp_path):
    from pulla.work.declaration import load_pack
    from pulla.work.pack import ActionResult

    class DelayedAction:
        def prepare(self, doc, proposal):
            return {"after": proposal, "summary": "提交"}

        def execute(self, doc, prepared, request):
            return ActionResult("pending", request)

        def reconcile(self, doc, request):
            return ActionResult("done", request, {"receipt": request})

    decl = {
        "kind": "rev_guard_test",
        "title": "修订与终态保护",
        "version": 1,
        "domain": "ops",
        "slots": [
            {"id": "draft", "kind": "delivery", "label": "底稿", "description": "提交底稿", "expected_files": ["a.md"]},
            {"id": "push", "kind": "action", "label": "外部写入", "description": "执行写入", "expected_files": ["receipt.json"]},
        ],
        "routes": [{"id": "full", "label": "执行", "steps": ["draft", "push"]}],
    }
    pack = replace(load_pack(decl, require_handlers=False), actions={"push": DelayedAction()})
    svc = WorkService(tmp_path, Registry([pack]))
    oid = svc.open(ACTOR, "rev_guard_test", "测试", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]

    # Stale revision on put is rejected with Conflict.
    v0 = svc.read(ACTOR, "rev_guard_test", oid)
    svc.put(ACTOR, "rev_guard_test", oid, "draft", uploads={"a.md": b"v1"}, revision=v0["revision"])
    with pytest.raises(Conflict, match="工单已更新"):
        svc.put(ACTOR, "rev_guard_test", oid, "draft", uploads={"a.md": b"v2"}, revision=v0["revision"])

    prep = svc.prepare_action(ACTOR, "rev_guard_test", oid, "push", {"x": 1})
    frozen = svc.submit_action(ACTOR, "rev_guard_test", oid, "push", token=prep["token"], user_confirmed=True)
    req_id = frozen["frozen"]["request"]
    frozen_rev = frozen["revision"]

    # Stale revision or wrong request_id on resolve_pending is rejected.
    with pytest.raises(Conflict):
        svc.resolve_pending(ACTOR, "rev_guard_test", oid, "push", outcome="confirmed_done", note="核实", request_id=req_id, revision=frozen_rev - 1)
    with pytest.raises(Conflict):
        svc.resolve_pending(ACTOR, "rev_guard_test", oid, "push", outcome="confirmed_done", note="核实", request_id="wrong-req", revision=frozen_rev)

    # Close step to move pending into unresolved_receipts, reconcile to terminal done, then try to overwrite.
    svc.close_step(ACTOR, "rev_guard_test", oid, "push", "先收尾")
    reconciled = svc.reconcile(ACTOR, "rev_guard_test", oid, "push", request_id=req_id)
    assert reconciled["unresolved_receipts"][0]["status"] == "received"
    with pytest.raises(Conflict, match="不能覆盖原记录"):
        svc.resolve_pending(
            ACTOR, "rev_guard_test", oid, "push",
            outcome="confirmed_not_applied", note="试图覆盖", request_id=req_id, revision=reconciled["revision"],
        )
    after = svc.read(ACTOR, "rev_guard_test", oid)
    assert after["unresolved_receipts"][0]["status"] == "received"


def test_prod_retarget_invalidates_preview_and_default_source_is_accurate(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from pulla.work.declaration import load_pack
    from pulla.work.sealed_runner import SealedHandler

    base_holder = {"url": "https://prod-a.example.com"}

    def fake_invoke(phase, payload, *, doc=None, credentials=None):
        return {"status": "done", "request": payload["request"]}

    spec = {
        "driver": "http_declarative",
        "kind": "action",
        "sync_receipt": True,
        "connector_tool": "erp.pay",
        "relative_endpoint": "pay",
        "allowed_hosts": ["prod-a.example.com", "prod-b.example.com"],
        "test": {"execute": "https://prod-a.example.com/pay"},
        "prod": {"execute": "https://prod-a.example.com/pay"},
        "param_schema": [
            {"name": "amount", "label": "金额", "type": "integer", "required": True},
            {"name": "currency", "label": "币种", "type": "string", "required": False, "default": "CNY"},
        ],
        "input_bindings": {
            "amount": {"from": "proposal"},
            "currency": {"from": "proposal"},
        },
    }
    handler = SealedHandler(spec, environment="prod", secrets=None, mcp=None)
    handler.production_base = lambda _ref: base_holder["url"]
    monkeypatch.setattr(handler, "invoke", fake_invoke)

    decl = {
        "kind": "retarget_pay",
        "title": "打款",
        "version": 1,
        "domain": "finance",
        "slots": [
            {"id": "pay", "kind": "action", "label": "发起打款", "description": "写入付款接口", "expected_files": ["receipt.json"]},
        ],
        "routes": [{"id": "full", "label": "打款", "steps": ["pay"]}],
    }
    pack = replace(load_pack(decl, require_handlers=False), actions={"pay": handler})
    svc = WorkService(tmp_path, Registry([pack]))
    oid = svc.open(ACTOR, "retarget_pay", "付款", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]

    # Optional field omitted -> parameter_sources must mark origin="default" (not proposal).
    prep = svc.prepare_action(ACTOR, "retarget_pay", oid, "pay", {"amount": 100})
    assert prep["parameter_sources"]["amount"] == {"origin": "proposal"}
    assert prep["parameter_sources"]["currency"] == {"origin": "default"}

    # Admin changes production base URL -> old preview token must fail for both manual and full_auto dispatch.
    base_holder["url"] = "https://prod-b.example.com"
    with pytest.raises(Conflict, match="目标系统配置已变更"):
        svc.submit_action(ACTOR, "retarget_pay", oid, "pay", token=prep["token"], user_confirmed=True)
    with pytest.raises(Conflict, match="目标系统配置已变更"):
        svc.submit_action(ACTOR, "retarget_pay", oid, "pay", token=prep["token"], authorize_dispatch=lambda: nullcontext(True))

    # Re-preparing against the new base URL produces a fresh valid token.
    fresh = svc.prepare_action(ACTOR, "retarget_pay", oid, "pay", {"amount": 100})
    assert fresh["token"] != prep["token"]
    done = adopt(svc, ACTOR, svc.submit_action(ACTOR, "retarget_pay", oid, "pay", token=fresh["token"], user_confirmed=True))
    assert done["goal_met"]


def test_slow_capture_runs_outside_write_tx_without_blocking_concurrent_reads(tmp_path):
    import threading
    from pulla.work.declaration import load_pack

    entered = threading.Event()
    release = threading.Event()

    class SlowCapture:
        def capture(self, doc):
            entered.set()
            assert release.wait(timeout=5)
            return {"status": "ok", "version": "v1"}

    decl = {
        "kind": "slow_cap_test",
        "title": "慢读取测试",
        "version": 1,
        "domain": "ops",
        "slots": [
            {"id": "snap", "kind": "capture", "label": "外部读取", "description": "拉取快照", "expected_files": ["snapshot.json"]},
        ],
        "routes": [{"id": "full", "label": "完成", "steps": ["snap"]}],
    }
    pack = replace(load_pack(decl, require_handlers=False), captures={"snap": SlowCapture()})
    svc = WorkService(tmp_path, Registry([pack]))
    oid1 = svc.open(ACTOR, "slow_cap_test", "单1", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]
    oid2 = svc.open(ACTOR, "slow_cap_test", "单2", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]

    errors = []

    def run_cap():
        try:
            adopt(svc, ACTOR, svc.capture(ACTOR, "slow_cap_test", oid1, "snap"))
        except Exception as exc:
            errors.append(exc)

    t = threading.Thread(target=run_cap)
    t.start()
    assert entered.wait(timeout=5)
    # While slow capture is in flight, concurrent read & rename on same template must not block!
    renamed = svc.rename(ACTOR, "slow_cap_test", oid2, "并发改标题成功")
    assert renamed["subject"] == "并发改标题成功"
    release.set()
    t.join(timeout=5)
    assert not errors
    assert svc.read(ACTOR, "slow_cap_test", oid1)["goal_met"]
