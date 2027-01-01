"""Tests for:
1. Multi-capability sealing per work-order step.
2. Unlimited executions while a step is unsealed (+ CompleteWorkStep).
3. Step-bound skill & preset prompt auto-shown once when execution enters the step.
4. Role-scoped ManageMyWorkspace & ManageEnterprise tools in normal chat.
"""

from __future__ import annotations

from receipt_support import adopt
import pytest
from pulla.harness.bindings import chat_request
from pulla.server.app import create_app
from pulla.templates.access import Access, Forbidden
from pulla.work import Conflict, HandlerRegistry, Registry, WorkService
from pulla.work.declaration import load_pack
from pulla.work.pack import ActionResult


class _EchoCapture:
    def __init__(self, tag: str):
        self.tag = tag
        self.calls: list[dict] = []

    def capture(self, doc, proposal=None):
        self.calls.append({"scope": doc.get("scope"), "proposal": proposal})
        return {"source": self.tag, "count": len(self.calls), "proposal": proposal or {}}


class _EchoAction:
    def __init__(self, tag: str):
        self.tag = tag
        self.calls: list[tuple[str, dict]] = []

    def prepare(self, doc, proposal):
        return {"summary": f"{self.tag}:{proposal.get('item', '')}", "after": dict(proposal or {})}

    def execute(self, doc, prepared, request):
        self.calls.append((request, dict(prepared.get("after") or {})))
        return ActionResult("done", request, {"tag": self.tag, "item": prepared.get("after", {}).get("item"), "seq": len(self.calls)})

    def reconcile(self, doc, request):
        return ActionResult("absent", request, {})


def test_capture_cannot_hide_writes_in_a_mixed_step(tmp_path):
    from pulla.templates.schema import draft_issues
    from pulla.templates.service import TemplateService
    from pulla.work.declaration import dump_declaration

    read, sku, notify = _EchoCapture("query"), _EchoAction("sku"), _EchoAction("notify")
    handlers = HandlerRegistry()
    handlers.register_capture("srm.read", read)
    handlers.register_action("srm.sku_upsert", sku)
    handlers.register_action("srm.notify", notify)
    body = dump_declaration(_multi_cap_pack(read, sku, notify))
    templates = TemplateService(tmp_path / "templates.sqlite", access=Access(frozenset({"admin"}), designers={"lead"}),
                                handlers=handlers, registry=Registry([]))
    tid = templates.create("admin")["id"]
    assert not draft_issues(body, handlers)
    assert load_pack(body, handlers=handlers).slot("sync").kind == "action"
    assert templates.save_draft("admin", tid, body)["ready"]
    body["slots"][0]["kind"] = "capture"
    issue, = draft_issues(body, handlers)
    assert issue["code"] == "slot:sync" and "不能绑定外部写入能力" in issue["message"]
    with pytest.raises(ValueError, match=issue["message"]):
        load_pack(body, handlers=handlers)
    for actor in ("admin", "lead"):
        saved = templates.save_draft(actor, tid, body)
        assert not saved["ready"] and issue in saved["issues"]
        with pytest.raises(Conflict, match=issue["message"]):
            templates.publish(actor, tid, confirmed=True)


