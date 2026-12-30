"""Acceptance tests for 2026-12-30v1 de-debugging, Resultflow copy, relay separation, and table headers."""

from __future__ import annotations

import json
from pathlib import Path

from pulla.packs.starters.handlers import _FinanceCloseAction, _ProcurementApprovalAction
from pulla.sessions.service import _history_without_current, sanitize_display_path
from pulla.sessions.store import SessionStore
from pulla.tabular import workbook_page
from pulla.work.ledger import _clip_sentence, result_summary_with_step
from pulla.work.pack import BusinessPack, Route, SlotSpec
from pulla.work.preview import _BUILTIN_SYSTEM_NAMES, _source
from pulla.work.store import Store
from pulla.work.view import _extract_external_ref, receipt_view


def test_clip_sentence_avoids_broken_brackets_and_torn_words():
    short = "2026-11 月结对账零差额，已提交关账归档。"
    assert _clip_sentence(short, limit=110) == short

    # Unclosed Chinese corner bracket or parenthesis must roll back cleanly before the opener.
    with_unclosed_bracket = "已完成 2026-11 财务对账与关账过账，回执编号 CLOSE-202611-3142BF，摘要「正式关账（2026-11 全量勾稽完成且余额一致，待财务总监复核归档）」"
    clipped = _clip_sentence(with_unclosed_bracket, limit=56)
    assert clipped.endswith("…")
    assert clipped.count("「") == clipped.count("」")
    assert clipped.count("（") == clipped.count("）")

    # ASCII word boundary rollback avoids cutting English identifiers mid-word.
    ascii_text = "Verified accounting close successfully via ReconcileWorkEffect with balanced trial ledger entries."
    clipped_ascii = _clip_sentence(ascii_text, limit=52)
    assert clipped_ascii.endswith("…")
    assert "ReconcileWorkEff" not in clipped_ascii


def test_result_summary_with_step_reports_source_step_id():
    steps = [
        {"id": "collect", "label": "收集流水", "state": "done", "summary": "已收集 2 份流水。"},
        {"id": "post_close", "label": "关账过账", "state": "done", "summary": "2026-11 账期已关账，回执号 CLOSE-202611-3142BF。"},
        {"id": "next_step", "label": "后续步骤", "state": "todo", "summary": ""},
    ]
    summary, step_id = result_summary_with_step(steps)
    assert step_id == "post_close"
    assert "CLOSE-202611-3142BF" in summary


def test_business_ref_extraction_and_starter_human_preview():
    assert _extract_external_ref({"close_id": "CLOSE-202611-3142BF", "status": "closed"}) == "CLOSE-202611-3142BF"
    assert _extract_external_ref({"approval_id": "APPR-202612-001", "ok": True}) == "APPR-202612-001"
    assert _extract_external_ref({"data": {"receipt_no": "SUP1009"}}) == "SUP1009"
    assert _extract_external_ref("plain text") == ""

    raw_receipt = {
        "receipt_id": "rcpt_abc123",
        "request_id": "req_xyz",
        "kind": "action",
        "handler": "starters.finance.post_month_close",
        "capability_title": "关账过账",
        "recorded_at": "2026-12-30T10:00:00+00:00",
        "raw_body": {"close_id": "CLOSE-202611-3142BF", "period_status": "closed"},
        "files": [],
    }
    doc = {"order_id": "o1", "kind": "finance", "revision": 2, "line": ["post_close"], "slots": {}, "receipts": {"post_close": [raw_receipt]}}
    rv = receipt_view(doc, "post_close", raw_receipt)
    assert rv["business_ref"] == "CLOSE-202611-3142BF"

    # Starter system names must never leak raw "starters" and must supply Chinese parameter schemas.
    assert _BUILTIN_SYSTEM_NAMES["starters.finance.post_month_close"] == "本地关账系统"
    assert _BUILTIN_SYSTEM_NAMES["starters.contract.issue_procurement_approval"] == "采购审批台"

    class _DummySlot:
        id = "post_close"
        kind = "action"
        handler = "starters.custom.op"
        connector_tool = ""
        credential_slot = ""

        def bound_capabilities(self):
            return []

    class _DummyPack:
        actions = {}
        captures = {}

        def action_handlers(self, _step):
            return {}

        def capture_handlers(self, _step):
            return {}

    _, _, builtin_fallback = _source(_DummyPack(), _DummySlot())
    assert builtin_fallback == "内置业务系统"
    assert "starters" not in builtin_fallback.lower()

    assert _FinanceCloseAction.system_name == "本地关账系统"
    fin_preview = _FinanceCloseAction(None).prepare(
        {"scope": {"entity": "华东子公司", "period": "2026-11"}},
        {"summary": "月结零差额"},
    )
    params = {p["name"]: p for p in fin_preview["parameters"]}
    assert params["entity"]["label"] == "核算主体"
    assert params["period"]["label"] == "会计期间"
    assert params["period_status"]["option_labels"]["closed"] == "已关账"

    assert _ProcurementApprovalAction.system_name == "采购审批台"
    proc_preview = _ProcurementApprovalAction(None).prepare(
        {"scope": {"counterparty": "甲供应商", "amount": "50000"}},
        {"summary": "审批通过"},
    )
    proc_params = {p["name"]: p for p in proc_preview["parameters"]}
    assert proc_params["approval_status"]["option_labels"]["approved"] == "已签发"


