"""End-to-end checks for the employee-facing work inbox and recovery paths."""
from receipt_support import adopt
import threading
import time

import pytest

from pulla.harness.prompts import work_context_block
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
    active, = b.card("alice", other, "SearchWorkLedger", {"query": "DZ-4683"})["items"]
    assert active["status"] == "in_progress" and active["order_id"] == row["order_id"]
    assert not b.card("alice", other, "SearchWorkLedger", {"query": "DZ-4683", "status": "goal_met"})["items"]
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


def test_open_starts_relay_without_client_ack(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    sid = _session(alice)
    card = _draft(sessions.workbench, sid, 1)
    calls = []

    class Assistant:
        name = "local"

        def run(self, request, controller):
            calls.append(1)
            return {"text": "接续", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Assistant())
    body = {"session_id": sid, "card_id": card["id"], "relay": "继续"}
    first = _ok(alice.post("/api/work/open", json=body))
    second = _ok(alice.post("/api/work/open", json=body))
    assert second["order_id"] == first["order_id"]
    assert sessions.start_relay("alice", sid, first["relay_id"])["turn_id"] == first["relay_turn_id"]
    for _ in range(100):
        if sessions.store.recent_timings():
            break
        time.sleep(.04)
    assert calls == [1]


def test_redo_relay_only_once_after_missing_ack(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    sid = _session(alice)
    root, view = _open(alice, sid, "交付原件", ticket_id="INC-124")
    kind = view["kind"]
    view = app.state.work.put("alice", kind, view["order_id"], "evidence", uploads={"evidence.log": b"log"})
    reason = "退回补签收照片"
    body = {"session_id": sid, "reason": reason, "revision": view["revision"], "relay": reason}
    # Simulate the server failing to spawn after the operation has committed.
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise RuntimeError("worker offline")
        patch.setattr(sessions, "start_relay", unavailable)
        redone = _ok(alice.post(root + "/steps/evidence/redo", json=body))
    assert redone["relay_pending"]
    assert alice.post(root + "/steps/evidence/redo", json=body).status_code == 409
    pending = sessions.get("alice", sid)["work_relay"]
    assert pending["status"] == "pending" and pending["instruction"] == reason
    assert next(s for s in sessions.list("alice") if s["id"] == sid)["relay_pending"]
    assert _ok(alice.get("/api/work/templates?summary=1&recent=1&limit=1"))["templates"][0]["kind"] == kind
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


def test_file_declarations():
    expected = ["*.xlsx|*.csv", "说明.md"]
    assert valid_declaration(expected[0]) and not valid_declaration("*.xlsx||*.csv")
    assert len(sample_names(expected, "s")) == 2
    assert sample_names(["*.xlsx|*.csv", "exact.csv"], "s") == ["s.xlsx", "exact.csv"]
    assert missing_files(["*.xlsx|*.csv", "exact.csv"], [{"filename": "exact.csv"}]) == ["*.xlsx|*.csv"]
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
    assert "related_cases" not in _ok(alice.get(f"/api/work/single_sheet/{order['order_id']}"))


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
    # A usage counter is not a binding. The agent can still choose the skill from its catalogue.
    available = [{"name": "audit-report", "source": "enterprise"}]
    assert app.state.harness.skills.work_skills("alice", {"kind": "audit"}, effective=available) == []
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


def test_active_order_continues_guard_and_in_progress_read_guidance(tmp_path, backend):
    from pulla.work.errors import Conflict

    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)
    _, order = _open(alice, sid, "云芽慢读问题排查", ticket_id="INC-671")
    oid = order["order_id"]

    other = _session(alice)
    # 1. Default OpenWork(continues=active_order) is blocked with clear "回到原单" guidance
    with pytest.raises(Conflict, match="仍在办理中.*回到原单.*allow_new_from_active=true"):
        b.card("alice", other, "OpenWork", {
            "kind": "issue_triage",
            "intent": "接着办云芽慢读",
            "scope": {"ticket_id": "INC-671"},
            "continues": oid,
            "continues_kind": "issue_triage",
        })

    # 2. Explicit allow_new_from_active=True allows opening a separate follow-up order and confirming it
    card = b.card("alice", other, "OpenWork", {
        "kind": "issue_triage",
        "intent": "基于云芽慢读另开新单",
        "scope": {"ticket_id": "INC-672"},
        "continues": oid,
        "continues_kind": "issue_triage",
        "allow_new_from_active": True,
    })
    assert card["allow_new_from_active"] is True
    fields = {"kind": "issue_triage", "session_id": other, "intent": card["intent"], "scope": card["scope"],
              "continues": oid, "continues_kind": "issue_triage"}
    options = _ok(alice.post("/api/work/open/options", json=fields))
    assert options["ready"] and options["allow_new_from_active"]
    for path in ("draft", "preview"):
        card = _ok(alice.post("/api/work/open/" + path, json={**fields, "expected_card_id": card["id"]}))
        assert card["allow_new_from_active"] and card["continues"]["order_id"] == oid
    unrelated = {**fields, "session_id": _session(alice), "allow_new_from_active": "false"}
    denied = alice.post("/api/work/open/options", json=unrelated)
    assert denied.status_code == 409 and "allow_new_from_active" not in denied.text
    opened = b.open("alice", other, card["id"])
    assert opened["order_id"] != oid
    assert opened["continues"]["order_id"] == oid

    # 3. ReadArchivedWork on own in_progress order gives clear in-progress guidance instead of vague Missing
    with pytest.raises(Conflict, match=r"仍在办理中尚未归档.*SearchWorkLedger\(scope=\"mine\"\)"):
        b.card("alice", other, "ReadArchivedWork", {"kind": "issue_triage", "order_id": oid})

    # 4. SearchWorkLedger(scope="mine") emits work_links on active turn and forbids fake URLs
    sessions.store.record_turn("alice", other, "turn-mine-1", user_text="找一下我的云芽慢读")
    res = b.card("alice", other, "SearchWorkLedger", {"query": "云芽慢读", "scope": "mine"}, turn_id="turn-mine-1")
    assert oid in {item["order_id"] for item in res["items"]}
    assert "不要自行拼接" in res["guidance"] and "回到原单" in res["guidance"]
    events = sessions.store.get_turn("alice", other, "turn-mine-1", 0)["events"]
    link_events = [e for e in events if e["type"] == "work_links"]
    assert link_events and oid in {item["order_id"] for item in link_events[0]["data"]["items"]}


def test_read_archived_work_copy_files_one_step_and_access_control(tmp_path, backend):
    from pathlib import Path
    from pulla.work.errors import Missing

    app, _, alice, _, bob = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)
    _, order = _open(alice, sid, "声场音频归档", ticket_id="INC-801")
    oid = order["order_id"]
    app.state.work.put("alice", "issue_triage", oid, "evidence", uploads={"evidence.csv": b"k,v\n1,2\n"})
    app.state.work.put("alice", "issue_triage", oid, "report", uploads={"report.md": b"# Summary\nOK\n"})
    # Finish early after report so it becomes goal_met
    app.state.work.close_step("alice", "issue_triage", oid, "writeback", "无需写回")
    done = app.state.work.read("alice", "issue_triage", oid)
    assert done["goal_met"] is True

    # Copy all archived originals in one call into a new session's imports/
    target_sid = _session(alice)
    share = b.card("alice", target_sid, "ReadArchivedWork", {
        "kind": "issue_triage", "order_id": oid, "copy_files": True,
    })
    imported = share["imported_files"]
    names = {item["filename"] for item in imported}
    assert {"evidence.csv", "report.md"}.issubset(names)
    ws = sessions.workspace("alice", target_sid)
    for item in imported:
        assert item["step"] and item["sha256"] and item["path"].startswith("imports/")
        assert (Path(ws.root) / item["path"]).is_file()

    # Step filter copies only that step's files
    step_sid = _session(alice)
    step_share = b.card("alice", step_sid, "ReadArchivedWork", {
        "kind": "issue_triage", "order_id": oid, "step": "report", "copy_files": True,
    })
    assert [f["filename"] for f in step_share["imported_files"]] == ["report.md"]

    # Unauthorized user cannot read or copy a private order
    private_decl = {
        "kind": "private_notes", "title": "私密留档", "domain": "general", "version": 1,
        "visibility": "private", "trigger_hint": "私密",
        "slots": [{"id": "doc", "kind": "delivery", "label": "文件", "description": "交文件", "expected_files": ["*.md"]}],
        "routes": [{"id": "default", "label": "默认", "steps": ["doc"]}],
    }
    app.state.work.registry.register(load_pack(private_decl))
    _, priv = _open(alice, _session(alice), "仅本人可见", "private_notes")
    app.state.work.put("alice", "private_notes", priv["order_id"], "doc", uploads={"secret.md": b"private"})
    bob_sid = _session(bob)
    with pytest.raises(Missing):
        b.card("bob", bob_sid, "ReadArchivedWork", {
            "kind": "private_notes", "order_id": priv["order_id"], "copy_files": True,
        })
    batch = b.card("bob", bob_sid, "ImportArchivedFiles", {"orders": [
        {"kind": "private_notes", "order_id": priv["order_id"]},
        {"kind": "issue_triage", "order_id": oid, "step": "report"},
    ]})
    hidden, shared = batch["orders"]
    assert hidden["status"] == "unavailable" and "secret.md" not in str(batch)
    assert shared["status"] == "complete" and batch["imported_count"] == 1
    assert [f["path"].split("-", 1)[-1] for f in sessions.workspace("bob", bob_sid).list("imports")] == ["report.md"]