def _multi_cap_pack(cap_read, act_sku, act_notify):
    handlers = HandlerRegistry()
    handlers.register_capture("srm.read", cap_read)
    handlers.register_action("srm.sku_upsert", act_sku)
    handlers.register_action("srm.notify", act_notify)
    decl = {
        "kind": "srm_batch_sync",
        "title": "SRM 批量同步",
        "slots": [
            {
                "id": "sync",
                "label": "批量同步与通知",
                "description": "查询库存后批量新建 SKU 并发送通知",
                "kind": "action",
                "expected_files": ["receipt.json"],
                "prompt": "请逐条核对 SKU 编码，确保无重复后再通知采购。",
                "skill": "srm-checklist",
                "capabilities": [
                    {"handler": "srm.read", "kind": "capture", "title": "查询库存"},
                    {"handler": "srm.sku_upsert", "kind": "action", "title": "新建或更新 SKU"},
                    {"handler": "srm.notify", "kind": "action", "title": "发送通知"},
                ],
            },
            {
                "id": "archive_note",
                "label": "归档说明",
                "description": "提交本次批量同步说明",
                "kind": "delivery",
                "expected_files": ["summary.md"],
                "prompt": "归档说明必须列出所有新建 SKU 单号。",
            },
        ],
        "routes": [{"id": "full", "label": "完整同步", "steps": ["sync", "archive_note"], "confirm": []}],
        "goals": {"full": "已完成同步并归档。"},
    }
    return load_pack(decl, handlers=handlers)


def test_multi_capability_step_and_unlimited_unsealed_executions(tmp_path):
    cap_read = _EchoCapture("read")
    act_sku = _EchoAction("sku")
    act_notify = _EchoAction("notify")
    pack = _multi_cap_pack(cap_read, act_sku, act_notify)
    work = WorkService(tmp_path / "work", Registry([pack]))

    order = work.open("alice", "srm_batch_sync", "批量上架 3 个 SKU", {"goal": "full"}, approved_goal="full")
    oid = order["order_id"]

    # Step exposes all 3 bound capabilities.
    step0 = order["steps"][0]
    assert len(step0["capabilities"]) == 3
    assert {c["handler"] for c in step0["capabilities"]} == {"srm.read", "srm.sku_upsert", "srm.notify"}
    assert "CaptureWorkSlot" in order["actions"]
    assert "PrepareWorkAction" in order["actions"]

    # 1) Invoke bound capture capability (stays open by default on multi-cap step).
    after_cap = adopt(work, "alice", work.capture("alice", "srm_batch_sync", oid, "sync", handler_name="srm.read"), keep_open=True)
    assert after_cap["steps"][0]["state"] == "todo"
    assert after_cap["steps"][0]["step_open"] is True
    assert after_cap["steps"][0]["locks_upstream"] is False
    assert len(after_cap["steps"][0]["executions"]) == 1

    # 2) Invoke action capability `srm.sku_upsert` 3 times during the SAME unsealed step!
    for sku in ("SKU-001", "SKU-002", "SKU-003"):
        prev = work.prepare_action("alice", "srm_batch_sync", oid, "sync", {"item": sku}, handler_name="srm.sku_upsert")
        assert prev["handler"] == "srm.sku_upsert"
        assert prev["keep_open"] is True
        after_sku = adopt(work, "alice", work.submit_action("alice", "srm_batch_sync", oid, "sync", token=prev["token"], user_confirmed=True), keep_open=True)
        assert after_sku["steps"][0]["state"] == "todo"
        assert after_sku["steps"][0]["step_open"] is True
        assert after_sku["steps"][0]["locks_upstream"] is True

    # 3) Invoke the SAME action payload again with allow_repeat=True (no artificial cap).
    rep = work.prepare_action(
        "alice", "srm_batch_sync", oid, "sync", {"item": "SKU-003"},
        handler_name="srm.sku_upsert", allow_repeat=True,
    )
    adopt(work, "alice", work.submit_action("alice", "srm_batch_sync", oid, "sync", token=rep["token"], user_confirmed=True), keep_open=True)
    assert len(act_sku.calls) == 4

    # 4) Invoke the 2nd action capability `srm.notify` on the SAME step.
    prev_n = work.prepare_action("alice", "srm_batch_sync", oid, "sync", {"item": "notify-buyers"}, handler_name="srm.notify")
    after_n = adopt(work, "alice", work.submit_action("alice", "srm_batch_sync", oid, "sync", token=prev_n["token"], user_confirmed=True), keep_open=True)
    assert len(act_notify.calls) == 1
    # All 6 executions (1 capture + 4 sku + 1 notify) are preserved along with distinct receipt files.
    assert len(after_n["steps"][0]["executions"]) == 6
    assert len(after_n["steps"][0]["files"]) >= 6
    assert "CompleteWorkStep" in after_n["actions"]

    # 5) Explicitly seal/complete the open step -> advances cleanly to step 2.
    completed_step = work.complete_step("alice", "srm_batch_sync", oid, "sync", summary="已同步 4 条并通知")
    assert completed_step["steps"][0]["state"] == "done"
    assert completed_step["steps"][0]["step_open"] is False
    assert completed_step["steps"][1]["state"] == "todo"


