"""Regression and acceptance tests for 2026-12-31v3 (v0.4.6 pilot findings closure)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import time
import types

import pytest
from starlette.testclient import TestClient

from pulla.harness.bindings import _work_tools
from pulla.harness.prompts import BUILDER_RESIDENT, COMMON_DISCIPLINE, CONNECTOR_MISSION
from pulla.mcp_server.orders import order_card
from pulla.server.app import create_app
from pulla.sessions.service import _extract_produced_files, _scan_recent_workspace_files
from pulla.work.errors import Blocked
from pulla.work.file_contract import missing_files, overlapping_file_declarations, sample_names
from pulla.work.outcome import archive_label, skill_completion
from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec
from pulla.work.registry import Registry
from pulla.work.sealed_runner import _Reply
from pulla.work.service import WorkService


class _HttpStatusAction:
    sync_receipt = True

    def __init__(self, *, execute_status: int = 200, execute_body=None, reconcile_status: int = 200, reconcile_body=None):
        self.execute_status = execute_status
        self.execute_body = execute_body if execute_body is not None else {"ok": execute_status < 400}
        self.reconcile_status = reconcile_status
        self.reconcile_body = reconcile_body if reconcile_body is not None else {"ok": True}

    def prepare(self, doc: dict, proposal: dict) -> dict:
        return {"summary": str((proposal or {}).get("summary") or "写入外部系统"), "target": "crm", "after": dict(proposal or {})}

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        raw = self.execute_body
        reply = _Reply(
            raw=raw,
            http_status=self.execute_status,
            body=str(raw).encode("utf-8"),
            mime="application/json",
            filename=None,
            binary=False,
            truncated=False,
            source="http_declarative",
        )
        return ActionResult("received", request, reply)

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        raw = self.reconcile_body
        reply = _Reply(
            raw=raw,
            http_status=self.reconcile_status,
            body=str(raw).encode("utf-8"),
            mime="application/json",
            filename=None,
            binary=False,
            truncated=False,
            source="http_declarative",
        )
        return ActionResult("received", request, reply)


def test_1_1_protocol_error_archive_honesty_and_wl9104_reconciled_200(tmp_path: Path):
    """1.1: Adopted HTTP 403 triggers outcome.flags=['protocol_error'] & external_error_count=1;
    historical unadopted 503 followed by adopted 200 (WL-9104) stays clean."""
    crm_403 = _HttpStatusAction(execute_status=403, execute_body={"error": "forbidden", "detail": "action invalid"})
    crm_503_then_200 = _HttpStatusAction(
        execute_status=503,
        execute_body={"error": "upstream unavailable"},
        reconcile_status=200,
        reconcile_body={"status": "recorded", "crm_id": "CRM-9104"},
    )
    pack_403 = BusinessPack(
        kind="crm_403_pack",
        title="CRM 跟进写回（403）",
        domain="sales",
        slots=(
            SlotSpec(id="write_crm", label="写 CRM 跟进", description="写入 CRM", kind="action", handler="crm_write", expected_files=("any_file",)),
        ),
        routes=(Route(id="std", label="标准路线", steps=("write_crm",)),),
        goals={"std": "写回并归档"},
        actions={"write_crm": crm_403},
        step_actions={"write_crm": {"crm_write": crm_403}},
    )
    pack_wl9104 = BusinessPack(
        kind="wl9104_pack",
        title="WL-9104 重查200",
        domain="ops",
        slots=(
            SlotSpec(id="write_crm", label="写外部系统", description="写入", kind="action", handler="crm_write", expected_files=("any_file",)),
        ),
        routes=(Route(id="std", label="标准路线", steps=("write_crm",)),),
        goals={"std": "写回并归档"},
        actions={"write_crm": crm_503_then_200},
        step_actions={"write_crm": {"crm_write": crm_503_then_200}},
    )
    reg = Registry([pack_403, pack_wl9104])
    svc = WorkService(tmp_path, reg)

    # Case A: CRM returns HTTP 403 -> adopted and archived -> outcome.flags includes "protocol_error".
    o1 = svc.open("alice", "crm_403_pack", "20号补测 CRM 403", {"route": "std", "goal": "std"}, approved_goal="std")
    oid1 = o1["order_id"]
    p1 = svc.prepare_action("alice", "crm_403_pack", oid1, "write_crm", {"summary": "补记跟进"})
    s1 = svc.submit_action("alice", "crm_403_pack", oid1, "write_crm", token=p1["token"], user_confirmed=True)
    rcpt_403 = s1["receipt"]["receipt_id"]
    svc.complete_step(
        "alice",
        "crm_403_pack",
        oid1,
        "write_crm",
        summary="CRM 返回 HTTP 403（未写入），已留存失败回执原件。",
        receipt_ids=[rcpt_403],
    )
    v1 = svc.read("alice", "crm_403_pack", oid1)
    assert v1["goal_met"] is True
    assert "protocol_error" in v1["outcome"]["flags"]
    assert "含协议错误回执" in archive_label(v1["outcome"])
    assert archive_label(v1["outcome"]) != "已交付 · 已归档"
    assert skill_completion(v1) == 2
    assert v1["external_write_count"] == 1
    assert v1["external_error_count"] == 1

    # MCP top-level card surfaces both outcome.flags and external_error_count.
    fake_ctx = types.SimpleNamespace(base="https://pulla.local", actor="alice", ledger=None,
                                     board=types.SimpleNamespace(with_updates=lambda *a, **kw: None))
    mcp_card = order_card(fake_ctx, v1)
    assert "protocol_error" in mcp_card["outcome"]["flags"]
    assert mcp_card["external_error_count"] == 1
    assert mcp_card["external_write_count"] == 1

    # Case B (WL-9104): First execute gets HTTP 503 (unadopted), reconcile on SAME request_id gets HTTP 200 -> adopt ONLY 200!
    o2 = svc.open("alice", "wl9104_pack", "WL-9104 503后查实200", {"route": "std", "goal": "std"}, approved_goal="std")
    oid2 = o2["order_id"]
    p2 = svc.prepare_action("alice", "wl9104_pack", oid2, "write_crm", {"summary": "首次写入"})
    s2 = svc.submit_action("alice", "wl9104_pack", oid2, "write_crm", token=p2["token"], user_confirmed=True)
    req_id = s2["receipt"]["request_id"]
    assert s2["receipt"]["http_status"] == 503
    rec = svc.reconcile("alice", "wl9104_pack", oid2, "write_crm", request_id=req_id)
    rcpt_200 = rec["receipt"]["receipt_id"]
    assert rec["receipt"]["http_status"] == 200
    svc.complete_step(
        "alice",
        "wl9104_pack",
        oid2,
        "write_crm",
        summary="按原请求号核对已确认 HTTP 200 落账（CRM-9104）。",
        receipt_ids=[rcpt_200],
    )
    v2 = svc.read("alice", "wl9104_pack", oid2)
    assert v2["goal_met"] is True
    assert "protocol_error" not in v2["outcome"]["flags"]
    assert v2["external_error_count"] == 0
    assert archive_label(v2["outcome"]) == "已交付 · 已归档"
    assert skill_completion(v2) == 1


def test_1_2_strict_one_to_one_file_contract_and_publish_overlap_warning(tmp_path: Path):
    """1.2: Each independent file satisfies at most one expected_files slot; publish audit warns on overlaps."""
    expected = ["*.xlsx|*.xls", "*.csv", "门店更正.csv"]

    # Only 2 files submitted: 门店更正.csv matches the exact slot, leaving *.csv missing!
    two_files = [{"filename": "汇总.xlsx"}, {"filename": "门店更正.csv"}]
    assert missing_files(expected, two_files) == ["*.csv"]

    # Adding a 3rd independent CSV satisfies all 3 slots.
    three_files = [*two_files, {"filename": "底单.csv"}]
    assert missing_files(expected, three_files) == []

    # Duplicate any_file slots require distinct real originals.
    assert missing_files(["any_file", "any_file"], [{"filename": "a.txt"}]) == ["any_file"]
    assert missing_files(["any_file", "any_file"], [{"filename": "a.txt"}, {"filename": "b.txt"}]) == []
    assert missing_files(["any_file"], [{"filename": "summary.md", "generated_summary": True}]) == ["any_file"]

    # Storage collision suffix cannot satisfy a second exact filename.
    assert missing_files(
        ["res.json", "res-2.json"],
        [{"filename": "res.json"}, {"filename": "res-2.json", "original_filename": "res.json"}],
    ) == ["res-2.json"]

    # sample_names produces 1-to-1 distinct valid samples for rehearsal.
    samples_three = sample_names(expected, "step1")
    assert len(samples_three) == 3
    assert missing_files(expected, [{"filename": n} for n in samples_three]) == []

    samples_any = sample_names(["any_file", "any_file"], "step2")
    assert len(samples_any) == 2 and len(set(samples_any)) == 2
    assert missing_files(["any_file", "any_file"], [{"filename": n} for n in samples_any]) == []

    # Overlap detector catches *.csv vs 门店更正.csv, while non-overlapping sets stay clean.
    overlaps = overlapping_file_declarations(expected)
    assert ("*.csv", "门店更正.csv") in overlaps
    assert overlapping_file_declarations(["*.xlsx", "*.csv", "说明.md"]) == []

    # Real template publish audit emits non-blocking expected_files_overlap warning without blocking publish!
    app = create_app(tmp_path / "app_overlap", include_issue_triage=False)
    app.state.harness.accounts.setup_first_admin("alice", "local-test-password")
    draft_body = {
        "kind": "overlap_demo",
        "title": "重叠文件测试模板",
        "domain": "finance",
        "slots": [
            {
                "id": "deliver",
                "label": "提交三份核算材料",
                "description": "交齐三份文件",
                "kind": "delivery",
                "expected_files": expected,
            }
        ],
        "routes": [{"id": "std", "label": "标准路线", "steps": ["deliver"], "confirm": []}],
        "goals": {"std": "归档"},
    }
    created = app.state.templates.create("alice", title="重叠文件测试模板")
    detail = app.state.templates.save_draft("alice", created["id"], draft_body)
    audit = detail["audit"]
    assert audit["ok"] is True
    overlap_warns = [w for w in audit["warnings"] if w.get("code") == "expected_files_overlap"]
    assert len(overlap_warns) == 1
    assert "不同独立文件" in overlap_warns[0]["message"]


def test_1_3_explicit_human_skip_for_required_step_never_auto_skipped(tmp_path: Path):
    """1.3: Non-optional step cannot be skipped without allow_required + reason and is NEVER auto-skipped in full_auto;
    human confirmation skips it with audit trail and lets downstream steps finish."""
    crm_ok = _HttpStatusAction(execute_status=200, execute_body={"crm_id": "CRM-20-OK"})
    pack = BusinessPack(
        kind="purchase_rush",
        title="紧急插单采购与CRM跟进",
        domain="procurement",
        slots=(
            SlotSpec(id="verify", label="核实需求", description="核实", kind="delivery", expected_files=("verify.md",)),
            SlotSpec(id="reserve", label="ERP 留货", description="留货", kind="delivery", expected_files=("reserve.md",)),
            SlotSpec(id="rfq_draft", label="保存询价草稿", description="询价", kind="delivery", optional=False, expected_files=("rfq.md",)),
            SlotSpec(id="opt_note", label="可选补充", description="可选", kind="delivery", optional=True, expected_files=("opt.md",)),
            SlotSpec(id="write_crm", label="写 CRM 跟进", description="写CRM", kind="action", handler="crm_write", expected_files=("any_file",)),
            SlotSpec(id="final_note", label="交核对说明", description="核对", kind="delivery", expected_files=("check.md",)),
        ),
        routes=(Route(id="std", label="标准路线", steps=("verify", "reserve", "rfq_draft", "opt_note", "write_crm", "final_note")),),
        goals={"std": "完成留货与CRM跟进"},
        actions={"write_crm": crm_ok},
        step_actions={"write_crm": {"crm_write": crm_ok}},
    )
    reg = Registry([pack])
    app = create_app(tmp_path, registry=reg, include_issue_triage=False)
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("alice", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("alice")})
    work = app.state.work

    sid = client.post("/api/sessions", json={"title": "20号采购插单"}).json()["id"]
    card = app.state.harness.sessions.workbench.preview("alice", sid, "purchase_rush", "紧急插单", {"route": "std", "goal": "std"})
    order = app.state.harness.sessions.workbench.open("alice", sid, card["id"])
    oid = order["order_id"]

    # Complete steps 1 & 2 -> current step is now rfq_draft (required!).
    for step_id, fname in (("verify", "verify.md"), ("reserve", "reserve.md")):
        sha = work.put_artifact("alice", "purchase_rush", oid, b"ok")["sha256"]
        work.put("alice", "purchase_rush", oid, step_id, {"summary": "已完成"}, [{"filename": fname, "sha256": sha}])

    # 1. Direct skip without allow_required is still blocked.
    with pytest.raises(Blocked):
        work.skip("alice", "purchase_rush", oid, "rfq_draft", "缺口为0")
    # 2. Direct skip with allow_required=True but blank reason is blocked.
    with pytest.raises(Blocked):
        work.skip("alice", "purchase_rush", oid, "rfq_draft", "   ", allow_required=True)

    # 3. Under full_auto (authorize_dispatch -> True), Agent calling SkipWorkStep on required step MUST NOT auto-skip!
    @contextmanager
    def _always_full_auto():
        yield True

    tools = {
        t.name: t
        for t in _work_tools(
            work,
            "alice",
            "purchase_rush",
            oid,
            board=app.state.harness.sessions.workbench,
            session_id=sid,
            authorize_dispatch=_always_full_auto,
        )
    }
    skip_card = tools["SkipWorkStep"].handler({"step": "rfq_draft", "reason": "ERP 预留 40 件已完全满足需求，缺口为 0"})
    assert skip_card["type"] == "skip"
    assert skip_card["step"] == "rfq_draft"
    assert skip_card["required_step"] is True
    cur_view = work.read("alice", "purchase_rush", oid)
    assert next(s for s in cur_view["steps"] if s["id"] == "rfq_draft")["state"] == "todo"

    # 4. Human explicitly confirms skipping the required step via HTTP endpoint with allow_required=True.
    skip_resp = client.post(
        f"/api/work/purchase_rush/{oid}/steps/rfq_draft/skip",
        json={
            "session_id": sid,
            "revision": skip_card["revision"],
            "reason": skip_card["reason"],
            "allow_required": True,
        },
    )
    assert skip_resp.status_code == 200, skip_resp.text
    after_skip = work.read("alice", "purchase_rush", oid)
    rfq_row = next(s for s in after_skip["steps"] if s["id"] == "rfq_draft")
    assert rfq_row["state"] == "skipped"
    assert "缺口为 0" in rfq_row["skip_reason"]
    # Audit history records required_override=True.
    hist = work.history("alice", "purchase_rush", oid, limit=10)
    assert any(h.get("action") == "skipped" and h.get("stage") == "rfq_draft" and h.get("required_override") is True for h in hist)

    # 5. Optional step under full_auto STILL auto-skips cleanly!
    auto_opt = tools["SkipWorkStep"].handler({"step": "opt_note", "reason": "无需额外补充"})
    assert auto_opt.get("type") != "skip"
    assert next(s for s in auto_opt["steps"] if s["id"] == "opt_note")["state"] == "skipped"

    # 6. Downstream write_crm and final_note proceed normally and archive with outcome.flags containing "skipped".
    prep = work.prepare_action("alice", "purchase_rush", oid, "write_crm", {"summary": "已同步CRM留货结论"})
    sub = work.submit_action("alice", "purchase_rush", oid, "write_crm", token=prep["token"], user_confirmed=True)
    work.complete_step("alice", "purchase_rush", oid, "write_crm", summary="已写CRM", receipt_ids=[sub["receipt"]["receipt_id"]])
    sha_end = work.put_artifact("alice", "purchase_rush", oid, b"done")["sha256"]
    work.put("alice", "purchase_rush", oid, "final_note", {"summary": "留货满足需求，已写CRM归档"}, [{"filename": "check.md", "sha256": sha_end}])

    final_view = work.read("alice", "purchase_rush", oid)
    assert final_view["goal_met"] is True
    assert "skipped" in final_view["outcome"]["flags"]


def test_2_and_3_3_prompts_discipline_and_produced_files_filtering(tmp_path: Path):
    """2.1/2.2 prompt discipline present + 3.3 produced_files excludes uploads/imports/temp scripts."""
    assert "独立交叉复核" in COMMON_DISCIPLINE
    assert "正文逐字对齐落盘文件" in COMMON_DISCIPLINE
    assert "结论先行" in COMMON_DISCIPLINE
    assert "禁止自行猜测中文常量" in BUILDER_RESIDENT
    assert "避免重复写入" in CONNECTOR_MISSION and "409" not in CONNECTOR_MISSION

    ws = tmp_path / "ws"
    (ws / "uploads").mkdir(parents=True)
    (ws / "imports").mkdir(parents=True)
    (ws / "__pycache__").mkdir(parents=True)

    since = time.time() - 1.0
    (ws / "uploads" / "来件.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (ws / "imports" / "abc123-历史底稿.xlsx").write_bytes(b"old")
    (ws / "calc.py").write_text("print(1)\n", encoding="utf-8")
    (ws / "work.tmp").write_text("tmp", encoding="utf-8")
    (ws / "__pycache__" / "calc.cpython-311.pyc").write_bytes(b"pyc")
    (ws / "核算明细.csv").write_text("store,net\nS1,100\n", encoding="utf-8")

    scanned = _scan_recent_workspace_files(ws, since)
    assert scanned == ["核算明细.csv"]

    assert _extract_produced_files("Write", {"file_path": "calc.py"}) == []
    assert _extract_produced_files("Write", {"file_path": "uploads/来件.csv"}) == []
    assert _extract_produced_files("Write", {"file_path": "imports/abc-old.csv"}) == []
    assert _extract_produced_files("RestoreWorkFile", {"filename": "old.xlsx"}) == []
    assert _extract_produced_files("Write", {"file_path": "核算明细.csv"}) == ["核算明细.csv"]
    assert _extract_produced_files("PutWorkSlot", {"workspace_files": ["uploads/来件.csv", "calc.py", "最终汇报.xlsx"]}) == ["最终汇报.xlsx"]


def test_v4_p1_2_reject_duplicate_filenames_in_put_and_workspace_files(tmp_path: Path):
    """v4 P1-2: Submitting duplicate filenames in one step (via files, uploads, or workspace_files)
    is rejected across WorkService.put() and built-in assistant PutWorkSlot."""
    pack = BusinessPack(
        kind="three_files_pack",
        title="三文件核算归档",
        domain="finance",
        slots=(
            SlotSpec(
                id="deliver",
                label="提交三份原件",
                description="汇总表 + 底单 + 门店更正",
                kind="delivery",
                expected_files=("*.xlsx|*.xls", "*.csv", "门店更正.csv"),
            ),
        ),
        routes=(Route(id="std", label="标准路线", steps=("deliver",)),),
        goals={"std": "归档"},
    )
    reg = Registry([pack])
    app = create_app(tmp_path, registry=reg, include_issue_triage=False)
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("alice", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("alice")})
    work = app.state.work

    sid = client.post("/api/sessions", json={"title": "三文件防重测"}).json()["id"]
    card = app.state.harness.sessions.workbench.preview("alice", sid, "three_files_pack", "三文件", {"route": "std", "goal": "std"})
    oid = app.state.harness.sessions.workbench.open("alice", sid, card["id"])["order_id"]

    sha_xlsx = work.put_artifact("alice", "three_files_pack", oid, b"xlsx-bytes")["sha256"]
    sha_fix = work.put_artifact("alice", "three_files_pack", oid, b"fix-csv-bytes")["sha256"]
    sha_base = work.put_artifact("alice", "three_files_pack", oid, b"base-csv-bytes")["sha256"]

    # 1. WorkService.put with duplicate (filename, sha256) in files must be rejected!
    with pytest.raises(ValueError, match="同一步骤不能重复提交同名文件"):
        work.put(
            "alice",
            "three_files_pack",
            oid,
            "deliver",
            {"summary": "试图复用同一份更正表"},
            [
                {"filename": "汇总.xlsx", "sha256": sha_xlsx},
                {"filename": "门店更正.csv", "sha256": sha_fix},
                {"filename": "门店更正.csv", "sha256": sha_fix},
            ],
        )

    # 2. WorkService.put mixing files + uploads with the same basename must be rejected!
    with pytest.raises(ValueError, match="同一步骤不能重复提交同名文件"):
        work.put(
            "alice",
            "three_files_pack",
            oid,
            "deliver",
            {"summary": "files与uploads同名冲突"},
            [
                {"filename": "汇总.xlsx", "sha256": sha_xlsx},
                {"filename": "门店更正.csv", "sha256": sha_fix},
            ],
            uploads={"sub/门店更正.csv": b"another-copy"},
        )

    # 3. Built-in assistant PutWorkSlot tool with duplicate workspace_files (same path OR different dir same basename) must fail!
    ws = app.state.harness.sessions.workspace("alice", sid)
    ws.write("汇总.xlsx", b"xlsx-bytes")
    ws.write("a/门店更正.csv", b"fix-csv-1")
    ws.write("b/门店更正.csv", b"fix-csv-2")
    ws.write("底单.csv", b"base-csv-bytes")

    tools = {
        t.name: t
        for t in _work_tools(
            work,
            "alice",
            "three_files_pack",
            oid,
            board=app.state.harness.sessions.workbench,
            session_id=sid,
        )
    }
    with pytest.raises(ValueError, match="同一步骤不能重复提交同名文件"):
        tools["PutWorkSlot"].handler({
            "slot": "deliver",
            "data": {"summary": "同路径重提"},
            "workspace_files": ["汇总.xlsx", "a/门店更正.csv", "a/门店更正.csv"],
        })
    with pytest.raises(ValueError, match="同一步骤不能重复提交同名文件"):
        tools["PutWorkSlot"].handler({
            "slot": "deliver",
            "data": {"summary": "不同目录同名重提"},
            "workspace_files": ["汇总.xlsx", "a/门店更正.csv", "b/门店更正.csv"],
        })

    # 4. Three distinct independent files succeed cleanly and archive!
    ok_res = work.put(
        "alice",
        "three_files_pack",
        oid,
        "deliver",
        {"summary": "三份独立原件交齐"},
        [
            {"filename": "汇总.xlsx", "sha256": sha_xlsx},
            {"filename": "门店更正.csv", "sha256": sha_fix},
            {"filename": "底单.csv", "sha256": sha_base},
        ],
    )
    assert ok_res["goal_met"] is True


def test_v4_p2_1_sample_names_order_independent_and_rejects_impossible_duplicates():
    """v4 P2-1: sample_names handles exact-alternative clauses independent of ordering and rejects impossible exact duplicates."""
    for expected in (
        ["a.csv|b.csv", "a.csv"],
        ["a.csv", "a.csv|b.csv"],
        ["a.csv|b.csv", "b.csv|c.csv", "a.csv"],
        ["a.csv|*.csv", "a.csv"],
    ):
        samples = sample_names(expected, "s")
        assert len(samples) == len(expected)
        assert len({n.lower() for n in samples}) == len(expected)
        assert missing_files(expected, [{"filename": n} for n in samples]) == []

    # Two identical rigid exact filenames cannot be satisfied by distinct files -> clear ValueError (no broken a-2.csv).
    with pytest.raises(ValueError, match="重复精确文件名"):
        sample_names(["a.csv", "a.csv"], "s")
