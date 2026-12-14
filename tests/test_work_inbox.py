"""End-to-end checks for the employee-facing work inbox and recovery paths."""
import threading
import time

import pytest

from pulla.harness.prompts import format_catalogue, work_context_block
from pulla.work.declaration import load_pack
from pulla.work.file_contract import missing_files, sample_names, valid_declaration
from pulla.work.outcome import skill_completion
from test_cross_account_handoff import _setup, _ok, _open, _session


def _draft(board, sid, index, **extra):
    return board.card("alice", sid, "OpenWork", {
        "kind": "issue_triage", "intent": f"汀桥 DZ-{index} 退货补差",
        "scope": {"ticket_id": f"INC-{index}"}, **extra,
    })


def test_batch_independent_cards_rejection_retry_and_private_lookup(tmp_path, backend):
    app, _, alice, _, bob = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)
    cards = [_draft(b, sid, 4683 + i) for i in range(7)]
    ids = [c["id"] for c in cards]
    assert len(set(ids)) == 7 and [item["id"] for item in cards[-1]["queue"]] == ids
    reread = sessions.get("alice", sid)
    assert len(reread["work_queue"]) == 7 and reread["work_card"]["id"] == ids[0]
    assert not reread.get("work_id")
    _ok(alice.post("/api/work/open/cancel", json={"session_id": sid, "card_id": ids[1]}))
    replace = _draft(b, sid, 9001, card_id=ids[3])
    for stale in (ids[1], ids[3]):
        assert alice.post("/api/work/open", json={"session_id": sid, "card_id": stale}).status_code == 409
    ids[3] = replace["id"]
    del ids[1]
    opened = [b.open("alice", sid, key) for key in ids]
    assert [w["scope"]["ticket_id"] for w in opened] == [
        "INC-4683", "INC-4685", "INC-9001", "INC-4687", "INC-4688", "INC-4689"]
    assert b.open("alice", sid, ids[0])["order_id"] == opened[0]["order_id"]
    assert sessions.get("alice", sid)["work_id"] == opened[-1]["order_id"]
    other = _session(alice)
    query = {"query": "DZ-4683", "scope": "mine"}
    row, = b.card("alice", other, "SearchWorkLedger", query)["items"]
    assert row["order_id"] == opened[0]["order_id"] and row["next"]
    assert row["url"].startswith(f"/chat/{sid}?workOrder=")
    assert not (set(row) & {"messages", "files", "dialogue", "evidence", "scope"})
    assert not sessions.get("alice", other)["work_id"]
    assert not b.card("bob", _session(bob), "SearchWorkLedger", query)["items"]
    assert not b.card("alice", other, "SearchWorkLedger", {"query": "DZ-4683"})["items"]
    b.select_opening("alice", sid, ids[0])
    assert sessions.get("alice", sid)["work_id"] == row["order_id"]
    b.delete_order("alice", row["kind"], row["order_id"])
    assert ids[0] not in {i["id"] for i in sessions.get("alice", sid)["work_queue"]}


def test_suggestions_revision_guard_and_no_writeback(tmp_path, backend):
    app, _, alice, chen, _ = _setup(tmp_path)
    h = app.state.harness
    sid = _session(alice)
    root, view = _open(alice, sid, "只交排查报告", ticket_id="INC-123")
    kind, oid = view["kind"], view["order_id"]
    app.state.work.put("alice", kind, oid, "evidence", uploads={"evidence.log": b"log"})
    b = h.sessions.workbench
    url = f"/api/sessions/{sid}/work-suggestion"

    def suggest(action, **kwargs):
        return b.card("alice", sid, "ProposeWorkAction", {"action": action, **kwargs})["suggestion"]

    def confirm(card):
        return alice.post(url, json={"id": card["id"], "confirm": True})

    first = suggest("finish", after_step="evidence")
    assert not _ok(alice.get(root))["goal_met"]
    assert chen.post(url, json={"id": first["id"], "confirm": True}).status_code == 404
    app.state.work.put("alice", kind, oid, "report", data={"summary": "核对中", "provisional": True,
                       "provisional_note": "待补签收原件"}, uploads={"report.md": b"summary"})
    assert h.sessions.get("alice", sid)["work_suggestion"]["result"] == "stale"
    assert confirm(first).status_code == 409
    second = suggest("finish", after_step="report", reason="只要报告")
    assert _ok(confirm(second))["result"] == "finished"
    assert _ok(confirm(second))["result"] == "finished"
    done = _ok(alice.get(root))
    assert done["goal_met"] and "未执行后续写回" in done["outcome"]["endpoint"]
    assert "provisional" in done["outcome"]["flags"] and skill_completion(done) != 1
    for client, user in ((alice, "alice"), (chen, "chen_expert")):
        h.accounts.set_password(user, "test-handoff-only")
        client.headers["Authorization"] = "Bearer " + h.accounts.issue(user)
    hand = suggest("handoff", recipient="chen_expert")
    assert not _ok(chen.get("/api/notifications"))["items"]
    assert _ok(confirm(hand))["result"] == "sent"
    assert _ok(confirm(hand))["result"] == "sent"
    item, = _ok(chen.get("/api/notifications"))["items"]
    assert item["revision"] == done["revision"] and "未执行后续写回" in str(item)