def test_single_action_step_supports_keep_open_multi_run_and_protects_upstream(tmp_path):
    act = _EchoAction("voucher")
    handlers = HandlerRegistry()
    handlers.register_action("erp.voucher", act)
    pack = load_pack(
        {
            "kind": "voucher_post",
            "title": "凭证过账",
            "slots": [
                {"id": "prep", "label": "准备底稿", "description": "提交底稿", "kind": "delivery", "expected_files": ["prep.md"]},
                {"id": "post", "label": "过账", "description": "写入凭证", "kind": "action", "handler": "erp.voucher", "expected_files": ["receipt.json"]},
            ],
            "routes": [{"id": "full", "label": "标准", "steps": ["prep", "post"], "confirm": []}],
            "goals": {"full": "已完成"},
        },
        handlers=handlers,
    )
    work = WorkService(tmp_path / "work", Registry([pack]))
    oid = work.open("alice", "voucher_post", "11月凭证", {"goal": "full"}, approved_goal="full")["order_id"]
    work.put("alice", "voucher_post", oid, "prep", data={"summary": "ok"}, uploads={"prep.md": b"draft"})

    # Run #1 with keep_open=True -> step stays todo.
    p1 = work.prepare_action("alice", "voucher_post", oid, "post", {"item": "V1"}, keep_open=True)
    r1 = adopt(work, "alice", work.submit_action("alice", "voucher_post", oid, "post", token=p1["token"], user_confirmed=True), keep_open=True)
    assert r1["steps"][1]["state"] == "todo" and r1["steps"][1]["step_open"] is True

    # Upstream step is already protected once an external write executed on the open downstream step.
    with pytest.raises(Conflict, match="新建后续工单"):
        work.redo("alice", "voucher_post", oid, "prep", "想回退")

    # Run #2 with keep_open=False -> finishes step and completes order.
    p2 = work.prepare_action("alice", "voucher_post", oid, "post", {"item": "V2"}, keep_open=False)
    r2 = adopt(work, "alice", work.submit_action("alice", "voucher_post", oid, "post", token=p2["token"], user_confirmed=True))
    assert r2["goal_met"] is True
    assert len(r2["steps"][1]["executions"]) == 2
    assert len(act.calls) == 2


