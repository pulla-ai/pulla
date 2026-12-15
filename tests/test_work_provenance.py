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
    assert row["provenance"] == provenance
    assert not row["is_fallback"]
    assert row["files"]
    assert service.get_artifact(ACTOR, KIND, oid, row["files"][0]["sha256"])
    assert result["unresolved_receipts"][0]["provenance"] == provenance
    assert "unresolved" not in result["outcome"]["flags"]
    assert "early_close" in result["outcome"]["flags"]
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
    assert step(final, "verified")["evidence"]["verified"] is False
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
    assert summary == "已执行「写回」"


def test_unrelated_capture_cannot_certify_an_executed_action():
    write = {"state": "done", "kind": "action", "label": "写回", "provenance": "system_issued",
             "evidence": {"request": "r1"}}
    for proof in ({"verified": True}, {"verified": True, "verified_request": "r2"}):
        read = {"state": "done", "kind": "capture", "provenance": "system_issued", "evidence": proof}
        assert result_summary([write, read]) == "已执行「写回」"


def test_receipt_must_match_request_and_ticket_before_reconcile_and_verification(work):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    dispatch(service, oid, pending=True)
    request, = ticket.writes
    original = ticket.writes[request]
    ticket.writes[request] = dict(original, request="other")
    pending = service.reconcile(ACTOR, KIND, oid, "writeback")
    assert pending["status"] == "pending" and pending["frozen"]["reconciled_at"]
    written = "2026-12-12T22:13:06Z"
    ticket.writes[request] = {"status": "done", "request": request, "received": {"id": 123, "executed_at": written}}
    reconciled = service.reconcile(ACTOR, KIND, oid, "writeback")
    receipt = step(reconciled, "writeback")
    assert receipt["executed_at"] == written and receipt["reconciled_at"] != written
    assert ticket.calls == 1
    with pytest.raises(Conflict, match="未读到对应单据"):
        service.capture(ACTOR, KIND, oid, "verified")
    ticket.writes[request] = dict(original, ticket=dict(original["ticket"], key="INC-2"))
    with pytest.raises(Conflict, match="原请求匹配"):
        service.capture(ACTOR, KIND, oid, "verified")
    ticket.writes[request] = original
    final = service.capture(ACTOR, KIND, oid, "verified")
    assert step(final, "verified")["evidence"]["verified_request"] == request
    assert ticket.calls == 1


def test_readback_checks_the_actual_field_change(work):
    service, ticket = work
    oid = open_order(service)
    ready_action(service, oid)
    preview = service.prepare_action(ACTOR, KIND, oid, "writeback", {"fields": {"priority": "high"}})
    service.submit_action(ACTOR, KIND, oid, "writeback", token=preview["token"], user_confirmed=True)
    receipt, = ticket.writes.values()
    receipt["ticket"]["priority"] = "normal"
    with pytest.raises(Conflict, match="字段读回不符"):
        service.capture(ACTOR, KIND, oid, "verified")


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
                "statement_no": {"from": "scope", "key": "statement_no"},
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
                "statement_no": {"from": "scope", "key": "statement_no"},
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
    # bound_preview exposes statement_no and NEVER leaks api_token
    assert ap["bound_preview"] == [{"name": "statement_no", "label": "对账单号", "value": "DZ-3856"}]
    assert all("token" not in b["name"] and "sk-" not in str(b["value"]) for b in ap["bound_preview"])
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
    final = service.capture(ACTOR, KIND, oid, "verified")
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


def test_p0_3_absent_and_conflict_separate_self_request_from_colleague_record(tmp_path):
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
            return ActionResult("pending", request_id, {})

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
    assert row["state"] == "todo"
    ua = row["last_unapplied_action"]
    assert ua["request_id"] == req_id
    assert ua["requested_by"] == "chenyun"
    assert ua["status"] == "absent"
    assert ua["applied_by_self"] is False
    assert ua["external_conflict"]["external_id"] == "BC-7E56A6C160"
    assert ua["external_conflict"]["operator"] == "同事A"
    assert "标识不同，请核对归属" in ua["statement"]
    assert "不重发" in ua["statement"]

    # Exposed to agent view, attention, and prompts with explicit anti-misattribution rule
    assert step(agent_work_view(reconciled), "apply")["last_unapplied_action"]["applied_by_self"] is False
    assert "严禁将他人或已有单据归到本人名下" in focus(reconciled)
    assert "严禁将他人或已有单据归到本人名下" in work_context_block(reconciled)

    # Case 2: absent WITHOUT operator field -> never guesses ownership
    oid2 = svc.open("chenyun", "comp_apply", "无经办人冲突", {"goal": "apply", "with_operator": False}, approved_goal="apply")["order_id"]
    prev2 = svc.prepare_action("chenyun", "comp_apply", oid2, "apply", {"amount": 500})
    svc.submit_action("chenyun", "comp_apply", oid2, "apply", token=prev2["token"], user_confirmed=True)
    rec2 = svc.reconcile("chenyun", "comp_apply", oid2, "apply")
    ua2 = step(rec2, "apply")["last_unapplied_action"]
    assert ua2["applied_by_self"] is False
    assert ua2["external_conflict"]["operator"] is None
    assert "归属待核对" in ua2["statement"]

    # Case 3: direct 409 failed -> records last_unapplied_action cleanly without auto-retry
    oid3 = svc.open("chenyun", "comp_apply", "直接409", {"goal": "apply"}, approved_goal="apply")["order_id"]
    prev3 = svc.prepare_action("chenyun", "comp_apply", oid3, "apply", {"mode": "fail409"})
    res3 = svc.submit_action("chenyun", "comp_apply", oid3, "apply", token=prev3["token"], user_confirmed=True)
    ua3 = step(res3, "apply")["last_unapplied_action"]
    assert ua3["status"] == "failed"
    assert ua3["applied_by_self"] is False
    assert ua3["external_conflict"]["external_id"] == "BC-7E56A6C160"
    assert ua3["external_conflict"]["operator"] == "同事A"
    assert calls["execute"] == 3