def test_redo_relay_only_once_after_missing_ack(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    sid = _session(alice)
    root, view = _open(alice, sid, "交付原件", ticket_id="INC-124")
    view = app.state.work.put("alice", view["kind"], view["order_id"], "evidence", uploads={"evidence.log": b"log"})
    reason = "退回补签收照片"
    body = {"session_id": sid, "reason": reason, "revision": view["revision"], "relay": reason}
    redone = _ok(alice.post(root + "/steps/evidence/redo", json=body))
    assert alice.post(root + "/steps/evidence/redo", json=body).status_code == 409
    pending = sessions.get("alice", sid)["work_relay"]
    assert pending["status"] == "pending" and pending["instruction"] == reason
    context = work_context_block(redone, [])
    assert reason in context and "evidence.log" in context
    calls, release = [], threading.Event()

    class Assistant:
        name = "local"

        def run(self, request, controller):
            calls.append(1)
            release.wait(timeout=5)
            return {"text": "正在补", "runtime": "local", "model_api_ms": 23, "model_requests": 1}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Assistant())
    def retry():
        return _ok(alice.post(f"/api/sessions/{sid}/messages", json={
            "relay_id": redone["relay_id"], "manual_retry": True}))["turn_id"]
    try:
        turn = retry()
        assert retry() == turn
    finally:
        release.set()
    for _ in range(100):
        if sessions.store.recent_timings():
            break
        time.sleep(.04)
    assert retry() == turn and calls == [1]
    assert _ok(alice.get(root))["revision"] == redone["revision"]
    timing, = sessions.store.recent_timings()
    assert timing["manual_relay_retry"] and timing["sdk_reported_api_ms"] == 23 and reason not in str(timing)


def test_catalogue_threshold_and_file_declarations():
    items = [{"kind": f"supply_{i}", "domain": "finance"} for i in range(500)]
    assert "supply_19" in format_catalogue(items[:20])
    assert len(format_catalogue(items)) < 500 and "ListWorkTemplates" in format_catalogue(items)
    expected = ["*.xlsx|*.csv", "说明.md"]
    assert valid_declaration(expected[0]) and not valid_declaration("*.xlsx||*.csv")
    assert len(sample_names(expected, "s")) == 2
    assert sample_names(["*.xlsx|*.csv", "exact.csv"], "s") == ["exact.csv"]
    assert missing_files(expected, [{"filename": "raw.xlsx"}]) == ["说明.md"]
    assert missing_files(["*.xlsx", "*.csv"], [{"filename": "a.csv"}]) == ["*.xlsx"]
    assert not missing_files(expected, [{"filename": "a.CSV"}, {"filename": "说明.md"}])