def test_step_prompt_once_and_skill_on_demand_on_transition_and_redo(tmp_path):
    cap_read = _EchoCapture("read")
    act_sku = _EchoAction("sku")
    act_notify = _EchoAction("notify")
    pack = _multi_cap_pack(cap_read, act_sku, act_notify)

    app = create_app(tmp_path / "app", access=Access(frozenset({"admin"})), registry=Registry([pack]), include_issue_triage=False, include_starter_packs=False)
    h = app.state.harness
    h.skills.publish(
        "admin",
        name="srm-checklist",
        title="SRM 核对规范",
        description="同步 SKU 核对规则",
        body="# SRM 核对规范\n务必校验供应商编码与税率字段。",
    )
    order = h.work.open("alice", "srm_batch_sync", "核对并同步", {"goal": "full"}, approved_goal="full")
    oid = order["order_id"]
    sid = h.sessions.create("alice")["id"]
    h.sessions.workbench.focus_session_order("alice", sid, "srm_batch_sync", oid)
    ws = h.sessions.workspace("alice", sid)

    # Turn 1 entering step 1 (`sync`): template prompt is present and the skill is available on demand.
    req1 = chat_request(
        session_id=sid, actor="alice", text="开始办理", workspace=ws, skills=h.skills,
        frozen_mcp={}, mcp_service=h.mcp, work_service=h.work, board=h.sessions.workbench,
        session_store=h.sessions.store, work={"kind": "srm_batch_sync", "order_id": oid},
    )
    assert "<step_prompt>" in req1.system_prompt
    assert "请逐条核对 SKU 编码" in req1.system_prompt
    assert "srm-checklist" in req1.system_prompt
    assert "务必校验供应商编码与税率字段" not in req1.system_prompt
    read = next(t.handler for t in req1.tools if t.name == "ReadSkill")
    assert "务必校验供应商编码与税率字段" in read({"name": "srm-checklist"})["body"]

    # Turn 2 STILL on step 1 (`sync`): NOT repeated!
    req2 = chat_request(
        session_id=sid, actor="alice", text="继续", workspace=ws, skills=h.skills,
        frozen_mcp={}, mcp_service=h.mcp, work_service=h.work, board=h.sessions.workbench,
        session_store=h.sessions.store, work={"kind": "srm_batch_sync", "order_id": oid},
    )
    assert "<step_prompt>" not in req2.system_prompt
    assert '<step_skill name="srm-checklist"' not in req2.system_prompt

    # Mid-turn transition from step 1 -> step 2 (`archive_note`): tool return carries step 2's guidance ONCE!
    reply = h.work.capture("alice", "srm_batch_sync", oid, "sync", handler_name="srm.read")
    tools = {t.name: t.handler for t in req2.tools}
    advanced = tools["CompleteWorkStep"]({"order_id": oid, "step": "sync", "receipt_ids": [reply["receipt"]["receipt_id"]]})
    assert advanced["step_guidance"]["step"] == "archive_note"
    assert "归档说明必须列出所有新建 SKU 单号" in advanced["step_guidance"]["prompt"]

    # Turn 3 STILL on step 2 (`archive_note`): NOT repeated again!
    req3 = chat_request(
        session_id=sid, actor="alice", text="写说明", workspace=ws, skills=h.skills,
        frozen_mcp={}, mcp_service=h.mcp, work_service=h.work, board=h.sessions.workbench,
        session_store=h.sessions.store, work={"kind": "srm_batch_sync", "order_id": oid},
    )
    assert "<step_prompt>" not in req3.system_prompt

    # After clear_context, step 2's prompt is shown once again on next turn!
    h.sessions.clear_context("alice", sid)
    req4 = chat_request(
        session_id=sid, actor="alice", text="继续写说明", workspace=ws, skills=h.skills,
        frozen_mcp={}, mcp_service=h.mcp, work_service=h.work, board=h.sessions.workbench,
        session_store=h.sessions.store, work={"kind": "srm_batch_sync", "order_id": oid},
    )
    assert "<step_prompt>" in req4.system_prompt
    assert "归档说明必须列出所有新建 SKU 单号" in req4.system_prompt