@pytest.mark.parametrize("receipt", [
    {"http_status": 422, "message": "金额必须为正，申请未创建"},
    {"http_status": 409, "conflict_reason": "版本已过期，当前无申请"},
    {"rejection": {"code": "VERSION_CONFLICT", "message": "请刷新版本"}},
    {"http_status": 409, "received": {"order_no": "SRC", "owner": "alice"}, "detail": "版本不符"},
    {"status_code": 400, "ticket_id": "INC-1", "operator": "alice", "message": "参数不完整"},
])
def test_rejection_is_not_proof_of_an_existing_application(receipt):
    from pulla.work.view import _last_unapplied_action, extract_external_conflict

    assert extract_external_conflict(receipt) is None
    history = [{"step": "apply", "failed": "req", "result": receipt,
                "external_conflict": {"external_id": "SRC", "summary": "错误的旧缓存"}}]
    ua = _last_unapplied_action({"history": history}, "apply")
    assert ua["external_conflict"] is None
    assert ua["rejection_reason"] in ua["statement"]
    assert "已有记录" not in ua["statement"]


@pytest.mark.parametrize("actor,expected", [
    ("chenyun", "与本次提交人标识相同"), ("陈云", "标识不同，请核对归属"), ("", "归属待核对"),
])
def test_existing_operator_does_not_prove_someone_else_submitted(actor, expected):
    from pulla.work.view import _last_unapplied_action

    receipt = {"existing_operator": "chenyun", "external_id": "OLD-1", "operator": "echo"}
    history = [{"step": "apply", "absent": "req", "requested_by": actor, "result": receipt}]
    ua = _last_unapplied_action({"history": history}, "apply")
    assert ua["external_conflict"]["operator"] == "chenyun"
    assert ua["applied_by_self"] is False
    assert expected in ua["statement"] and "非本人提交" not in ua["statement"]


def test_nested_existing_record_is_not_merged_with_input_owner():
    from pulla.work.view import extract_external_conflict

    data = extract_external_conflict({"operator": "alice", "existing_record": {"id": "old"}})
    assert data["external_id"] == "old" and data["operator"] is None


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
    assert fresh["snapshot_version"] == "v4" and fresh["original"]["snapshot_version"] == "v3"
    assert fresh["original"]["captured_at"] == source["captured_at"]
    assert fresh["captured_at"] >= source["captured_at"] and not fresh["archived"]
    assert stored(service, oid) == initial and ticket.calls == 0
    with pytest.raises(Conflict):
        store.refresh_snapshot(ACTOR, oid, "writeback")


def test_explicit_external_execution_time_does_not_use_query_timestamp():
    from pulla.work.store import Store
    times = Store._receipt_times({"revision": 3}, {"response": {"executed_at": "2026-12-12T22:13:06Z"}},
                                 {"sent_at": "2026-12-12T22:13:01Z"}, "2026-12-12T22:13:52Z")
    assert times["executed_at"].endswith("06Z") and times["reconciled_at"].endswith("52Z")


def test_historical_original_preserves_bytes_and_shows_replacement(work):
    service, _ = work
    oid = open_order(service)
    ready_action(service, oid)
    old = service.read(ACTOR, KIND, oid)
    original = step(old, "report")
    sha = original["files"][0]["sha256"]
    service.put(ACTOR, KIND, oid, "report", uploads={"report.md": b"new report"})
    historical = service.read(ACTOR, KIND, oid, revision=old["revision"])
    shown = step(historical, "report")
    assert shown["later_status"] == "replaced"
    assert shown["recorded_at"] == original["recorded_at"]
    page = service.read_artifact_text(ACTOR, KIND, oid, sha, revision=old["revision"])
    assert page["text"] == "report" and page["current_revision"] > page["revision"]
    assert page["sources"][0]["later_status"] == "replaced"
    assert "later_status" not in stored(service, oid)["slots"]["report"]


def test_snapshot_version_reads_nested_revision_without_confusing_top_level():
    from pulla.work.view import snapshot_version

    assert snapshot_version({"ticket": {"id": "AU-671", "revision": 1}}) == "1"
    assert snapshot_version({"revision": 5}) is None
    assert snapshot_version({"revision": 5, "ticket": {"id": "AU-671", "revision": 2}}) == "2"
    assert snapshot_version({"version": "v4", "ticket": {"revision": 1}}) == "v4"
    assert snapshot_version({"record": {"snapshot_version": "s-9", "revision": 3}}) == "s-9"