def test_queue_summary_reflects_live_order_stages(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)

    # 1. Incomplete draft (missing intent / ticket_id)
    c_inc = b.card("alice", sid, "OpenWork", {"kind": "issue_triage", "intent": "", "scope": {}})
    # 2. Ready draft (queued)
    c_queued = _draft(b, sid, 101)
    # 3. Opened order needing delivery
    c_deliv = _draft(b, sid, 102)
    # 4. Opened order waiting_confirm (action preview prepared)
    c_wait = _draft(b, sid, 103)
    # 5. Opened order done (archived)
    c_done = _draft(b, sid, 104)

    o_deliv = adopt(app.state.work, "alice", b.open("alice", sid, c_deliv["id"]))
    o_wait = adopt(app.state.work, "alice", b.open("alice", sid, c_wait["id"]))
    o_done = adopt(app.state.work, "alice", b.open("alice", sid, c_done["id"]))

    # Prepare action preview on o_wait -> waiting_confirm
    app.state.work.put("alice", "issue_triage", o_wait["order_id"], "evidence", uploads={"evidence.txt": b"e"})
    app.state.work.put("alice", "issue_triage", o_wait["order_id"], "report", uploads={"report.md": b"r"})
    app.state.work.prepare_action("alice", "issue_triage", o_wait["order_id"], "writeback", {"comment": "ready"})

    # Finish o_done -> done
    app.state.work.put("alice", "issue_triage", o_done["order_id"], "evidence", uploads={"evidence.txt": b"e"})
    app.state.work.put("alice", "issue_triage", o_done["order_id"], "report", uploads={"report.md": b"r"})
    app.state.work.close_step("alice", "issue_triage", o_done["order_id"], "writeback", "完成")

    # Only the selected order should require a full read.
    read, full_reads = app.state.work.read, []

    def counted(actor, kind, oid, *args, **kwargs):
        full_reads.append(oid)
        return read(actor, kind, oid, *args, **kwargs)

    monkeypatch.setattr(app.state.work, "read", counted)
    q_by_id = {entry["id"]: entry for entry in sessions.get("alice", sid)["work_queue"]}
    assert q_by_id[c_inc["id"]]["stage"] == "incomplete"
    assert q_by_id[c_queued["id"]]["stage"] == "queued"
    assert q_by_id[c_deliv["id"]]["stage"] == "needs_delivery"
    assert q_by_id[c_wait["id"]]["stage"] == "waiting_confirm"
    assert q_by_id[c_done["id"]]["stage"] == "done"
    assert o_deliv["order_id"] == q_by_id[c_deliv["id"]]["order_id"]
    assert full_reads == [o_done["order_id"]]
    hidden = b.queue_summary([q_by_id[c_deliv["id"]]], actor="bob")
    assert hidden[0]["stage"] == "unknown"