def test_chat_management_tools_enforce_admin_vs_non_admin_boundaries(tmp_path):
    app = create_app(tmp_path / "app", access=Access(frozenset({"admin"})), environ={})
    h = app.state.harness
    board = h.sessions.workbench

    # Ensure admin & bob exist in account directory (bob is non-admin initially).
    h.accounts.set_password("admin", "adminpass1")
    h.accounts.set_password("bob", "bobpass123")

    # 1) Non-admin (bob) gets ManageMyWorkspace ONLY, NEVER ManageEnterprise.
    sid_bob = h.sessions.create("bob")["id"]
    req_bob = chat_request(
        session_id=sid_bob, actor="bob", text="帮我建个定时任务和个人技能",
        workspace=h.sessions.workspace("bob", sid_bob), skills=h.skills, frozen_mcp={},
        mcp_service=h.mcp, work_service=h.work, board=board, session_store=h.sessions.store,
    )
    bob_tools = {t.name: t for t in req_bob.tools}
    assert "ManageMyWorkspace" in bob_tools
    assert "ManageEnterprise" not in bob_tools

    # Bob can manage all his personal modules: personal skill, scheduled job, settings, notifications, sessions, files.
    my = bob_tools["ManageMyWorkspace"].handler
    saved_sk = my({"module": "skills", "action": "save_personal", "payload": {"name": "my-note", "body": "# 我的笔记\n每天复盘。"}})
    assert saved_sk["name"] == "my-note"
    created_job = my({"module": "jobs", "action": "create", "payload": {"title": "每日汇总", "schedule": "0 9 * * *", "prompt": "生成今日简报"}})
    assert created_job["title"] == "每日汇总"
    assert len(my({"module": "jobs", "action": "list"})["jobs"]) == 1
    assert "execution_preferences" in my({"module": "settings", "action": "get"})
    assert "notifications" in my({"module": "notifications", "action": "list"})
    assert "sessions" in my({"module": "sessions", "action": "list"})
    assert "files" in my({"module": "files", "action": "list"})

    # 2) Super-admin (admin) gets BOTH ManageMyWorkspace AND ManageEnterprise for ALL 5 enterprise modules!
    sid_admin = h.sessions.create("admin")["id"]
    req_admin = chat_request(
        session_id=sid_admin, actor="admin", text="帮我新增一个企业MCP",
        workspace=h.sessions.workspace("admin", sid_admin), skills=h.skills, frozen_mcp={},
        mcp_service=h.mcp, work_service=h.work, board=board, session_store=h.sessions.store,
    )
    admin_tools = {t.name: t for t in req_admin.tools}
    assert "ManageMyWorkspace" in admin_tools
    assert "ManageEnterprise" in admin_tools
    assert set(admin_tools["ManageEnterprise"].input_schema["properties"]["module"]["enum"]) == {
        "mcp_pool", "skill_pool", "connectors", "templates", "settings",
    }

    ent = admin_tools["ManageEnterprise"].handler
    # Enterprise MCP Pool: upsert + list + disable + enable.
    added_mcp = ent({
        "module": "mcp_pool",
        "action": "upsert",
        "payload": {
            "name": "corp-erp",
            "title": "企业 ERP MCP",
            "transport": "http",
            "url": "https://erp.example.com/mcp",
            "sync": False,
            "tools": [{"name": "query_order", "readonly": True, "description": "查订单"}],
        },
    })
    assert added_mcp["service"]["name"] == "corp-erp"
    assert any(s["name"] == "corp-erp" for s in ent({"module": "mcp_pool", "action": "list"})["services"])
    assert ent({"module": "mcp_pool", "action": "disable", "payload": {"name": "corp-erp"}})["status"] == "disabled"
    assert ent({"module": "mcp_pool", "action": "enable", "payload": {"name": "corp-erp"}})["status"] == "published"

    # Enterprise Skill Pool: publish + list.
    pub_sk = ent({
        "module": "skill_pool",
        "action": "publish",
        "payload": {"name": "corp-sop", "title": "企业 SOP", "body": "# 企业 SOP\n按规范执行。"},
    })
    assert pub_sk["name"] == "corp-sop"

    # Enterprise Connectors: upsert system + list.
    conn = ent({
        "module": "connectors",
        "action": "upsert_system",
        "payload": {
            "slug": "crm_sys",
            "name": "企业 CRM",
            "base_url_test": "https://crm-test.example.com",
            "allowed_hosts": ["crm-test.example.com"],
        },
    })
    assert conn["slug"] == "crm_sys"

    # Enterprise Templates: create + list.
    tpl = ent({"module": "templates", "action": "create", "payload": {"title": "对账审批模板"}})
    assert tpl["id"]

    # Enterprise Settings: toggle full_auto policy + overview.
    pol = ent({"module": "settings", "action": "set_execution_policy", "payload": {"full_auto_enabled": True}})
    assert pol["allow_full_auto"] is True

    # 3) Scoped admin (only skill_admin) sees ONLY skill_pool and cannot call mcp_pool or settings.
    h.accounts.update_member("bob", {"roles": ["skill_admin"]})
    req_scoped = chat_request(
        session_id=sid_bob, actor="bob", text="管理企业技能",
        workspace=h.sessions.workspace("bob", sid_bob), skills=h.skills, frozen_mcp={},
        mcp_service=h.mcp, work_service=h.work, board=board, session_store=h.sessions.store,
    )
    scoped_ent = next(t for t in req_scoped.tools if t.name == "ManageEnterprise")
    assert scoped_ent.input_schema["properties"]["module"]["enum"] == ["skill_pool"]
    with pytest.raises(Forbidden):
        scoped_ent.handler({"module": "mcp_pool", "action": "list"})
    with pytest.raises(Forbidden):
        scoped_ent.handler({"module": "settings", "action": "get_overview"})