def test_work_relay_separates_display_text_and_model_note_across_restart(tmp_path: Path):
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path)
    sid = store.create("alice", title="测试成果流", workspace=str(tmp_path / "ws"))["id"]

    display = "已确认执行「关账过账」"
    model_note = "receipt_id=rcpt_001 请阅读原始返回，判断是否采纳。"
    view = {"order_id": "o1", "kind": "finance", "revision": 5}
    key = store.prepare_relay("alice", sid, view, "submit", display, model_note=model_note)
    assert key == "o1:5:submit"

    # Simulate process restart: reopen SessionStore on the same SQLite database.
    reopened = SessionStore(db_path)
    persisted = reopened.work_relay("alice", sid, key=key)
    assert persisted is not None
    assert persisted["instruction"] == display
    assert persisted["model_note"] == model_note

    # Starting a turn from this relay records ONLY clean human display text + source='work_relay' in chat_message.
    sid2 = reopened.create("alice", title="测试成果流2", workspace=str(tmp_path / "ws2"))["id"]
    reopened.set_work("alice", sid2, "o2", "finance")
    key2 = reopened.prepare_relay("alice", sid2, {"order_id": "o2", "kind": "finance", "revision": 3}, "submit", display, model_note=model_note)
    reopened.record_turn(
        "alice",
        sid2,
        "turn-relay-1",
        user_text=display,
        relay={"relay_id": key2, "turn_id": "", "kind": "finance", "order_id": "o2", "revision": 3, "model_note": model_note},
    )
    msgs = reopened.get("alice", sid2)["messages"]
    assert msgs
    user_msg = msgs[-1]
    assert user_msg["body"]["text"] == display
    assert user_msg["body"]["source"] == "work_relay"
    assert "receipt_id=" not in user_msg["body"]["text"]

    # Verify history deduplication matches the display text cleanly without duplicating the current turn.
    history = _history_without_current(
        [{"role": "user", "body": {"text": display, "source": "work_relay"}}],
        display,
    )
    assert history == []