def test_real_receiving_either_file_and_provisional_declared_only(tmp_path, backend):
    app, admin, alice, _, _ = _setup(tmp_path)
    decl = {
        "kind": "single_sheet", "title": "供应商周报", "domain": "general", "version": 1, "trigger_hint": "提交周报",
        "slots": [{"id": "sheet", "kind": "delivery", "label": "周报", "description": "留存汇总",
                   "expected_files": ["*.xlsx|*.csv"]}],
        "routes": [{"id": "weekly", "label": "提交", "steps": ["sheet"]}],
    }
    app.state.work.registry.register(load_pack(decl))
    app.state.templates.seed_builtin(decl)
    with app.state.templates.store.tx(False) as db:
        tid = db.execute("SELECT template_id FROM template_version WHERE kind=?", (decl["kind"],)).fetchone()[0]
    path = f"/api/templates/{tid}/trial"
    trial = {"mode": "rehearsal", "scope": {"route": "weekly"}}
    opened = _ok(admin.post(path, json=trial))
    tested = _ok(admin.post(path, json={**trial, "op": "deliver", "step": "sheet", "order_id": opened["order_id"]}))
    assert tested["goal_met"] and len(tested["steps"][0]["files"]) == 1
    for filename in ("供应商.xlsx", "供应商.csv"):
        _, order = _open(alice, _session(alice), "退货补差", "single_sheet")
        args = ("alice", "single_sheet", order["order_id"], "sheet")
        with pytest.raises(ValueError, match="或"):
            app.state.work.put(*args, uploads={"bad.md": b"bad"})
        with pytest.raises(ValueError, match="待补"):
            app.state.work.put(*args, data={"provisional": True}, uploads={filename: b"v1"})
        done = app.state.work.put(*args, uploads={filename: b"v1"})
        assert done["goal_met"] and "provisional" not in done["outcome"]["flags"]
    assert not app.state.harness.sessions.workbench.related_cases("alice", "single_sheet", "new", "周报")


def test_draft_has_its_own_materials_but_no_previous_order_tools(tmp_path, backend, monkeypatch):
    from pulla.sessions.workspace import Workspace

    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)
    ws = Workspace(sessions.store.get("alice", sid)["workspace"])
    ws.write("one.csv", "first")
    ws.write("two.csv", "second")
    first = _draft(b, sid, 1, workspace_files=["one.csv"])
    second = _draft(b, sid, 2, workspace_files=["two.csv"])
    with pytest.raises(ValueError):
        _draft(b, sid, 3, workspace_files=["../outside.csv"])
    first_order = b.open("alice", sid, first["id"], relay="继续第一笔")
    b.select_opening("alice", sid, second["id"])
    selected = sessions.get("alice", sid)
    assert selected["work_card"]["workspace_files"] == ["two.csv"]
    assert not selected.get("work") and not selected.get("work_relay")
    assert not b.card("alice", sid, "ListAvailableActions", {})["active_order_id"]
    res = alice.post(f"/api/sessions/{sid}/messages", json={"relay_id": first_order["relay_id"]})
    assert res.status_code == 409
    requests = []

    class Assistant:
        name = "local"

        def run(self, request, controller):
            requests.append(request)
            return {"text": "请核对", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Assistant())
    sessions.turn("alice", sid, "继续补充这一笔")
    assert requests[0].work is None and "PutWorkSlot" not in {t.name for t in requests[0].tools}
    b.select_opening("alice", sid, first["id"])
    sessions.turn("alice", sid, "检查本笔文件")
    assert requests[1].work["order_id"] == first_order["order_id"]
    assert '["one.csv"]' in requests[1].system_prompt


def test_skill_counts_only_real_originals_and_successful_usage(tmp_path, backend):
    app, _, _, _, _ = _setup(tmp_path)
    store = app.state.harness.skills.store
    for i, flags in enumerate(([], ["fallback"], ["no_original"], ["provisional"], ["unresolved"])):
        view = {"goal_met": True, "outcome": {"flags": flags, "original_count": 1}}
        store.record_usage("alice", skill_name="audit-report", source="enterprise", work_kind="audit",
                           order_id=str(i), order_completed=skill_completion(view))
    assert store.usage_summary()["audit-report"]["completed_orders"] == 1
    assert store.ranked_for("audit") == ["audit-report"]
    store.set_order_completed("audit", "0", 0)
    assert store.ranked_for("audit") == []
    assert store.usage_summary()["audit-report"]["completed_orders"] == 0


def test_timing_counts_overlapping_waits_once(monkeypatch):
    from types import SimpleNamespace
    from pulla.sessions import timing

    clock = 0
    monkeypatch.setattr(timing, "monotonic", lambda: clock)
    measured = timing.TurnTiming()
    measured.observe(SimpleNamespace(type="progress"))
    clock = 1
    measured.observe(SimpleNamespace(type="tool"))
    with measured.waiting():
        clock = 2
        with measured.waiting():
            clock = 3
            measured.observe(SimpleNamespace(type="text_delta"))
        clock = 4
    clock = 5
    stats = measured.snapshot({}, "done")
    assert stats["elapsed_ms"] == 5000 and stats["first_feedback_ms"] == 1000
    assert stats["wait_ms"] == 3000 and stats["waits"] == 2
    assert stats["model_stream_ms"] is None and stats["sdk_reported_api_ms"] is None