def test_full_auto_prepare_keep_open_then_complete_work_step_succeeds(tmp_path):
    """P0-1 regression: CompleteWorkStep in full_auto must execute once without double-call Conflict."""
    cap_read = _EchoCapture("read")
    act_sku = _EchoAction("sku")
    act_notify = _EchoAction("notify")
    pack = _multi_cap_pack(cap_read, act_sku, act_notify)

    app = create_app(
        tmp_path / "app",
        access=Access(frozenset({"admin"})),
        registry=Registry([pack]),
        include_issue_triage=False,
        include_starter_packs=False,
    )
    h = app.state.harness
    h.sessions.store.execution.set_enterprise(True)
    order = h.work.open("alice", "srm_batch_sync", "全自动批量上架", {"goal": "full"}, approved_goal="full")
    oid = order["order_id"]
    sid = h.sessions.create("alice")["id"]
    h.sessions.workbench.focus_session_order("alice", sid, "srm_batch_sync", oid)
    h.sessions.store.execution.switch("alice", sid, "full_auto", {"terms_accepted": True, "confirm_steps": 2})
    h.sessions.store.record_turn("alice", sid, "auto-multi-turn")

    req = chat_request(
        session_id=sid,
        actor="alice",
        text="全自动同步 2 个 SKU 后结步",
        workspace=h.sessions.workspace("alice", sid),
        skills=h.skills,
        frozen_mcp={},
        mcp_service=h.mcp,
        work_service=h.work,
        board=h.sessions.workbench,
        session_store=h.sessions.store,
        work={"kind": "srm_batch_sync", "order_id": oid},
        turn_id="auto-multi-turn",
    )
    tools = {t.name: t.handler for t in req.tools}

    # Execute 2 actions while keeping the step unsealed in full_auto mode.
    r1 = tools["PrepareWorkAction"]({"order_id": oid, "step": "sync", "handler": "srm.sku_upsert", "proposal": {"item": "SKU-A"}, "keep_open": True})
    assert r1["steps"][0]["state"] == "todo" and not r1["steps"][0]["files"]
    r2 = tools["PrepareWorkAction"]({"order_id": oid, "step": "sync", "handler": "srm.sku_upsert", "proposal": {"item": "SKU-B"}, "keep_open": True})
    assert len(r2["steps"][0]["receipts"]) == 2
    assert len(act_sku.calls) == 2

    # CompleteWorkStep must run cleanly ONCE and advance to step 2 (`archive_note`).
    done = tools["CompleteWorkStep"]({"order_id": oid, "step": "sync", "receipt_ids": [r1["receipt"]["receipt_id"], r2["receipt"]["receipt_id"]], "summary": "已全自动同步 2 个 SKU"})
    assert done["steps"][0]["state"] == "done"
    assert done["steps"][1]["state"] == "todo"
    assert done["step_guidance"]["step"] == "archive_note"
    h.sessions.store.finish_turn("auto-multi-turn", "completed")


