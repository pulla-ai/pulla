"""Regressions from the December handoff exercise, using only synthetic originals."""
import hashlib
import io
import sqlite3

import openpyxl
import pytest

from pulla.container.files_worker import preview
from pulla.work.archive import read_text_page


def workbook(n=205, width=41):
    # Streaming exports omit dimension metadata, even when the sheet is large.
    wb = openpyxl.Workbook(write_only=True)
    wb.create_sheet("Index").append(["Reference"])
    ws = wb.create_sheet("Transactions")
    for i in range(1, n + 1):
        ws.append([f"TX-{i}"] + [None] * (width - 2) + [f"Ref {i}"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def archived(body, **options):
    with sqlite3.connect(":memory:") as db:
        sha = hashlib.sha256(body).hexdigest()
        db.execute("CREATE TABLE artifact(work_id,sha,bytes)")
        db.execute("INSERT INTO artifact VALUES (?,?,?)", ("order", sha, body))
        return read_text_page(db, "order", sha, filename="bank.xlsx", **options)


@pytest.mark.parametrize("n", [199, 200, 201, 205])
@pytest.mark.parametrize("width", [40, 41])
def test_sheet_unknown_dimensions(tmp_path, n, width):
    body = workbook(n, width)
    path = tmp_path / "bank.xlsx"
    path.write_bytes(body)
    for page in (archived(body, sheet=1), preview(path, {"sheet": 1})):
        assert page["truncated"] is (n > 201 or width > 40)
        assert len(page["rows"]) == min(n, 201)
        assert len(page["rows"][0]) == 40
        assert page["next_offset"] == (201 if n > 201 else None)
        assert page["next_column"] == (40 if width > 40 else None)


def test_sheet_region_and_search():
    body = workbook()
    page = archived(body, sheet=1, offset=201)
    assert page["rows"][-1][0] == "TX-205" and page["next_offset"] is None
    page = archived(body, sheet=1, offset=204, column=40)
    assert page["rows"] == [["Ref 205"]] and page["row_numbers"] == [205]
    page = archived(body, sheet=1, find="ref 205", column_limit=1)
    assert page["rows"] == [["TX-205"]] and page["row_numbers"] == [205]
    assert page["truncated"] and page["next_column"] == 1


def source_pack(gate=None, names=("oms", "erp", "crm")):
    from pulla.templates.forge import Forge
    from pulla.work import Conflict, HandlerRegistry
    from pulla.work.declaration import load_pack
    from pulla.work.sealed_runner import _Reply

    slot = {"id": "proof", "kind": "capture", "label": "交叉核对", "description": "收齐三方记录",
            "expected_files": [s + ".json" for s in names],
            "capabilities": [{"handler": s, "title": "查单", "kind": "capture"} for s in names]}
    body = {"kind": "parallel_read", "title": "查单", "slots": [slot], "goals": {"full": "交接"},
            "routes": [{"id": "full", "steps": ["proof"]}]}

    class Read:
        resolve_inputs = True

        def __init__(self, name):
            self.spec = Forge.output_spec(body, name, {"connector_tool": name + ".check", "output_file": name + ".json"})

        def capture(self, doc, proposal=None):
            if gate:
                gate.wait(timeout=4)
            if proposal and "unavailable" in proposal:
                raise Conflict("source offline")
            reply = _Reply({"isError": True, "ok": False, "status": "failed", "data": []}, http_status=200,
                           source="mcp_sealed" if self.spec["connector_tool"] == "erp.check" else None)
            reply.effective_inputs, reply.field_sources = proposal or {}, {}
            return reply

    handlers = HandlerRegistry()
    for name in names:
        handlers.register_capture(name, Read(name))
    return load_pack(body, handlers=handlers)


def sources(tmp_path, gate=None):
    from pulla.work import Registry, WorkService

    pack = source_pack(gate)
    work = WorkService(tmp_path / "work", Registry([pack]))
    order = work.open("alice", pack.kind, "核对订单", {"goal": "full"}, approved_goal="full")
    return work, ("alice", pack.kind, order["order_id"], "proof"), order["revision"]


def test_read_group_preserves_source_and_envelope(tmp_path):
    from threading import Barrier
    work, args, revision = sources(tmp_path, Barrier(3))
    assert work.read(*args[:3])["steps"][0]["ready_reads"] == [{"handler": h} for h in ("oms", "erp", "crm")]
    received = work.capture(*args, reads=[{"handler": h} for h in ["crm", "erp", "oms"]], revision=revision)
    assert received["revision"] == revision + 1
    assert "ready_reads" not in received["steps"][0]
    receipts = received["steps"][0]["receipts"]
    assert [f["files"][0]["filename"] for f in receipts] == ["crm.json", "erp.json", "oms.json"]
    assert [f.get("protocol_error", False) for f in receipts] == [False, True, False]
    assert all(r["raw_body"]["isError"] and r["connector_tool"] == r["handler"] + ".check" for r in receipts)
    ids = [item["receipt_id"] for item in received["read_results"]]
    done = work.complete_step(*args, revision=received["revision"], receipt_ids=ids, summary="ERP 工具报错，无法确认库存")
    assert done["goal_met"] and "无法确认库存" in done["result_summary"]
    assert len(done["result_sources"]) == 3


def test_partial_reads_and_newer_same_query(tmp_path):
    from pulla.templates.forge import Forge
    from pulla.work import Conflict, HandlerRegistry, Registry, WorkService
    from pulla.work.declaration import load_pack
    from pulla.work.sealed_runner import _Reply

    work, args, revision = sources(tmp_path)
    group = work.capture(*args, reads=[{"handler": "erp", "proposal": {"unavailable": True}}, {"handler": "oms"}])
    assert group["read_results"][0]["error"] == "source offline"
    old = group["read_results"][1]["receipt_id"]
    with pytest.raises(Conflict):
        work.capture(*args, reads=[{"handler": "write"}])
    with pytest.raises(Conflict):
        work.capture(*args, reads=[{"handler": "oms"}], revision=revision)
    different = work.capture(*args, handler_name="oms", proposal={"id": "other"})
    assert not different["steps"][0]["receipts"][0].get("newer_receipt_id")
    # Identical body on re-read does NOT mark newer_receipt_id or block adoption (M10).
    identical = work.capture(*args, handler_name="oms")
    assert not identical["steps"][0]["receipts"][0].get("newer_receipt_id")
    stage = work.put(*args, revision=identical["revision"], receipt_ids=[old], keep_open=True,
                     data={"summary": "同内容重查可直接沿用旧回执"})
    assert not stage["goal_met"] and "同内容重查" in stage["result_summary"]

    # Dynamic source: protocol errors / 503 / truncated re-reads never block an intact 200 read,
    # whereas a valid newer read with changed sha256 requires confirm_stale_receipt=True (note optional).
    replies = [
        _Reply({"balance": 100}, http_status=200),
        _Reply({"error": "upstream 503"}, http_status=503),
        _Reply({"isError": True, "content": [{"text": "tool err"}]}, http_status=200, source="mcp_sealed"),
        _Reply({"balance": 100, "partial": True}, http_status=200, truncated=True),
        _Reply({"balance": 200}, http_status=200),
    ]
    slot = {"id": "proof", "kind": "capture", "label": "查余额", "description": "查余额",
            "expected_files": ["bal.json"], "capabilities": [{"handler": "bal", "title": "查余额", "kind": "capture"}]}
    body = {"kind": "dynamic_read", "title": "查余额", "slots": [slot], "goals": {"full": "完成"},
            "routes": [{"id": "full", "steps": ["proof"]}]}

    class DynamicRead:
        resolve_inputs = True
        spec = Forge.output_spec(body, "bal", {"connector_tool": "erp.bal", "output_file": "bal.json"})

        def capture(self, doc, proposal=None):
            reply = replies.pop(0)
            reply.effective_inputs, reply.field_sources = proposal or {}, {}
            return reply

    handlers = HandlerRegistry()
    handlers.register_capture("bal", DynamicRead())
    svc = WorkService(tmp_path / "work2", Registry([load_pack(body, handlers=handlers)]))
    order = svc.open("alice", "dynamic_read", "查余额", {"goal": "full"}, approved_goal="full")
    dargs = ("alice", "dynamic_read", order["order_id"], "proof")
    r0 = svc.capture(*dargs, handler_name="bal")
    first_id = r0["receipt"]["receipt_id"]
    # 503, MCP protocol_error, and truncated newer reads must NOT flag newer_receipt_id on r0.
    for _ in range(3):
        cur = svc.capture(*dargs, handler_name="bal")
        assert not cur["steps"][0]["receipts"][0].get("newer_receipt_id")
    # Valid 200 with changed body flags newer_receipt_id and requires confirm_stale_receipt=True.
    changed = svc.capture(*dargs, handler_name="bal")
    assert changed["steps"][0]["receipts"][0]["newer_receipt_id"] == changed["receipt"]["receipt_id"]
    with pytest.raises(Conflict, match="confirm_stale_receipt=true"):
        svc.put(*dargs, revision=changed["revision"], receipt_ids=[first_id], keep_open=True)
    # Passing confirm_stale_receipt=True WITHOUT stale_receipt_note succeeds (note is optional).
    adopted = svc.put(*dargs, revision=changed["revision"], receipt_ids=[first_id], keep_open=True,
                      confirm_stale_receipt=True, data={"summary": "沿用初始读数"})
    assert adopted["steps"][0]["stale_receipt_adopted"] is True
    assert adopted["steps"][0]["stale_receipt_note"] == ""

    # A -> B -> A: when the latest valid read restores A's sha256, r1(A) is NOT flagged by intermediate r2(B).
    replies[:] = [
        _Reply({"balance": 100}, http_status=200),
        _Reply({"balance": 200}, http_status=200),
        _Reply({"balance": 100}, http_status=200),
    ]
    order2 = svc.open("alice", "dynamic_read", "A-B-A 恢复测试", {"goal": "full"}, approved_goal="full")
    dargs2 = ("alice", "dynamic_read", order2["order_id"], "proof")
    r_a1 = svc.capture(*dargs2, handler_name="bal")["receipt"]["receipt_id"]
    r_b = svc.capture(*dargs2, handler_name="bal")["receipt"]["receipt_id"]
    after_a2 = svc.capture(*dargs2, handler_name="bal")
    r_a2 = after_a2["receipt"]["receipt_id"]
    by_id = {r["receipt_id"]: r for r in after_a2["steps"][0]["receipts"]}
    assert not by_id[r_a1].get("newer_receipt_id")
    assert by_id[r_b].get("newer_receipt_id") == r_a2
    # Adopting r_a1 succeeds directly without confirm_stale_receipt because the latest valid read matches it.
    done_aba = svc.put(*dargs2, revision=after_a2["revision"], receipt_ids=[r_a1], data={"summary": "已恢复原值"})
    assert done_aba["goal_met"] is True


def test_sixteen_owners_keep_originals_separate(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pulla.work import Missing

    work, (_, kind, _, step), _ = sources(tmp_path)
    start = Barrier(16)

    def handle(i):
        owner = f"staff{i}"
        start.wait(timeout=12)
        opened = work.open(owner, kind, owner, {"goal": "full"}, approved_goal="full")
        oid = opened["order_id"]
        args = (owner, kind, oid, step)
        start.wait(timeout=12)
        received = work.capture(*args, reads=[{"handler": name, "proposal": {"id": owner}}
                                             for name in ("oms", "erp", "crm")], revision=opened["revision"])
        ids = [r["receipt_id"] for r in received["read_results"]]
        done = work.complete_step(*args, revision=received["revision"], receipt_ids=ids, summary=owner)
        assert done["goal_met"] and owner in done["result_summary"]
        assert {r["effective_inputs"]["id"] for r in done["steps"][0]["receipts"]} == {owner}
        with pytest.raises(Missing):
            work.read("staff" + str((i + 1) % 16), kind, oid)
        return oid

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert len(set(pool.map(handle, range(16)))) == 16


def test_credential_trial_preserves_real_files(tmp_path):
    from types import SimpleNamespace as NS

    from pulla.server.builder import run_trial
    from pulla.work import HandlerRegistry

    calls = []
    slots = [{"id": f"proof{i}", "kind": "delivery", "label": "交原件", "description": "补充说明",
              "expected_files": [name]} for i, name in enumerate(("a.txt", "b.txt", "c.txt", "gap.md"))]
    body = {"kind": "trial_files", "title": "联调", "slots": slots, "goals": {"full": "核对"},
            "routes": [{"id": "full", "steps": [s["id"] for s in slots]}]}
    templates = NS(access=NS(require_connector_admin=calls.append), get=lambda *_: {"draft": {"body": body}},
                   forge=NS(registry=lambda *_: HandlerRegistry()))
    board = NS(templates=templates, app=NS(data_dir=tmp_path))
    order = run_trial(board, "admin", "tid", {})
    for s in slots:
        name = s["expected_files"][0]
        order = run_trial(board, "admin", "tid", {"order_id": order["order_id"], "op": "deliver",
                         "step": s["id"], "data": {"summary": "核对中"},
                         "files": [{"filename": name, "content_text": "original " + name}]})
    assert order["goal_met"] and calls == ["admin"] * 5
    assert order["steps"][-1]["files"][0]["sha256"] == hashlib.sha256(b"original gap.md").hexdigest()