def test_continue_button_pins_order_revision_step_and_request(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    board = sessions.workbench
    sid = _session(alice)
    a, b = [_draft(board, sid, x) for x in (671, 672)]
    first = adopt(app.state.work, "alice", board.open("alice", sid, a["id"]))
    second = board.open("alice", sid, b["id"])
    calls = []

    class Assistant:
        name = "local"

        def run(self, request, controller):
            calls.append(request.work["order_id"])
            return {"text": "已收到", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda _: Assistant())
    target = {k: first[k] for k in ("order_id", "kind", "revision")}
    target.update(request_id="click-001", step="evidence")

    def click(**overrides):
        return alice.post(f"/api/sessions/{sid}/messages?ack=1",
                          json={"text": "继续办理", "continue_work": {**target, **overrides}})

    assert click().status_code == 409  # Another device selected B.
    assert sessions.store.get("alice", sid)["work_id"] == second["order_id"]
    board.select_opening("alice", sid, a["id"])
    assert click(step="report").status_code == 409
    assert click(revision=first["revision"] - 1).status_code == 409
    assert click(request_id="").status_code == 400
    assert not sessions.store.latest_turn("alice", sid) and not calls
    started = _ok(click())
    assert _ok(click())["turn_id"] == started["turn_id"]
    for _ in range(100):
        if sessions.store.latest_turn("alice", sid)["status"] != "running":
            break
        time.sleep(.03)
    assert _ok(click())["turn_id"] == started["turn_id"]
    assert calls == [first["order_id"]]
    app.state.work.put("alice", first["kind"], first["order_id"], "evidence", uploads={"evidence.csv": b"x"})
    assert click(request_id="click-002").status_code == 409
    assert calls == [first["order_id"]]


def test_preparing_turn_rechecks_clicked_revision(tmp_path, backend, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    sid = _session(alice)
    _, order = _open(alice, sid, "启动中被更新", ticket_id="INC-712")
    started, release = threading.Event(), threading.Event()
    calls = []
    freeze = sessions.mcp.freeze

    def wait_for_update(*args, **kwargs):
        started.set()
        release.wait(timeout=5)
        return freeze(*args, **kwargs)

    class Assistant:
        name = "local"

        def run(self, request, controller):
            calls.append(request)
            return {"text": "不可执行", "runtime": "local"}

    monkeypatch.setattr(sessions.mcp, "freeze", wait_for_update)
    monkeypatch.setattr(sessions, "_runtime", lambda _: Assistant())
    target = {k: order[k] for k in ("order_id", "kind", "revision")}
    target.update(request_id="click-003", step="evidence")
    turn = sessions.continue_work("alice", sid, target, "继续办理")
    try:
        assert started.wait(timeout=5)
        from pulla.work.errors import Conflict
        with pytest.raises(Conflict):
            sessions.unbind_work("alice", sid)
        app.state.work.put("alice", order["kind"], order["order_id"], "evidence", uploads={"evidence.csv": b"new"})
    finally:
        release.set()
    for _ in range(150):
        saved = sessions.store.get_turn("alice", sid, turn["turn_id"])
        if saved["status"] != "running":
            break
        time.sleep(.03)
    assert not calls and saved["result"]["error_code"] == "stale_work"
    assert "助手未启动" in saved["result"]["text"]
    assert sessions.store.get("alice", sid)["messages"][0]["body"]["work_relay_id"].startswith("continue:")


def test_search_links_preserve_latest_hits_and_clear_on_empty(tmp_path, backend):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    b = sessions.workbench
    sid = _session(alice)
    orders = [b.open("alice", sid, _draft(b, sid, 500 + i)["id"]) for i in range(12)]
    other = _session(alice)
    tid = "search-many"
    sessions.store.record_turn("alice", other, tid, user_text="找在办单")

    def search(q):
        return b.card("alice", other, "SearchWorkLedger", {"scope": "mine", "query": q}, turn_id=tid)

    from pulla.sdkhost.runtime import _summarize_tool_output
    page = search("汀桥")
    summary = _summarize_tool_output("SearchWorkLedger", page)
    assert "本人在办工单" in summary and "历史案例" not in summary
    hits = page["items"]
    assert len(hits) == len(orders)
    target = hits[-1]["order_id"]
    assert [i["order_id"] for i in search(target)["items"]] == [target]
    events = sessions.store.get_turn("alice", other, tid)["events"]
    assert len(events[0]["data"]["items"]) == len(orders)
    newest = events[-1]["data"]["items"]
    assert len(newest) == len(orders) and newest[0]["order_id"] == target
    assert not newest[0].get("earlier") and all(i["earlier"] for i in newest[1:])
    sessions.store.finish_turn(tid, "done", message={"text": "找到了"})
    assert sessions.get("alice", other)["messages"][-1]["body"]["work_links"] == newest
    tid = "search-empty"
    sessions.store.record_turn("alice", other, tid, user_text="换个关键词")
    search("汀桥")
    assert "没有匹配" in search("missingU0000009876")["guidance"]
    sessions.store.finish_turn(tid, "done", message={"text": "无匹配"})
    assert "work_links" not in sessions.get("alice", other)["messages"][-1]["body"]


def test_archive_batch_permissions_edits_budget_and_progress(tmp_path, backend, monkeypatch):
    from pulla.server import work_imports

    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    board = sessions.workbench
    refs = []
    for i in range(2):
        _, order = _open(alice, _session(alice), f"归档材料{i}", ticket_id=f"INC-71{i}")
        ref = {k: order[k] for k in ("kind", "order_id")}
        args = "alice", ref["kind"], ref["order_id"]
        app.state.work.put(*args, "evidence", uploads={"evidence.csv": b"sales"})
        app.state.work.put(*args, "report", uploads={"report.md": f"doc{i}".encode()})
        app.state.work.close_step(*args, "writeback", "到报告即可")
        refs.append({**ref, "step": "report", "revision": app.state.work.read(*args)["revision"]})
    sid = _session(alice)
    calls, results = [], []
    archived = board.ledger.archived

    def counted(*args, **kwargs):
        calls.append(args)
        return archived(*args, **kwargs)

    class Assistant:
        name = "local"

        def run(self, request, controller):
            tool = next(t for t in request.tools if t.name == "ImportArchivedFiles")
            assert tool.input_schema["properties"]["orders"]["items"]["required"] == ["kind", "order_id"]
            results.append(tool.handler({"orders": [refs[0], {"kind": "issue_triage", "order_id": "missing"}, refs[1]]}))
            return {"text": "已处理", "runtime": "local"}

    monkeypatch.setattr(board.ledger, "archived", counted)
    monkeypatch.setattr(sessions, "_runtime", lambda _: Assistant())
    turn = sessions.turn("alice", sid, "取两张单的报告")
    assert len(calls) == 3
    result, = results
    assert result["imported_count"] == 2 and result["incomplete_orders"] == 1
    assert [x["status"] for x in result["orders"]] == ["complete", "unavailable", "complete"]
    events = sessions.store.get_turn("alice", sid, turn["turn_id"])["events"]
    assert any("3/3" in e["data"].get("action", "") for e in events if e["type"] == "progress")
    file, = result["orders"][0]["imported_files"]
    ws = sessions.workspace("alice", sid)
    original = ws.resolve(file["path"])
    assert original.read_bytes() == b"doc0" and file["filename"] == "report.md"
    original.write_bytes(b"edit")
    same = board.card("alice", sid, "ReadArchivedWork", {**refs[0], "copy_files": True})
    new, = same["imported_files"]
    assert not new["reused"] and new["path"] != file["path"]
    assert original.read_bytes() == b"edit" and ws.resolve(new["path"]).read_bytes() == b"doc0"
    single = board.card("alice", sid, "ReadArchivedWork", {**refs[0], "copy_sha256": file["sha256"]})["imported"]
    assert single["reused"] and single["path"] == new["path"]
    assert original.read_bytes() == b"edit"
    monkeypatch.setattr(work_imports, "MAX_ARTIFACT", 5)
    limited = board.card("alice", sid, "ImportArchivedFiles", {"orders": refs})
    assert limited["total_bytes"] == 4 and limited["incomplete_orders"] == 1
    assert limited["orders"][1]["status"] == "skipped" and limited["orders"][1]["skipped_files"]
    for invalid in ([], [{}], refs * 11):
        with pytest.raises(ValueError):
            board.card("alice", sid, "ImportArchivedFiles", {"orders": invalid})


def test_runtime_mode_enterprise_search_offset_and_job_error_semantics(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from pulla.schedule.service import JobService
    from pulla.schedule.store import JobStore
    from pulla.server.app import create_app
    from pulla.templates.access import Access

    app = create_app(tmp_path, access=Access(admins=frozenset({"alice"})), environ={"PULLA_RUNTIME": "local"})
    client = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    rt = client.get("/api/runtime")
    assert rt.status_code == 200 and rt.json()["runtime"] == "local"

    # Enterprise SearchWorkLedger respects offset pagination.
    work = app.state.work
    board = app.state.harness.sessions.workbench
    sid = app.state.harness.sessions.create("alice")["id"]
    for i in range(4):
        oid = work.open("alice", "issue_triage", f"分页归档 {i}", {"goal": "report"}, approved_goal="report")["order_id"]
        work.put("alice", "issue_triage", oid, "evidence", uploads={"evidence.txt": f"ev-{i}".encode()})
        work.put("alice", "issue_triage", oid, "report", uploads={"report.md": f"rep-{i}".encode()})
        work.confirm("alice", "issue_triage", oid, "report", work.read("alice", "issue_triage", oid)["revision"])
    page0 = board.card("alice", sid, "SearchWorkLedger", {"scope": "enterprise", "q": "分页归档", "offset": 0})
    page2 = board.card("alice", sid, "SearchWorkLedger", {"scope": "enterprise", "q": "分页归档", "offset": 2})
    assert len(page0["items"]) == 4 and len(page2["items"]) == 2
    assert {r["order_id"] for r in page2["items"]}.isdisjoint({r["order_id"] for r in page0["items"][:2]})

    web = board.search_ledger("alice", q="分页归档")["items"]
    query = {"query": "分页归档", "limit": 2}
    first = board.card("alice", sid, "SearchWorkLedger", query)
    second = board.card("alice", sid, "SearchWorkLedger", {**query, "offset": first["next_offset"]})
    assert first["total"] == 4 and first["more"] and first["next_offset"] == 2
    assert not second["more"] and "next_offset" not in second
    assert [r["order_id"] for r in first["items"] + second["items"]] == [r["order_id"] for r in web]
    assert "lamps" not in first["items"][0] and "result_summary" in first["items"][0]
    expanded = board.card("alice", sid, "SearchWorkLedger", {**query, "detail": True})
    assert expanded["items"] == web[:2]
    empty = board.card("alice", sid, "SearchWorkLedger", {**query, "offset": 4})
    assert empty["items"] == [] and "next_offset" not in empty

    # JobService: turn returning error status is recorded as error (never ok), and TypeError is not retried twice.
    sessions = app.state.harness.sessions
    monkeypatch.setattr(
        sessions,
        "turn",
        lambda actor, session_id, prompt, non_interactive=False: {
            "status": "error",
            "error_code": "model_error",
            "text": "模型未配置",
        },
    )
    jobs = JobService(JobStore(tmp_path / "jobs.sqlite"), runner=sessions.run_job)
    job = jobs.create("alice", {"title": "每日巡检", "prompt": "检查日志", "schedule": "every 1h"})
    run = jobs.run_one("alice", job["id"])
    assert run["status"] == "error" and "模型未配置" in (run["error"] or "") and run["session_id"]

    calls = 0

    def buggy_runner(actor, *, prompt, session_id=None, title=""):
        nonlocal calls
        calls += 1
        raise TypeError("internal type bug")

    jobs2 = JobService(JobStore(tmp_path / "jobs2.sqlite"), runner=buggy_runner)
    job2 = jobs2.create("alice", {"title": "单次失败不重跑", "prompt": "测试", "schedule": "every 1h"})
    run2 = jobs2.run_one("alice", job2["id"])
    assert calls == 1 and run2["status"] == "error" and "internal type bug" in (run2["error"] or "")


def test_switch_order_rotates_cli_and_enterprise_search_respects_scope(tmp_path, monkeypatch):
    app, _, alice, _, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    board = sessions.workbench
    sid = _session(alice)
    store = sessions.store
    store.set_sdk_session("alice", sid, "before-preview")
    store.record_turn("alice", sid, "select-template")
    cards = [_draft(board, sid, i) for i in [9031, 9032]]
    assert not store.get("alice", sid)["sdk_session_id"]
    assert store.finish_turn("select-template", "done", session_update=({}, "sdk", "stale", None, False))
    assert not store.get("alice", sid)["sdk_session_id"]
    for card in cards:
        store.set_sdk_session("alice", sid, "pre-open")
        board.open("alice", sid, card["id"])
        assert store.get("alice", sid)["sdk_session_id"] is None
    store.set_sdk_session("alice", sid, "second")
    board.select_opening("alice", sid, cards[0]["id"])
    one = store.get("alice", sid)
    assert one["work_id"] and not one["sdk_session_id"]
    store.set_sdk_session("alice", sid, "first")
    sessions.unbind_work("alice", sid)
    assert not store.get("alice", sid)["sdk_session_id"]
    store.set_sdk_session("alice", sid, "unbound")
    sessions.bind_work("alice", sid, one["work_kind"], one["work_id"])
    assert not store.get("alice", sid)["sdk_session_id"]
    ledger = board.ledger
    args = dict(scope="enterprise", q="INC-9031")
    hit, = ledger.search("bob", **args)["items"]
    assert hit["order_id"] == one["work_id"] and hit["status"] == "in_progress"
    assert not hit["can_write"] and "origin_session_id" not in hit
    assert ledger.search("bob", **args, status="active")["total"] == 1
    assert not ledger.search("bob", **args, status="goal_met")["items"]
    monkeypatch.setattr(type(ledger.access), "template_scope", lambda *_: {})
    assert not ledger.search("bob", **args)["total"]


def test_stopped_message_keeps_completed_tool_calls_in_original_order(tmp_path):
    app, _, alice, _, _ = _setup(tmp_path)
    store, sid = app.state.harness.sessions.store, _session(alice)
    store.record_turn("alice", sid, "stop-trace")
    for i in range(3):
        store.append_event("stop-trace", "tool", {"index": i, "phase": "start", "name": "Bash",
                                               "arguments": {"command": str(i), "token": "hidden"}})
    for i in (1, 0):
        store.append_event("stop-trace", "tool", {"index": i, "phase": "end", "ok": i == 0,
                                               "output": str(i), "duration_ms": 20})
    store.append_event("stop-trace", "text_delta", {"text": "进行中"})
    assert store.finish_turn("stop-trace", "stopped", preserve_stream=True)
    saved = store.get("alice", sid)["messages"][-1]["body"]
    assert saved["status"] == "stopped" and saved["text"] == "进行中"
    assert [t["arguments"] for t in saved["tool_trace"]] == [{"command": "0"}, {"command": "1"}]
    assert [t["ok"] for t in saved["tool_trace"]] == [True, False]
    assert saved["tool_trace"] == store.get_turn("alice", sid, "stop-trace")["result"]["tool_trace"]