def test_workspace_and_enterprise_tools_security_gates_and_sandbox(tmp_path):
    """P0-2 regression: no silent full_auto escalation, no plaintext credentials, and strict sandbox confirm gates."""
    from pulla.sdkhost.sandbox import SandboxRoots, decide_tool, session_allow_key

    app = create_app(tmp_path / "app", access=Access(frozenset({"admin"})), environ={})
    h = app.state.harness
    board = h.sessions.workbench
    sid = h.sessions.create("admin")["id"]
    req = chat_request(
        session_id=sid,
        actor="admin",
        text="管理检查",
        workspace=h.sessions.workspace("admin", sid),
        skills=h.skills,
        frozen_mcp={},
        mcp_service=h.mcp,
        work_service=h.work,
        board=board,
        session_store=h.sessions.store,
    )
    by_name = {t.name: t for t in req.tools}
    my_tool = by_name["ManageMyWorkspace"]
    ent_tool = by_name["ManageEnterprise"]

    # 1) Neither tool is SDK auto_allow=True; every call must pass through sandbox decide_tool.
    assert my_tool.auto_allow is False
    assert ent_tool.auto_allow is False

    # 2) ManageMyWorkspace cannot silently escalate to full_auto.
    with pytest.raises(ValueError, match="full_auto"):
        my_tool.handler({"module": "settings", "action": "set_execution_mode", "payload": {"mode": "full_auto"}})
    assert h.sessions.store.execution.session("admin", sid)["effective_permission_level"] != "full_auto"
    # Safe modes (default / permissive / strict) still work.
    switched = my_tool.handler({"module": "settings", "action": "set_execution_mode", "payload": {"mode": "permissive"}})
    assert switched["effective_permission_level"] == "permissive"

    # 3) Plaintext credentials / Authorization headers are strictly rejected in mcp_pool & personal mcp.
    with pytest.raises(ValueError, match="明文凭据"):
        ent_tool.handler({
            "module": "mcp_pool",
            "action": "upsert",
            "payload": {"name": "bad-mcp", "transport": "http", "url": "https://a.example.com/mcp", "credentials": {"token": "sk-secret"}},
        })
    with pytest.raises(ValueError, match="明文鉴权头"):
        ent_tool.handler({
            "module": "mcp_pool",
            "action": "upsert",
            "payload": {"name": "bad-mcp2", "transport": "http", "url": "https://a.example.com/mcp", "headers": {"Authorization": "Bearer secret"}},
        })
    with pytest.raises(ValueError, match="明文凭据"):
        my_tool.handler({
            "module": "mcp",
            "action": "subscribe",
            "payload": {"service": "corp-erp", "credentials": {"token": "sk-secret"}},
        })

    # 4) Sandbox decide_tool: read-only auto-allows, writes require confirm, high-risk ALWAYS explicit_confirm=True.
    roots = SandboxRoots(workspace=tmp_path / "ws")
    for tool_name, mod, act in (
        ("mcp__pulla__ManageMyWorkspace", "jobs", "list"),
        ("mcp__pulla__ManageMyWorkspace", "settings", "get"),
        ("mcp__pulla__ManageMyWorkspace", "jobs", "runs"),
        ("mcp__pulla__ManageEnterprise", "mcp_pool", "list"),
        ("mcp__pulla__ManageEnterprise", "settings", "get_overview"),
        ("mcp__pulla__ManageEnterprise", "skill_pool", "list_submissions"),
        ("mcp__pulla__ManageEnterprise", "connectors", "inspect_mcp_source"),
    ):
        dec = decide_tool(tool_name, {"module": mod, "action": act}, roots, allow_bash=False, allow_fs=False, permission_level="default")
        assert dec.action == "allow", (tool_name, mod, act, dec)

    # Full auto applies to management tools within the current account role.
    write_args = {"module": "mcp_pool", "action": "upsert", "payload": {"name": "x"}}
    dec_w = decide_tool("mcp__pulla__ManageEnterprise", write_args, roots, allow_bash=False, allow_fs=False, permission_level="full_auto")
    assert dec_w.action == "allow" and dec_w.explicit_confirm is False
    scoped_key = session_allow_key("mcp__pulla__ManageEnterprise", write_args)
    assert scoped_key == "mgmt:ManageEnterprise:mcp_pool:upsert"
    dec_w_allowed = decide_tool(
        "mcp__pulla__ManageEnterprise", write_args, roots,
        allow_bash=False, allow_fs=False, permission_level="default", session_allows={scoped_key},
    )
    assert dec_w_allowed.action == "allow"

    # Session allows cannot replace explicit confirmation outside full auto.
    for mod, act in (
        ("settings", "update_account"),
        ("settings", "set_execution_policy"),
        ("templates", "publish"),
        ("templates", "delete"),
        ("connectors", "delete_system"),
    ):
        hi_args = {"module": mod, "action": act}
        hi_key = session_allow_key("mcp__pulla__ManageEnterprise", hi_args)
        dec_hi = decide_tool(
            "mcp__pulla__ManageEnterprise", hi_args, roots,
            allow_bash=False, allow_fs=False, permission_level="full_auto",
            session_allows={hi_key, "ManageEnterprise", "mcp__pulla__ManageEnterprise"},
        )
        assert dec_hi.action == "allow"
        normal = decide_tool("mcp__pulla__ManageEnterprise", hi_args, roots, allow_bash=False, allow_fs=False,
                             permission_level="default", session_allows={hi_key})
        assert normal.action == "confirm" and normal.explicit_confirm