def test_tabular_workbook_page_preserves_header_row_on_search_and_pagination(tmp_path: Path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "对账底稿"
    ws.append(["流水号", "交易日期", "交易对手", "金额", "状态"])
    for idx in range(1, 26):
        ws.append([f"TX-{idx:03d}", f"2026-11-{idx:02d}", f"供应商-{idx}", idx * 100, "异常" if idx == 20 else "正常"])
    xlsx = tmp_path / "reconcile.xlsx"
    wb.save(xlsx)

    # Search for row 20 (which does not include row 1 in rows): header_row must still contain row 1!
    found = workbook_page(xlsx, {"find": "异常", "row_limit": 10, "column_limit": 4})
    assert found["row_numbers"] == [21]
    assert found["header_row"] == ["流水号", "交易日期", "交易对手", "金额"]
    assert found["rows"][0][0] == "TX-020"

    # Column window starting at col=2 must slice header_row to match the same column window.
    shifted = workbook_page(xlsx, {"find": "异常", "column": 2, "row_limit": 10, "column_limit": 3})
    assert shifted["header_row"] == ["交易对手", "金额", "状态"]
    assert shifted["rows"][0] == ["供应商-20", "2000", "异常"]

    # Pagination at offset=10 must also preserve header_row.
    paged = workbook_page(xlsx, {"offset": 10, "row_limit": 5, "column_limit": 3})
    assert paged["row_numbers"][0] == 11
    assert paged["header_row"] == ["流水号", "交易日期", "交易对手"]


def test_sanitize_display_path_strips_host_and_container_prefixes():
    assert sanitize_display_path("/tmp/pulla-data/accounts/alice/sessions/12345678-1234-1234-1234-1234567890ab/close_receipt.json") == "close_receipt.json"
    assert sanitize_display_path("/Users/demo/.pulla/data/accounts/alice/sessions/abcdef01-2345-6789-abcd-ef0123456789/reports/out.xlsx") == "reports/out.xlsx"
    assert sanitize_display_path("/pulla/sessions/abcdef01-2345-6789-abcd-ef0123456789/diff.xlsx") == "diff.xlsx"
    assert sanitize_display_path("/pulla/files/bank.csv") == "共享资料库/bank.csv"
    assert sanitize_display_path("reconciliation_diff.xlsx") == "reconciliation_diff.xlsx"


def test_store_save_annotates_goal_met_on_archiving_event(tmp_path: Path):
    from pulla.work.registry import Registry
    from pulla.work.service import WorkService

    pack = BusinessPack(
        kind="demo",
        title="测试模板",
        domain="ops",
        slots=(SlotSpec(id="step1", label="交付步骤", description="交付", kind="delivery", expected_files=("report.md",)),),
        routes=(Route(id="full", label="标准路线", steps=("step1",)),),
        goals={"full": "已归档"},
    )
    reg = Registry()
    reg.register(pack)
    svc = WorkService(tmp_path, reg)
    order = svc.open("alice", "demo", "测试归档事件", {"goal": "full"}, approved_goal="full")
    oid = order["order_id"]
    sha = svc.put_artifact("alice", "demo", oid, b"hello")["sha256"]
    done_view = svc.put(
        "alice",
        "demo",
        oid,
        "step1",
        {"summary": "已完成归档结论"},
        [{"filename": "report.md", "sha256": sha}],
    )
    assert done_view["goal_met"] is True
    full_view = svc.read("alice", "demo", oid)
    assert full_view["result_summary_step"] == "step1"
    rows = svc.history("alice", "demo", oid, limit=10)
    assert rows
    last = rows[0]
    assert last["action"] == "slot_changed"
    assert last.get("goal_met") is True
    assert json.dumps(last)


def test_supplement_separates_model_text_and_display_text_for_async_receipt(tmp_path: Path):
    from pulla.server.app import create_app
    from pulla.sessions.service import SessionService, StaleContinuation

    assert "成果流" in str(StaleContinuation())
    assert "工单" not in str(StaleContinuation())

    app = create_app(tmp_path, include_issue_triage=False)
    app.state.harness.accounts.setup_first_admin("alice", "local-test-password")
    svc = app.state.harness.sessions
    store = svc.store
    sid = svc.create("alice", title="运行中异步回执测试")["id"]
    turn_id = "turn-running-1"
    store.record_turn("alice", sid, turn_id, user_text="整理材料")

    injected: list[str] = []

    class _FakeRuntime:
        def supplement(self, session_id, text, *, input_id=None):
            injected.append(text)
            return {"state": "delivered"}

    svc._running[sid] = turn_id
    svc._active_runtimes[sid] = _FakeRuntime()
    svc._pending_supplements[turn_id] = []

    display = SessionService._async_receipt_display("外部审批")
    model_note = SessionService._async_receipt_model_note("外部审批", "req_9911", "rcpt_8822")
    res = svc.supplement(
        "alice",
        sid,
        turn_id,
        model_note,
        display_text=display,
        source="work_relay",
    )

    assert res["ok"] is True
    assert len(injected) == 1
    assert "req_9911" in injected[0] and "rcpt_8822" in injected[0]
    assert "请先读取最新回执原文" in injected[0]

    # Persisted chat message must only contain the clean human display text and work_relay source.
    msgs = store.get("alice", sid)["messages"]
    sup_msg = msgs[-1]
    assert sup_msg["body"]["text"] == display
    assert sup_msg["body"]["source"] == "work_relay"
    assert "rcpt_8822" not in sup_msg["body"]["text"]
    assert "req_9911" not in sup_msg["body"]["text"]
    assert "请先读取最新回执原文" not in sup_msg["body"]["text"]

    # Turn event must also stay clean for live supplement chips.
    turn_events = store.get_turn("alice", sid, turn_id, 0)["events"]
    sup_ev = [e for e in turn_events if e["type"] == "supplement_user"][-1]
    assert sup_ev["data"]["text"] == display
    assert sup_ev["data"]["source"] == "work_relay"
    assert "rcpt_8822" not in sup_ev["data"]["text"]

    # Async receipt notification must hide raw IDs in human body while keeping structured fields.
    store.record_async_receipt_notification("alice", sid, "demo", "ord-1", "approval", "外部审批", "req_9911", "rcpt_8822")
    notifs = [n for n in svc.notifications("alice")["items"] if n["kind"] == "async_receipt"]
    assert len(notifs) == 1
    assert notifs[0]["request_id"] == "req_9911"
    assert notifs[0]["receipt_id"] == "rcpt_8822"
    assert "req_9911" not in notifs[0]["body"]
    assert "rcpt_8822" not in notifs[0]["body"]
    assert "外部审批" in notifs[0]["body"]
