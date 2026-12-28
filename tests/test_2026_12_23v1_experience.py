"""Acceptance tests for 2026-12-23v1 user experience improvements:

1. Surfacing sealed work-order capabilities in chat catalogue & discovery search.
2. Single-step batch approval (step_auto / "确认本步全部执行") + fail-closed revocation boundaries.
3. A2UI interactive form/question free-text takeover & "不用表单，我自己说" clean dismiss.
4. Opening-field scope bindings overridable by default (unless locked: true or const).
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from pulla.harness import bindings as harness_bindings
from pulla.harness.chat import ChatHandler
from pulla.harness.prompts import format_catalogue, work_context_block
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import parameters
from pulla.work.pack import ActionResult, BoundCapability, BusinessPack, Route, SlotSpec
from pulla.work.registry import Registry
from pulla.work.sealed_runner import SealedHandler
from pulla.work.service import WorkService


def _make_client(tmp_path):
    app = create_app(tmp_path / "data", access=Access(frozenset({"admin"})), include_issue_triage=False, environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    return app, client


# ---------------------------------------------------------------------------
# 1. Surface sealed work-order capabilities in catalogue & search
# ---------------------------------------------------------------------------


def test_catalogue_surfaces_sealed_capabilities_and_matches_system_or_action_queries(tmp_path):
    class _DummyAction:
        def __init__(self, connector_tool: str):
            self.spec = {
                "driver": "http_declarative",
                "kind": "action",
                "connector_tool": connector_tool,
                "param_schema": [],
                "input_bindings": {},
            }

        def prepare(self, doc, proposal):
            return {"summary": "ok", "after": {}}

        def execute(self, doc, prepared, request_id):
            return ActionResult("done", request_id, {"request": request_id})

        def reconcile(self, doc, request_id):
            return ActionResult("absent", request_id, {})

    caps = (
        BoundCapability("srm.supplier_create", "action", title="创建供应商", connector_tool="srm.supplier_create"),
        BoundCapability("srm.sku_upsert", "action", title="新建或更新 SKU", connector_tool="srm.sku_upsert"),
        BoundCapability("srm.inquiry_create", "action", title="创建询价单", connector_tool="srm.inquiry_create"),
    )
    pack = BusinessPack(
        kind="srm_onboard",
        title="SRM 供应商入驻与询价建档",
        domain="supply",
        trigger_hint="新供应商入驻、建档、录 SKU 及发起询价",
        slots=(
            SlotSpec(
                "register",
                "录入 SRM 系统",
                "在 SRM 建档供应商、SKU 并创建询价单",
                kind="action",
                expected_files=("receipt.json",),
                capabilities=caps,
            ),
        ),
        routes=(Route("default", "标准入驻", ("register",)),),
        goals={"default": "完成 SRM 建档"},
        actions={
            "register": _DummyAction("srm.supplier_create"),
            "srm.supplier_create": _DummyAction("srm.supplier_create"),
            "srm.sku_upsert": _DummyAction("srm.sku_upsert"),
            "srm.inquiry_create": _DummyAction("srm.inquiry_create"),
        },
    )
    svc = WorkService(tmp_path / "work", Registry([pack]))
    labels = {"srm": "SRM 供应商协同"}

    items = svc.catalogue(labels, actor="alice", summary=True)
    assert len(items) == 1
    entry = items[0]
    assert entry["connector_names"] == ["SRM 供应商协同"]
    assert set(entry["sealed_capabilities"]) == {"创建供应商", "新建或更新 SKU", "创建询价单"}

    rendered = format_catalogue(items)
    assert "封印外部能力" in rendered
    assert "SRM 供应商协同" in rendered
    assert "创建询价单" in rendered

    # Query by action word ("询价") and system word ("SRM") both match
    page_action = svc.catalogue_page(labels, actor="alice", query="询价", summary=True)
    assert [t["kind"] for t in page_action["templates"]] == ["srm_onboard"]

    page_system = svc.catalogue_page(labels, actor="alice", query="SRM", summary=True)
    assert [t["kind"] for t in page_system["templates"]] == ["srm_onboard"]


# ---------------------------------------------------------------------------
# 2. Single-step batch approval (step_auto) + fail-closed revocation boundaries
# ---------------------------------------------------------------------------


class _BatchActionHandler:
    spec = {
        "param_schema": parameters.schema([
            {"name": "sku_code", "label": "SKU 编码", "type": "string", "required": True},
        ]),
        "input_bindings": {},
    }

    def __init__(self):
        self.calls: list[dict] = []
        self.next_pending = False
        self.fp = "fp-v1"

    def dispatch_fingerprint(self, doc, prepared):
        return self.fp

    def prepare(self, doc, proposal):
        norm = parameters.normalize(self.spec["param_schema"], proposal)
        return {
            "summary": f"创建 SKU {norm['sku_code']}",
            "after": norm,
            "parameters": self.spec["param_schema"],
            "editable": ["sku_code"],
        }

    def execute(self, doc, prepared, request_id):
        self.calls.append({"request_id": request_id, "sku": prepared["after"]["sku_code"]})
        if self.next_pending:
            self.next_pending = False
            return ActionResult("pending", request_id)
        return ActionResult("done", request_id, {"request": request_id, "sku": prepared["after"]["sku_code"]})

    def reconcile(self, doc, request_id):
        return ActionResult("absent", request_id, {})


def _make_two_step_action_service(tmp_path):
    h1 = _BatchActionHandler()
    h2 = _BatchActionHandler()
    pack = BusinessPack(
        kind="srm_batch",
        title="批量录 SKU 与发询价",
        slots=(
            SlotSpec("sku_step", "录入 SKU", "批量录入多个 SKU", kind="action", expected_files=("receipt.json",)),
            SlotSpec("inquiry_step", "发送询价", "发送正式询价单", kind="action", expected_files=("receipt.json",)),
        ),
        routes=(Route("default", "标准", ("sku_step", "inquiry_step")),),
        goals={"default": "全部完成"},
        actions={"sku_step": h1, "inquiry_step": h2},
    )
    svc = WorkService(tmp_path / "work", Registry([pack]))
    return svc, h1, h2


def _call_tool(tools: list, name: str, args: dict) -> dict:
    tool = next(t for t in tools if t.name == name)
    return tool.handler(args)


def test_step_auto_batch_approval_and_fail_closed_boundaries(tmp_path):
    svc, h1, h2 = _make_two_step_action_service(tmp_path)
    actor = "alice"
    oid = svc.open(actor, "srm_batch", "批量录 3 个 SKU", {"goal": "default"}, approved_goal="default")["order_id"]

    # Build real _work_tools with authorize_dispatch=None (ordinary default mode!)
    tools = harness_bindings._work_tools(
        svc,
        actor,
        "srm_batch",
        oid,
        authorize_dispatch=None,
    )

    # 1st PrepareWorkAction -> preview card (NOT executed yet)
    p1 = _call_tool(tools, "PrepareWorkAction", {"step": "sku_step", "proposal": {"sku_code": "SKU-001"}, "keep_open": True})
    assert p1.get("token")
    assert len(h1.calls) == 0

    # User clicks "确认本步全部执行" -> submit_action(user_confirmed=True, auto_step=True)
    v1 = svc.submit_action(actor, "srm_batch", oid, "sku_step", token=p1["token"], user_confirmed=True, auto_step=True)
    assert len(h1.calls) == 1
    step1 = next(s for s in v1["steps"] if s["id"] == "sku_step")
    assert not step1["step_open"] and step1["state"] == "todo"
    assert step1["step_auto_active"] is True
    assert step1["step_auto_by"] == actor
    assert step1["receipts"][0]["confirmation_mode"] == "manual"
    assert "本步骤已获单步批量授权" in work_context_block(v1)

    # 2nd & 3rd PrepareWorkAction in default mode -> auto-dispatched immediately as step_authorized!
    p2 = _call_tool(tools, "PrepareWorkAction", {"step": "sku_step", "proposal": {"sku_code": "SKU-002"}})
    assert "token" not in p2
    assert len(h1.calls) == 2

    p3 = _call_tool(tools, "PrepareWorkAction", {"step": "sku_step", "proposal": {"sku_code": "SKU-003"}})
    assert "token" not in p3
    assert len(h1.calls) == 3

    v3 = svc.read(actor, "srm_batch", oid)
    step1_after = next(s for s in v3["steps"] if s["id"] == "sku_step")
    assert [ex["confirmation_mode"] for ex in step1_after["receipts"]] == [
        "manual",
        "step_authorized",
        "step_authorized",
    ]

    # CompleteWorkStep -> clears step_auto; step 2 MUST require manual preview (zero cross-step bleed!)
    _call_tool(tools, "CompleteWorkStep", {"step": "sku_step", "receipt_ids": [r["receipt_id"] for r in step1_after["receipts"]]})
    assert svc.is_step_auto(actor, "srm_batch", oid, "sku_step") is False
    assert svc.is_step_auto(actor, "srm_batch", oid, "inquiry_step") is False

    p_next = _call_tool(tools, "PrepareWorkAction", {"step": "inquiry_step", "proposal": {"sku_code": "INQ-001"}})
    assert p_next.get("token")
    assert len(h2.calls) == 0


def test_step_auto_clears_on_revoke_redo_and_pending(tmp_path):
    svc, h1, _ = _make_two_step_action_service(tmp_path)
    actor = "alice"
    oid = svc.open(actor, "srm_batch", "失效边界测试", {"goal": "default"}, approved_goal="default")["order_id"]
    tools = harness_bindings._work_tools(svc, actor, "srm_batch", oid, authorize_dispatch=None)

    # Enable step_auto then revoke explicitly
    p1 = svc.prepare_action(actor, "srm_batch", oid, "sku_step", {"sku_code": "A-1"}, keep_open=True)
    svc.submit_action(actor, "srm_batch", oid, "sku_step", token=p1["token"], user_confirmed=True, auto_step=True)
    assert svc.is_step_auto(actor, "srm_batch", oid, "sku_step") is True

    v_rev = svc.revoke_step_auto(actor, "srm_batch", oid, "sku_step")
    assert svc.is_step_auto(actor, "srm_batch", oid, "sku_step") is False
    assert next(s for s in v_rev["steps"] if s["id"] == "sku_step")["step_auto_active"] is False

    # After revoke, PrepareWorkAction must fall back to manual preview card
    p2 = _call_tool(tools, "PrepareWorkAction", {"step": "sku_step", "proposal": {"sku_code": "A-2"}, "keep_open": True})
    assert "auto_dispatched" not in p2 and p2.get("token")

    # Re-enable step_auto, then trigger pending (unknown receipt) -> must clear step_auto and freeze!
    svc.submit_action(actor, "srm_batch", oid, "sku_step", token=p2["token"], user_confirmed=True, auto_step=True)
    assert svc.is_step_auto(actor, "srm_batch", oid, "sku_step") is True
    h1.next_pending = True
    p_pending = _call_tool(tools, "PrepareWorkAction", {"step": "sku_step", "proposal": {"sku_code": "A-3"}})
    assert isinstance(p_pending.get("frozen"), dict) and p_pending["frozen"]["step"] == "sku_step"
    assert p_pending["frozen"]["confirmation_mode"] == "step_authorized"
    assert svc.is_step_auto(actor, "srm_batch", oid, "sku_step") is False

    # Reconcile pending (absent) -> unfreezes; re-enable then test redo clears step_auto
    svc.reconcile(actor, "srm_batch", oid, "sku_step")
    # Fresh order to test dispatch_fingerprint change & repeated_action conflict persist step_auto revocation
    oid2 = svc.open(actor, "srm_batch", "指纹与重复冲突撤销测试", {"goal": "default"}, approved_goal="default")["order_id"]
    p_r = svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-1"}, keep_open=True)
    svc.submit_action(actor, "srm_batch", oid2, "sku_step", token=p_r["token"], user_confirmed=True, auto_step=True)
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is True

    # 1. dispatch_fingerprint changes between prepare and submit -> Conflict AND step_auto is persisted as False!
    p_fp = svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-2"}, keep_open=True)
    h1.fp = "fp-v2"
    with pytest.raises(Exception, match="配置已变更"):
        svc.submit_action(actor, "srm_batch", oid2, "sku_step", token=p_fp["token"], step_auto_authorized=True)
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is False

    # 2a. Re-enable step_auto, then trigger repeated_action_conflict in prepare_action -> Conflict AND step_auto is persisted as False!
    p_r2 = svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-2"}, keep_open=True)
    svc.submit_action(actor, "srm_batch", oid2, "sku_step", token=p_r2["token"], user_confirmed=True, auto_step=True)
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is True
    with pytest.raises(Exception, match="重复|执行"):
        svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-2"}, keep_open=True)
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is False

    # 2b. Re-enable step_auto, then trigger repeated_action_conflict inside _dispatch -> Conflict AND step_auto is persisted as False!
    p_r3 = svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-3"}, keep_open=True)
    svc.submit_action(actor, "srm_batch", oid2, "sku_step", token=p_r3["token"], user_confirmed=True, auto_step=True)
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is True
    p_r4 = svc.prepare_action(actor, "srm_batch", oid2, "sku_step", {"sku_code": "R-4"}, keep_open=True)
    store = svc.store("srm_batch")
    orig_check = store.check_repeated_action
    try:
        from pulla.work.errors import Conflict as WorkConflict

        def _force_repeat(*_a, **_kw):
            raise WorkConflict("相同参数的外部操作已在本单执行过")

        store.check_repeated_action = _force_repeat
        with pytest.raises(WorkConflict, match="执行过"):
            svc.submit_action(actor, "srm_batch", oid2, "sku_step", token=p_r4["token"], step_auto_authorized=True)
    finally:
        store.check_repeated_action = orig_check
    assert svc.is_step_auto(actor, "srm_batch", oid2, "sku_step") is False


# ---------------------------------------------------------------------------
# 3. A2UI interactive form/question free-text takeover & prefer_free_text
# ---------------------------------------------------------------------------


def test_a2ui_free_text_takeover_and_prefer_free_text_dismiss(tmp_path):
    app, client = _make_client(tmp_path)
    sessions = app.state.harness.sessions
    created = client.post("/api/sessions", json={}).json()
    sid = created["id"]
    turn_id = "turn-a2ui-1"
    sessions.store.record_turn("admin", sid, turn_id, "running", user_text="我要给供应商建档")

    def _register_pending_form(rid: str) -> threading.Event:
        ev = threading.Event()
        with sessions._lock:
            sessions._permission_events[rid] = ev
            sessions._permission_meta[rid] = {
                "request_id": rid,
                "session_id": sid,
                "turn_id": turn_id,
                "kind": "form",
                "tool": "RequestUserInteraction",
                "title": "补充供应商信息",
                "fields": [{"name": "company", "label": "公司全称", "type": "text", "required": True}],
            }
        return ev

    # Part A: free_text takeover unblocks pending form, stores free_text payload, and persists user message
    ev1 = _register_pending_form("req-form-free")
    free_reply = "公司全称：昆山童悦婴童用品有限公司，税号 91320583MA12345678，联系人张三"
    resp = client.post(
        f"/api/sessions/{sid}/permissions",
        json={"request_id": "req-form-free", "decision": "allow", "free_text": free_reply},
    )
    assert resp.status_code == 200, resp.text
    assert ev1.is_set()
    assert sessions._permission_answers.get("req-form-free") == {"_mode": "free_text", "free_text": free_reply}

    # Verify RequestUserInteraction tool handler returns mode="free_text" + verbatim text
    chat_handler = ChatHandler(workspace=SimpleNamespace(), skills=None, actor="admin")
    parsed = chat_handler.handle("RequestUserInteraction", {"title": "补充供应商信息", "_submitted_free_text": free_reply})
    assert parsed["submitted"] is True
    assert parsed["mode"] == "free_text"
    assert parsed["free_text"] == free_reply

    # Verify user message was persisted to transcript with interaction_request_id + interaction_free_text event
    detail = sessions.get("admin", sid)
    user_msgs = [m for m in detail["messages"] if m["role"] == "user" and m["body"].get("interaction_request_id") == "req-form-free"]
    assert len(user_msgs) == 1
    assert user_msgs[0]["body"]["text"] == free_reply
    events = sessions.turn_events("admin", sid, turn_id)["events"]
    assert any(e["type"] == "interaction_free_text" and e["data"]["request_id"] == "req-form-free" for e in events)

    # Part B: "不用表单，我自己说" (decision="deny", reason="prefer_free_text")
    ev2 = _register_pending_form("req-form-dismiss")
    resp2 = client.post(
        f"/api/sessions/{sid}/permissions",
        json={"request_id": "req-form-dismiss", "decision": "deny", "reason": "prefer_free_text"},
    )
    assert resp2.status_code == 200, resp2.text
    assert ev2.is_set()
    assert sessions._permission_answers.get("req-form-dismiss") == {"_mode": "prefer_free_text"}


# ---------------------------------------------------------------------------
# 4. Opening-field scope bindings overridable by default & locked protection
# ---------------------------------------------------------------------------


def test_scope_binding_overridable_by_default_and_locked_protection(tmp_path):
    spec = {
        "driver": "http_declarative",
        "kind": "action",
        "allowed_hosts": ["api.example.com"],
        "test": {"execute": "https://api.example.com/suppliers"},
        "sync_receipt": True,
        "param_schema": parameters.schema([
            {"name": "name", "label": "供应商全称", "type": "string", "required": True},
            {"name": "locked_code", "label": "锁定编码", "type": "string", "required": True},
            {"name": "channel", "label": "来源渠道", "type": "string", "required": True},
            {"name": "contact", "label": "联系人", "type": "string", "required": False},
        ]),
        "input_bindings": {
            # Default: locked is NOT set -> overridable prefill!
            "name": {"from": "scope", "key": "supplier_name"},
            # Explicit locked: True -> must reject override!
            "locked_code": {"from": "scope", "key": "vendor_code", "locked": True},
            # Const -> must reject override!
            "channel": {"from": "const", "value": "srm_portal"},
        },
    }
    handler = SealedHandler(spec, environment="test", secrets=SimpleNamespace(get_optional=lambda *a, **k: None), mcp=None)
    pack = BusinessPack(
        kind="srm_supplier_reg",
        title="供应商建档",
        opening_fields=({"name": "supplier_name", "label": "供应商简称", "type": "string", "required": True},),
        slots=(
            SlotSpec("create", "创建供应商", "写入 SRM 供应商档案", kind="action", expected_files=("receipt.json",)),
        ),
        routes=(Route("default", "标准", ("create",)),),
        goals={"default": "建档完成"},
        actions={"create": handler},
    )
    svc = WorkService(tmp_path / "work", Registry([pack]))
    actor = "alice"
    oid = svc.open(
        actor,
        "srm_supplier_reg",
        "给悦婴建档",
        {"goal": "default", "supplier_name": "悦婴", "vendor_code": "V-001"},
        approved_goal="default",
    )["order_id"]

    view = svc.read(actor, "srm_supplier_reg", oid)
    ap = view["steps"][0]["action_params"]
    # `name` is in proposal_schema with required=False and default_from_scope="supplier_name"
    name_schema = next(f for f in ap["proposal_schema"] if f["name"] == "name")
    assert name_schema["required"] is False
    assert name_schema["default_from_scope"] == "supplier_name"
    assert "locked_code" in ap["auto_bound"]
    assert "channel" in ap["auto_bound"]
    assert "name" not in ap["auto_bound"]
    assert "开单预填字段（name）仅为默认值" in work_context_block(view)

    # 1. proposal={} -> falls back to scope "悦婴" with origin="scope"
    prev_default = svc.prepare_action(actor, "srm_supplier_reg", oid, "create", {})
    assert prev_default["prepared"]["after"]["name"] == "悦婴"
    assert prev_default["parameter_sources"]["name"] == {"origin": "scope", "key": "supplier_name"}
    assert "name" in prev_default["prepared"]["editable"]

    # 2. proposal={"name": "昆山童悦婴童用品有限公司"} -> overrides with overrode_scope="悦婴"
    prev_override = svc.prepare_action(
        actor,
        "srm_supplier_reg",
        oid,
        "create",
        {"name": "昆山童悦婴童用品有限公司", "contact": "张三"},
    )
    assert prev_override["prepared"]["after"]["name"] == "昆山童悦婴童用品有限公司"
    assert prev_override["parameter_sources"]["name"] == {
        "origin": "proposal",
        "overrode_scope": "悦婴",
        "scope_key": "supplier_name",
    }

    # 3. Confirm-card editing (editing_token) can directly edit `name`
    prev_edited = svc.prepare_action(
        actor,
        "srm_supplier_reg",
        oid,
        "create",
        {"name": "昆山童悦婴童用品有限公司（总部）", "contact": "张三"},
        editing_token=prev_override["token"],
    )
    assert prev_edited["prepared"]["after"]["name"] == "昆山童悦婴童用品有限公司（总部）"
    assert prev_edited["parameter_sources"]["name"]["overrode_scope"] == "悦婴"
    assert prev_edited["previous_values"] == {"name": "昆山童悦婴童用品有限公司"}
    restored = svc.read(actor, "srm_supplier_reg", oid)["preview"]
    assert restored["previous_values"] == prev_edited["previous_values"]
    assert restored["token"] == prev_edited["token"] and "_previous_values" not in restored["prepared"]

    # 4. Locked scope field (`locked_code`) and `const` field (`channel`) reject overrides & name the exact field!
    with pytest.raises(ValueError, match="locked_code"):
        svc.prepare_action(actor, "srm_supplier_reg", oid, "create", {"locked_code": "V-HACK"})

    with pytest.raises(ValueError, match="channel"):
        svc.prepare_action(actor, "srm_supplier_reg", oid, "create", {"channel": "external"})


def test_delete_session_handles_readonly_files_and_workspace_oserror_cleanly(tmp_path, monkeypatch):
    import os
    import shutil
    from pathlib import Path

    app, client = _make_client(tmp_path)
    # 1. Session with read-only skills directory + read-only SKILL.md + shared symlink
    created = client.post("/api/sessions", json={"title": "含只读文件会话"}).json()
    sid = created["id"]
    ws = Path(created["workspace"])
    ro_dir = ws / ".pulla" / "skills" / "browser"
    ro_dir.mkdir(parents=True, exist_ok=True)
    ro_file = ro_dir / "SKILL.md"
    ro_file.write_text("# readonly skill\n", encoding="utf-8")
    os.chmod(ro_file, 0o444)
    os.chmod(ro_dir, 0o555)

    # Also drop a file in account shared/ to prove symlink is NEVER followed or damaged
    shared_file = ws.parent.parent / "shared" / "keep.txt"
    shared_file.parent.mkdir(parents=True, exist_ok=True)
    shared_file.write_text("do not touch", encoding="utf-8")

    res = client.delete(f"/api/sessions/{sid}")
    assert res.status_code == 200, res.text
    assert ws.is_dir() and ro_file.read_text() == "# readonly skill\n"
    assert shared_file.exists() and shared_file.read_text(encoding="utf-8") == "do not touch"

    # 2. Even if shutil.rmtree raises an unrecoverable OSError (e.g. locked file handle),
    # DELETE still succeeds cleanly after DB deletion instead of returning 500 to SessionList.
    created2 = client.post("/api/sessions", json={"title": "占用文件会话"}).json()
    sid2 = created2["id"]
    ws2 = Path(created2["workspace"])

    def _boom(*args, **kwargs):
        raise PermissionError("simulated locked file handle")

    monkeypatch.setattr(shutil, "rmtree", _boom)
    res2 = client.delete(f"/api/sessions/{sid2}")
    assert res2.status_code == 200, res2.text
    assert ws2.exists()  # workspace belongs to the account
    sessions = client.get("/api/sessions").json()["sessions"]
    assert all(s["id"] != sid2 for s in sessions)