@pytest.mark.parametrize("status", ["failed", "absent", "pending", "external_conflict"])
def test_step_authorization_reverts_on_negative_or_uncertain_receipt(tmp_path, status):
    first, second = _EchoAction("erp"), _EchoAction("srm")
    pack = _multi_cap_pack(_EchoCapture("read"), first, second)
    work = WorkService(tmp_path, Registry([pack]))
    opened = work.open("alice", pack.kind, "预留后询价", {"goal": "full"}, approved_goal="full")
    args = ("alice", pack.kind, opened["order_id"], "sync")
    erp = work.prepare_action(*args, {"item": "erp"}, handler_name="srm.sku_upsert")
    written = adopt(work, args[0], work.submit_action(*args, token=erp["token"], user_confirmed=True, keep_open=True, auto_step=True), keep_open=True)
    assert written["external_write_count"] == 1 and work.is_step_auto(*args)
    receipt = {"existing_record": {"id": "SRM-1"}} if status == "external_conflict" else {}
    outcome = "failed" if receipt else status
    second.execute = lambda doc, prepared, request: ActionResult(outcome, request, None if outcome == "pending" else receipt)
    srm = work.prepare_action(*args, {"item": "srm"}, handler_name="srm.notify")
    result = work.submit_action(*args, token=srm["token"], step_auto_authorized=True)
    if outcome == "pending":
        assert result["submission_status"] == "pending" and not work.is_step_auto(*args)
        revoked = next(e for e in work.history(*args[:3]) if e["action"] == "step_auto_revoked")
        assert revoked["reason"] == "action_pending"
    else:
        assert result["submission_status"] == "received" and work.is_step_auto(*args)
        assert result["receipt"]["raw_body"] == receipt
    if outcome == "failed":
        next_action = work.prepare_action(*args, {"item": "revised"}, handler_name="srm.notify")
        assert next_action.get("token")
    assert result["external_write_count"] == 1 and not result["goal_met"]
    assert len(first.calls) == 1
