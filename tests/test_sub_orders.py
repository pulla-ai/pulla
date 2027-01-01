"""Nested orders preserve causal links and immutable attached file snapshots."""
from receipt_support import adopt
from dataclasses import replace

import pytest

from pulla.templates.access import Access
from pulla.templates.schema import draft_issues, sub_order_audit
from pulla.templates.service import TemplateService
from pulla.work import WorkService, Registry
from pulla.work.declaration import load_pack, dump_declaration
from pulla.work.errors import Conflict, Frozen
from pulla.work.handlers import HandlerRegistry
from pulla.work.ledger import Ledger, markdown
from pulla.work.pack import ActionResult
from pulla.work.sub_orders import MissingOpeningFields


def declaration(kind, child=None, *, tail=False):
    slots = [{"id": "part", "label": "子项", "description": "完成子项", "kind": "sub_order", "sub_kind": child}] if child else [
        {"id": "file", "label": "报告", "description": "交付报告", "kind": "delivery", "expected_files": ["report.txt"]}]
    if tail:
        slots.append({"id": "tail", "label": "后续", "description": "后续交付", "kind": "delivery", "expected_files": ["tail.txt"]})
    return {"kind": kind, "title": kind + " 模板", "slots": slots,
            "routes": [{"id": "standard", "label": "全程", "steps": [s["id"] for s in slots]}], "goals": {"standard": "完成"}}


def opening(w, kind, actor="alice", **scope):
    return w.open(actor, kind, kind + " 本期", {"goal": "standard", **scope}, approved_goal="standard")["order_id"]


def spawn(w, kind, oid, **kwargs):
    return w.spawn_sub_order("alice", kind, oid, "part", **kwargs)["child"]["order_id"]


def deliver(w, kind, oid, body=b"report", actor="alice", step="file"):
    return w.put(actor, kind, oid, step, uploads={"tail.txt" if step == "tail" else "report.txt": body})


def row(w, kind, oid):
    return w.read("alice", kind, oid)["steps"][0]


@pytest.fixture
def nested(tmp_path, backend):
    packs = [load_pack(declaration("leaf"), version=1), load_pack(declaration("mid", "leaf"), version=1),
             load_pack(declaration("root", "mid", tail=True), version=1)]
    return WorkService(tmp_path, Registry(packs))


def test_declaration_and_graph():
    raw = declaration("root", "leaf")
    spec = load_pack(raw).slot("part")
    assert spec.expected_files == () and spec.tool == "OpenSubOrder"
    assert dump_declaration(load_pack(raw))["slots"][0]["sub_kind"] == "leaf"
    with pytest.raises(ValueError, match="循环"):
        load_pack(declaration("loop", "loop"))
    with pytest.raises(ValueError, match="sub_kind"):
        load_pack(declaration("root", "../oops"))
    assert sub_order_audit(raw, {})[0]
    for graph in ({"leaf": declaration("leaf", "root")},
                  {"leaf": declaration("leaf", "mid"), "mid": declaration("mid", "root")}):
        assert "循环" in str(sub_order_audit(raw, graph)[0])
    leaf = declaration("leaf")
    leaf["opening_fields"] = [{"name": "month", "label": "月份", "required": True}]
    issues, warnings = sub_order_audit(raw, {"leaf": leaf})
    assert not issues and "月份" in str(warnings)
    graph = {"leaf": declaration("leaf", "mid"), "mid": declaration("mid", "end"), "end": declaration("end")}
    issues, warnings = sub_order_audit(raw, graph)
    assert not issues and any(w["code"].endswith("depth") for w in warnings)


def test_publish_blocks_indirect_cycle(tmp_path, backend):
    registry = Registry([load_pack(declaration("leaf"), version=1), load_pack(declaration("mid", "leaf"), version=1)])
    t = TemplateService(tmp_path / "templates.sqlite", access=Access(frozenset({"alice"})),
                        handlers=HandlerRegistry(), registry=registry, reserved_kinds=frozenset())
    item = t.create("alice", title="循环")
    tid = item["id"]
    draft = declaration("leaf", "mid")
    t.save_draft("alice", tid, draft)
    with pytest.raises(Conflict, match="循环"):
        t.publish("alice", tid, confirmed=True)


@pytest.mark.parametrize("location", ["route", "slot"])
def test_sub_order_cannot_declare_parent_confirmation(location):
    raw = declaration("parent", "leaf")
    if location == "route":
        raw["routes"][0]["confirm"] = ["part"]
    else:
        raw["slots"][0]["confirm"] = True
    assert any("不支持额外人工确认" in item["message"] for item in draft_issues(raw))
    with pytest.raises(ValueError, match="不支持额外人工确认"):
        load_pack(raw)


def test_sub_order_keeps_confirmation_inside_child(nested):
    w = nested
    raw = declaration("leaf")
    raw["routes"][0]["confirm"] = ["file"]
    w.registry.register(load_pack(raw, version=2))
    parent = opening(w, "mid")
    child = spawn(w, "mid", parent)
    delivered = deliver(w, "leaf", child)
    assert not delivered["goal_met"] and not w.read("alice", "mid", parent)["goal_met"]
    w.confirm("alice", "leaf", child, "file", delivered["revision"])
    assert w.read("alice", "mid", parent)["goal_met"]
    assert w.store("leaf").read("alice", child)["confirmed"] == {"file": "alice"}
    parent_doc = w.store("mid").read("alice", parent)
    assert not parent_doc["needs_confirm"] and not parent_doc["confirmed"]


def test_switch_between_siblings_uses_shared_ancestor(nested):
    from pulla.harness.bindings import _work_tools
    w = nested
    raw = declaration("mid", "leaf")
    raw["slots"].append({**raw["slots"][0], "id": "second"})
    raw["routes"][0]["steps"].append("second")
    w.registry.register(load_pack(raw, version=2))
    parent = opening(w, "mid")
    first = spawn(w, "mid", parent)
    deliver(w, "leaf", first)
    second = w.spawn_sub_order("alice", "mid", parent, "second")["child"]["order_id"]
    tools = {t.name: t.handler for t in _work_tools(w, "alice", "leaf", first)}
    assert tools["SwitchWorkOrder"]({"kind": "leaf", "order_id": second})["active_order_id"] == second


def test_scope_missing_fields_and_idempotent_spawn(nested):
    w = nested
    leaf = w.pack("leaf")
    w.registry.register(replace(leaf, version=2, opening_fields=({"name": "month", "label": "月份", "required": True},)))
    oid = opening(w, "mid")
    with pytest.raises(MissingOpeningFields) as exc:
        spawn(w, "mid", oid)
    assert exc.value.detail["missing_opening_fields"][0]["name"] == "month"
    child = spawn(w, "mid", oid, scope={"month": "2026-12"}, session_id="session")
    result = w.spawn_sub_order("alice", "mid", oid, "part")
    assert result["reused"] and result["child"]["order_id"] == child
    doc = w.store("leaf").read("alice", child)
    assert doc["scope"]["month"] == "2026-12" and doc["template_version"] == 2
    assert doc["origin"]["parent_order_id"] == oid
    assert w.store("leaf").parent_slot_references(child) == [("mid", oid, "part")]
    assert result["child"]["parent_chain"][0]["order_id"] == oid
    # Intent and named opening fields can flow into the child without a form.
    mid = w.pack("mid")
    w.registry.register(replace(mid, version=2, slots=(replace(mid.slot("part"), sub_scope_map=(("month", "intent"),)),)))
    other = opening(w, "mid")
    derived = spawn(w, "mid", other)
    assert w.store("leaf").read("alice", derived)["scope"]["month"] == "mid 本期"


def test_three_levels_files_cascade_history_and_detach(nested):
    w = nested
    root = opening(w, "root")
    mid = spawn(w, "root", root)
    leaf = spawn(w, "mid", mid)
    with pytest.raises(Conflict, match="子工单节点"):
        w.put("alice", "mid", mid, "part", uploads={"fake.txt": b"fake"})
    deliver(w, "leaf", leaf)
    parent = row(w, "root", root)
    assert parent["state"] == "done" and parent["provenance"] == "sub_order"
    assert parent["files"][0]["from_step"] == "part"
    assert w.get_artifact("alice", "root", root, parent["files"][0]["sha256"]) == b"report"
    deliver(w, "root", root, step="tail")
    revision = w.read("alice", "root", root)["revision"]
    w.redo("alice", "leaf", leaf, "file")
    assert row(w, "root", root)["state"] == "todo"
    assert row(w, "mid", mid)["state"] == "todo"
    assert w.read("alice", "root", root)["steps"][1]["files"] == []
    assert w.read("alice", "root", root, revision=revision)["goal_met"]
    deliver(w, "leaf", leaf, body=b"changed")
    assert w.get_artifact("alice", "mid", mid, row(w, "mid", mid)["files"][0]["sha256"]) == b"changed"
    w.redo("alice", "mid", mid, "part")
    assert not w.store("leaf").parent_slot_references(leaf)
    assert w.read("alice", "leaf", leaf)["goal_met"]
    assert not row(w, "mid", mid)["sub_order"].get("order_id")


def test_zero_files_truncated_terminal_and_fallback(nested):
    w = nested
    leaf = w.pack("leaf")
    w.registry.register(replace(leaf, version=2, slots=(replace(leaf.slots[0], optional=True),)))
    mid = opening(w, "mid")
    child = spawn(w, "mid", mid)
    w.skip("alice", "leaf", child, "file")
    assert row(w, "mid", mid)["files"][0]["filename"] == "sub_order_summary.json"
    assert row(w, "mid", mid)["files"][0]["generated_summary"]
    assert row(w, "mid", mid)["sub_order"]["outcome"]["flags"] == ["no_original", "skipped"]
    raw = declaration("leaf", tail=True)
    raw["slots"][0]["kind"] = "capture"
    w.registry.register(load_pack(raw, version=3, require_handlers=False))
    mid2 = opening(w, "mid")
    child2 = spawn(w, "mid", mid2)
    deliver(w, "leaf", child2, body=b"v1")
    deliver(w, "leaf", child2, body=b"v2")
    deliver(w, "leaf", child2, step="tail")
    w.close_step("alice", "leaf", child2, "tail")
    parent = row(w, "mid", mid2)
    assert len(parent["files"]) == 1
    assert w.get_artifact("alice", "mid", mid2, parent["files"][0]["sha256"]) == b"v2"
    assert parent["sub_order"]["has_fallback"] and parent["sub_order"]["truncated"]
    assert w.read("alice", "mid", mid2)["outcome"]["child_flags"] == ["early_close", "fallback"]
    assert "子工单包含自述替代步骤" in markdown(w.read("alice", "mid", mid2))


def test_archive_distinguishes_a_summary_from_delivery_across_revisions(nested):
    from pulla.executor.attention import focus

    w = nested
    root = opening(w, "root")
    mid = spawn(w, "root", root)
    leaf = spawn(w, "mid", mid)
    closed = w.close_step("alice", "leaf", leaf, "file")
    assert closed["goal_met"] and closed["outcome"]["flags"] == ["early_close", "no_original"]
    assert "无交付原件" in focus(closed) and "已交付 · 已归档" not in focus(closed)
    assert w.read("alice", "mid", mid)["outcome"]["original_count"] == 0
    other = opening(w, "mid")
    attached = w.attach_sub_order("alice", "mid", other, "part", "leaf", leaf)
    deliver(w, "root", root, step="tail")
    ledger = Ledger(w, w.access)
    before = ledger.archived("alice", "root", root)
    expected = {"flags": [], "child_flags": ["early_close", "no_original"], "original_count": 1}
    assert before["outcome"] == expected
    assert ledger.search("alice", kind="root")["items"][0]["outcome"] == expected
    assert "子单提前结束" in markdown(before) and "已交付 · 已归档" not in markdown(before)

    w.restore_step("alice", "leaf", leaf, "file")
    deliver(w, "leaf", leaf)
    deliver(w, "root", root, step="tail")
    after = ledger.archived("alice", "root", root)
    assert after["outcome"] == {"flags": [], "child_flags": [], "original_count": 2}
    assert "已交付 · 已归档" in markdown(after)
    assert ledger.archived("alice", "root", root, revision=before["revision"])["outcome"] == expected
    assert w.read("alice", "mid", other)["outcome"] == attached["outcome"]
    assert attached["outcome"]["original_count"] == 0


def test_sub_order_progress_keeps_skip_separate_from_completion(nested):
    w = nested
    raw = declaration("leaf", tail=True)
    raw["slots"][0]["optional"] = True
    w.registry.register(load_pack(raw, version=2))
    mid = opening(w, "mid")
    child = spawn(w, "mid", mid)
    w.skip("alice", "leaf", child, "file")
    assert row(w, "mid", mid)["sub_order"]["progress"] == {"done": 0, "skipped": 1, "total": 2}
    deliver(w, "leaf", child, step="tail")
    archived = w.read("alice", "mid", mid)
    w.redo("alice", "leaf", child, "file")
    past = w.read("alice", "mid", mid, revision=archived["revision"])
    assert "progress" not in past["steps"][0]["sub_order"]
    assert past["outcome"]["child_flags"] == ["skipped"]


def test_cross_database_recovery_is_idempotent(nested, monkeypatch):
    w = nested
    mid = opening(w, "mid")
    child = spawn(w, "mid", mid)
    sync = w._sync_ancestors
    monkeypatch.setattr(w, "_sync_ancestors", lambda *a, **kw: None)
    deliver(w, "leaf", child)
    assert not w.store("mid").read_view("alice", mid)["goal_met"]
    monkeypatch.setattr(w, "_sync_ancestors", sync)
    view = w.read("alice", "mid", mid)
    assert view["goal_met"]
    assert w.read("alice", "mid", mid)["revision"] == view["revision"]
    # Retraction is recovered as well, even if the parent was already complete.
    monkeypatch.setattr(w, "_sync_ancestors", lambda *a, **kw: None)
    w.redo("alice", "leaf", child, "file")
    monkeypatch.setattr(w, "_sync_ancestors", sync)
    assert not w.read("alice", "mid", mid)["goal_met"]


class Effect:
    def prepare(self, doc, proposal):
        return proposal
    def execute(self, doc, prepared, request):
        if prepared.get("pending"):
            return ActionResult("pending", request)
        return ActionResult("received", request, {"receipt": "ok"})
    def reconcile(self, doc, request):
        return ActionResult("done", request, {"receipt": "ok"})


def with_action(w, kind):
    p = w.pack(kind)
    from pulla.work.pack import SlotSpec, Route
    slots = (*p.slots[:1], SlotSpec("effect", "外部写入", "执行", kind="action", expected_files=("receipt.json",)))
    w.registry.register(replace(p, version=2, slots=slots, routes=(Route("standard", "全程", (slots[0].id, "effect")),), actions={"effect": Effect()}))


def execute(w, kind, oid, pending=False):
    preview = w.prepare_action("alice", kind, oid, "effect", {"pending": pending})
    reply = w.submit_action("alice", kind, oid, "effect", token=preview["token"], user_confirmed=True)
    return reply if pending else adopt(w, "alice", reply)


@pytest.mark.parametrize("mutation", ["put", "redo", "skip", "delete", "close_step", "restore_step", "confirm"])
def test_ancestor_irreversible_guard(nested, mutation):
    w = nested
    with_action(w, "root")
    root = opening(w, "root")
    mid = spawn(w, "root", root)
    leaf = spawn(w, "mid", mid)
    deliver(w, "leaf", leaf)
    execute(w, "root", root)
    with pytest.raises(Conflict, match="上层工单.*不可逆"):
        if mutation == "put":
            deliver(w, "leaf", leaf, b"changed")
        elif mutation == "delete":
            w.delete("alice", "leaf", leaf)
        elif mutation == "confirm":
            w.confirm("alice", "leaf", leaf, "file", 2)
        else:
            getattr(w, mutation)("alice", "leaf", leaf, "file")


def test_fallback_downstream_does_not_lock_and_pending_child_does(nested):
    w = nested
    with_action(w, "root")
    root = opening(w, "root")
    mid = spawn(w, "root", root)
    leaf = spawn(w, "mid", mid)
    deliver(w, "leaf", leaf)
    w.put("alice", "root", root, "effect", uploads={"receipt.json": b"alternative"})
    w.redo("alice", "leaf", leaf, "file")
    assert not w.read("alice", "root", root)["goal_met"]
    with_action(w, "leaf")
    mid2 = opening(w, "mid")
    child2 = spawn(w, "mid", mid2)
    deliver(w, "leaf", child2)
    execute(w, "leaf", child2, pending=True)
    assert row(w, "mid", mid2)["sub_order"]["frozen"]
    for method in ("skip", "redo", "close_step"):
        with pytest.raises(Frozen):
            getattr(w, method)("alice", "mid", mid2, "part")
    adopt(w, "alice", w.reconcile("alice", "leaf", child2, "effect"))
    assert w.read("alice", "mid", mid2)["goal_met"]


def test_attachment_never_locks_or_retracts_source(nested):
    w = nested
    with_action(w, "mid")
    source = opening(w, "leaf", actor="bob")
    unfinished = opening(w, "leaf", actor="bob")
    deliver(w, "leaf", source, actor="bob")
    mid = opening(w, "mid")
    candidates = w.list_attachable_sub_orders("alice", "mid", mid, "part")
    assert source in {i["order_id"] for i in candidates["items"]}
    assert unfinished not in {i["order_id"] for i in candidates["items"]}
    attached = w.attach_sub_order("alice", "mid", mid, "part", "leaf", source)
    snap = attached["steps"][0]
    assert snap["sub_order"]["mode"] == "attached"
    assert not w.store("leaf").parent_slot_references(source)
    execute(w, "mid", mid)
    deliver(w, "leaf", source, body=b"new", actor="bob")
    latest = row(w, "mid", mid)
    assert latest["sub_order"]["latest_revision"] > latest["sub_order"]["revision"]
    assert w.get_artifact("alice", "mid", mid, latest["files"][0]["sha256"]) == b"report"
    assert w.read("alice", "mid", mid)["goal_met"]
    w.redo("bob", "leaf", source, "file")
    assert w.read("alice", "mid", mid)["goal_met"]


def test_disabled_template_keeps_inflight_and_attachment(nested):
    w = nested
    mid = opening(w, "mid")
    child = spawn(w, "mid", mid)
    w.registry.drop_current("leaf")
    deliver(w, "leaf", child)
    assert w.read("alice", "mid", mid)["goal_met"]
    mid2 = opening(w, "mid")
    with pytest.raises(Conflict, match="停用"):
        spawn(w, "mid", mid2)
    w.attach_sub_order("alice", "mid", mid2, "part", "leaf", child)
    assert w.read("alice", "mid", mid2)["goal_met"]


def test_private_attachment_and_parent_chain_do_not_leak(nested):
    w = nested
    w.registry.register(replace(w.pack("leaf"), version=2, visibility="private"))
    source = opening(w, "leaf", actor="bob")
    deliver(w, "leaf", source, actor="bob")
    mid = opening(w, "mid")
    assert not w.list_attachable_sub_orders("alice", "mid", mid, "part")["items"]
    from pulla.work.errors import Missing
    with pytest.raises(Missing):
        w.attach_sub_order("alice", "mid", mid, "part", "leaf", source)
    w.registry.register(replace(w.pack("mid"), version=2, visibility="private"))
    w.registry.register(replace(w.pack("leaf"), version=3, visibility="enterprise_archive"))
    private_parent = opening(w, "mid")
    child = spawn(w, "mid", private_parent)
    deliver(w, "leaf", child)
    shared = Ledger(w, w.access).archived("bob", "leaf", child)
    assert shared["parent_chain"] == []
    assert not any(r["type"] == "parent_slot" for r in shared["references"])


def test_file_collisions_and_concurrent_spawn(nested):
    from concurrent.futures import ThreadPoolExecutor
    w = nested
    raw = declaration("leaf", tail=True)
    raw["slots"][1]["expected_files"] = ["report.txt"]
    w.registry.register(load_pack(raw, version=2))
    mid = opening(w, "mid")
    with ThreadPoolExecutor(max_workers=2) as pool:
        children = list(pool.map(lambda _: spawn(w, "mid", mid), range(2)))
    assert children[0] == children[1]
    child = children[0]
    deliver(w, "leaf", child)
    w.put("alice", "leaf", child, "tail", uploads={"report.txt": b"second"})
    files = row(w, "mid", mid)["files"]
    assert {f["filename"] for f in files} == {"report.txt", "tail-report.txt"}
    assert {w.get_artifact("alice", "mid", mid, f["sha256"]) for f in files} == {b"report", b"second"}


def test_recovery_repairs_reverse_reference_and_read_permissions(nested):
    w = nested
    mid = opening(w, "mid")
    child = spawn(w, "mid", mid)
    w.store("leaf").remove_reference(child, "parent_slot", f"mid:{mid}:part")
    deliver(w, "leaf", child)
    assert w.read("alice", "mid", mid)["goal_met"]
    assert w.store("leaf").parent_slot_references(child) == [("mid", mid, "part")]
    # Copied originals belong to the parent; source privacy is not inherited as
    # permission to view the child's conversation, steps or its parent pointers.
    private_leaf = replace(w.pack("leaf"), version=2, visibility="private")
    w.registry.register(private_leaf)
    mid2 = opening(w, "mid")
    child2 = spawn(w, "mid", mid2)
    deliver(w, "leaf", child2)
    share = Ledger(w, w.access).archived("bob", "mid", mid2)
    assert share["steps"][0]["sub_order"]["can_access"] is False
    sha = share["steps"][0]["files"][0]["sha256"]
    assert Ledger(w, w.access).artifact("bob", "mid", mid2, sha) == b"report"


def test_template_permission_required_to_derive(nested):
    from types import SimpleNamespace
    from pulla.templates.access import Forbidden
    w = nested
    mid = opening(w, "mid")
    w.access = Access(frozenset(), directory=SimpleNamespace(includes=lambda a, k: k != "leaf", roles_for=lambda a: []))
    with pytest.raises(Forbidden):
        spawn(w, "mid", mid)


@pytest.fixture
def nested_site(tmp_path, nested):
    from pulla.server.app import create_app
    from starlette.testclient import TestClient
    app = create_app(tmp_path / "site", registry=nested.registry, access=Access(frozenset({"alice"})),
                     include_issue_triage=False, environ={})
    return app.state.harness, TestClient(app, headers={"X-Pulla-Actor": "alice"})


def test_studio_rejects_sub_order_confirmation_and_clears_old_gate(nested_site):
    from pulla.templates.board import operate
    h, _ = nested_site
    t = h.sessions.workbench.templates
    tid = t.create("alice", title="确认边界")["id"]
    raw = declaration("editable")
    raw["routes"][0]["confirm"] = ["file"]
    saved = t.save_draft("alice", tid, raw)
    sub = {"id": "file", "kind": "sub_order", "sub_kind": "leaf", "expected_files": []}
    args = {"lamp": sub, "draft_no": saved["draft"]["draft_no"]}
    with pytest.raises(ValueError, match="不支持额外人工确认"):
        operate(t, "alice", tid, "UpsertLamp", {**args, "confirm": True})
    detail = operate(t, "alice", tid, "UpsertLamp", args)
    assert not detail["draft"]["body"]["routes"][0]["confirm"]
    # Raw JSON/assistant updates cannot bypass the publish contract either.
    raw = detail["draft"]["body"]
    raw["routes"][0]["confirm"] = ["file"]
    t.save_draft("alice", tid, raw)
    with pytest.raises(Conflict, match="不支持额外人工确认"):
        t.publish("alice", tid, confirmed=True)


@pytest.mark.parametrize("with_board", [False, True])
def test_switch_work_order_stays_in_live_derived_tree(nested_site, with_board):
    from pulla.harness.bindings import _work_tools
    h, c = nested_site
    w, board = h.work, h.sessions.workbench
    parent = opening(w, "mid")
    child = spawn(w, "mid", parent)
    unrelated = opening(w, "mid")
    sid = h.sessions.create("alice")["id"]
    board.focus_session_order("alice", sid, "mid", parent)
    h.sessions.store.record_turn("alice", sid, "switch-turn")
    active = {}
    tools = {t.name: t.handler for t in _work_tools(w, "alice", "mid", parent,
        board=board if with_board else None, session_id=sid, active=active)}
    switch = tools["SwitchWorkOrder"]
    assert switch({"kind": "leaf", "order_id": child})["active_order_id"] == child
    assert switch({"kind": "mid", "order_id": parent})["active_order_id"] == parent
    events_before = h.sessions.store.get_turn("alice", sid, "switch-turn")["events"]
    with pytest.raises(Conflict, match="同一棵派生工单树"):
        switch({"kind": "mid", "order_id": unrelated})
    response = c.post(f"/api/sessions/{sid}/focus-work", json={"kind": "mid", "order_id": unrelated})
    assert response.status_code == 409
    response = c.post(f"/api/work/mid/{unrelated}/steps/part/spawn-sub-order", json={"session_id": sid})
    assert response.status_code == 409
    assert not w.store("mid").read("alice", unrelated)["sub_orders"]
    assert active["order_id"] == parent
    assert h.sessions.store.get("alice", sid)["work_id"] == parent
    assert h.sessions.store.get_turn("alice", sid, "switch-turn")["events"] == events_before
    # A detached child and an attached archive are not members of the live tree.
    deliver(w, "leaf", child)
    w.redo("alice", "mid", parent, "part")
    with pytest.raises(Conflict, match="同一棵派生工单树"):
        switch({"kind": "leaf", "order_id": child})
    w.attach_sub_order("alice", "mid", parent, "part", "leaf", child)
    with pytest.raises(Conflict, match="同一棵派生工单树"):
        switch({"kind": "leaf", "order_id": child})
    h.sessions.store.finish_turn("switch-turn", "completed")


def test_http_spawn_capture_child_returns_parent_focus(nested_site):
    h, c = nested_site
    w = h.work
    class Capture:
        def capture(self, doc):
            return {"ok": True}
    raw = declaration("leaf")
    raw["slots"][0].update(kind="capture", handler="auto.capture", expected_files=["snapshot.json"])
    handlers = HandlerRegistry().register_capture("auto.capture", Capture())
    w.registry.register(load_pack(raw, version=2, handlers=handlers))
    parent = opening(w, "mid")
    sid = h.sessions.create("alice")["id"]
    h.sessions.workbench.focus_session_order("alice", sid, "mid", parent)
    result = c.post(f"/api/work/mid/{parent}/steps/part/spawn-sub-order", json={"session_id": sid})
    assert result.is_success, result.text
    payload = result.json()
    assert payload["child"]["order_id"] != parent
    focus = payload["focus"]
    assert focus["order_id"] == payload["child"]["order_id"] and not focus["goal_met"]
    from receipt_support import capture_web
    focus = capture_web(c, focus)
    done = c.post(f"/api/work/leaf/{focus['order_id']}/steps/file/complete", json={
        "session_id": sid, "receipt_ids": [focus["steps"][0]["receipts"][0]["receipt_id"]], "revision": focus["revision"],
    })
    assert done.is_success, done.text
    assert done.json()["order_id"] == parent and done.json()["goal_met"]
    assert done.json()["popped_from_sub_order"]["order_id"] == payload["child"]["order_id"]
    assert h.sessions.store.get("alice", sid)["work_id"] == parent


def test_harness_one_turn_focus_pop_and_compaction(nested_site, monkeypatch):
    from pulla.harness.bindings import chat_request
    h, client = nested_site
    w, sessions, board = h.work, h.sessions, h.sessions.workbench
    monkeypatch.setattr(h.skills, "work_skills", lambda actor, view, **kw: [{"name": view["kind"] + "_method"}])
    root = opening(w, "root")
    sid = sessions.create("alice")["id"]
    board.focus_session_order("alice", sid, "root", root)
    sessions.store.record_turn("alice", sid, "nested-turn")
    request = chat_request(session_id=sid, actor="alice", text="完成这张工单", workspace=sessions.workspace("alice", sid),
        skills=h.skills, frozen_mcp={}, mcp_service=h.mcp, work_service=w, board=board,
        session_store=sessions.store, work={"kind": "root", "order_id": root}, turn_id="nested-turn")
    tools = {tool.name: tool.handler for tool in request.tools}
    mid = tools["OpenSubOrder"]({"step": "part", "order_id": root})
    assert mid["recommended_skills"] == ["mid_method"]
    leaf = tools["OpenSubOrder"]({"step": "part", "order_id": mid["active_order_id"]})
    assert leaf["active_step_ids"] == ["file"]
    assert leaf["recommended_skills"] == ["leaf_method"]
    assert request.refresh_work()["view"]["order_id"] == leaf["active_order_id"]
    with pytest.raises(ValueError, match="SwitchWorkOrder"):
        tools["PutWorkSlot"]({"order_id": root, "slot": "file"})
    artifact = tools["PutWorkArtifact"]({"content": "final report"})
    result = tools["PutWorkSlot"]({"order_id": leaf["active_order_id"], "slot": "file",
        "files": [{"filename": "report.txt", "sha256": artifact["sha256"]}]})
    assert result["active_order_id"] == root and result["active_step_ids"] == ["tail"]
    assert result["recommended_skills"] == ["root_method"]
    assert "已自动点亮" in result["attention"] and "后续" in result["attention"]
    assert sessions.store.get("alice", sid)["work_id"] == root
    assert request.refresh_work()["view"]["order_id"] == root
    events = sessions.store.get_turn("alice", sid, "nested-turn")["events"]
    focus = [e["data"]["work"] for e in events if e["type"] == "work_focus"]
    assert [v["order_id"] for v in focus] == [mid["order_id"], leaf["order_id"], root]
    assert focus[-1]["popped_from_sub_order"]["subject"] == leaf["subject"]
    final = tools["PutWorkSlot"]({"slot": "tail", "files": [{"filename": "tail.txt", "sha256": artifact["sha256"]}]})
    assert final["goal_met"]
    # A person may change focus between calls; compaction must read that focus as well.
    board.focus_session_order("alice", sid, "leaf", leaf["order_id"])
    assert request.refresh_work()["view"]["order_id"] == leaf["order_id"]
    assert tools["SwitchWorkOrder"]({"kind": "root", "order_id": root})["active_order_id"] == root
    sessions.store.finish_turn("nested-turn", "completed")


def test_sub_order_http_scope_focus_and_private_boundaries(nested_site):
    h, c = nested_site
    w = h.work
    p = w.pack("leaf")
    w.registry.register(replace(p, version=2, opening_fields=({"name": "project", "label": "项目编号", "required": True},)))
    parent = opening(w, "mid")
    sid = h.sessions.create("alice")["id"]
    path = f"/api/work/mid/{parent}/steps/part"
    missing = c.post(path + "/spawn-sub-order", json={"session_id": sid})
    assert missing.status_code == 400
    assert missing.json()["detail"]["missing_opening_fields"][0]["name"] == "project"
    result = c.post(path + "/spawn-sub-order", json={"session_id": sid, "scope": {"project": "P-42"}})
    assert result.is_success, result.text
    child = result.json()["child"]
    assert h.sessions.store.get("alice", sid)["work_id"] == child["order_id"]
    assert c.post(path + "/spawn-sub-order", json={}).json()["reused"]
    response = c.post(f"/api/sessions/{sid}/focus-work", json={"kind": "mid", "order_id": parent})
    assert response.is_success and response.json()["order_id"] == parent
    assert c.post(f"/api/sessions/{sid}/focus-work", headers={"X-Pulla-Actor": "bob"}, json={"kind": "mid", "order_id": parent}).status_code == 404
    outsider_sid = h.sessions.create("bob")["id"]
    other = opening(w, "mid")
    assert c.post(f"/api/work/mid/{other}/steps/part/spawn-sub-order", json={"session_id": outsider_sid, "scope": {"project": "X"}}).status_code == 404
    assert not w.store("mid").read("alice", other)["sub_orders"]
    deliver(w, "leaf", child["order_id"])
    candidates = c.get(f"/api/work/mid/{other}/steps/part/attachable-sub-orders").json()
    assert candidates["total"] == 1
    attached = c.post(f"/api/work/mid/{other}/steps/part/attach-sub-order", json={"child_kind": "leaf", "child_order_id": child["order_id"], "session_id": sid})
    assert attached.is_success and attached.json()["goal_met"], attached.text


def test_sub_order_full_auto_authorizes_current_child(nested_site):
    from pulla.harness.bindings import chat_request
    h, c = nested_site
    w = h.work
    with_action(w, "leaf")
    parent = opening(w, "mid")
    sid = h.sessions.create("alice")["id"]
    h.sessions.workbench.focus_session_order("alice", sid, "mid", parent)
    consent = c.patch(f"/api/sessions/{sid}/permission", json={"permission_level": "full_auto", "full_auto_consent": {"terms_accepted": True, "confirm_steps": 2}})
    assert consent.is_success, consent.text
    h.sessions.store.record_turn("alice", sid, "auto-sub-turn")
    req = chat_request(session_id=sid, actor="alice", text="办理子项", workspace=h.sessions.workspace("alice", sid),
        skills=h.skills, frozen_mcp={}, mcp_service=h.mcp, work_service=w, board=h.sessions.workbench,
        session_store=h.sessions.store, work={"kind": "mid", "order_id": parent}, turn_id="auto-sub-turn")
    tools = {t.name: t.handler for t in req.tools}
    child = tools["OpenSubOrder"]({"step": "part"})
    tools["PutWorkSlot"]({"slot": "file", "uploads": {"report.txt": b"complete"}})
    received = tools["PrepareWorkAction"]({"order_id": child["order_id"], "step": "effect", "proposal": {}})
    assert not received["goal_met"] and received["active_order_id"] == child["order_id"]
    done = tools["CompleteWorkStep"]({"order_id": child["order_id"], "step": "effect",
                                      "receipt_ids": [received["receipt"]["receipt_id"]]})
    assert done["active_order_id"] == parent and done["goal_met"]
    assert row(w, "mid", parent)["sub_order"]["has_fallback"] is False
    effect = w.read("alice", "leaf", child["order_id"])["steps"][1]
    assert effect["confirmation_mode"] == "full_auto" and effect["state"] == "done"
    h.sessions.store.finish_turn("auto-sub-turn", "completed")


def test_deleted_derived_child_can_be_replaced(nested):
    w = nested
    parent = opening(w, "mid")
    child = spawn(w, "mid", parent)
    w.delete("alice", "leaf", child)
    replacement = w.spawn_sub_order("alice", "mid", parent, "part")
    assert not replacement["reused"] and replacement["child"]["order_id"] != child
    deliver(w, "leaf", replacement["child"]["order_id"])
    assert w.read("alice", "mid", parent)["goal_met"]


def test_visual_rehearsal_child_completion_is_isolated(nested_site):
    from pulla.server.builder import run_trial
    h, _ = nested_site
    templates = h.sessions.workbench.templates
    draft = templates.create("alice", title="子单预演")
    templates.save_draft("alice", draft["id"], declaration("preview_root", "leaf", tail=True))
    args = {"mode": "rehearsal", "scope": {"route": "standard"}}
    opened = run_trial(h.sessions.workbench, "alice", draft["id"], args)
    done = run_trial(h.sessions.workbench, "alice", draft["id"], {**args, "op": "sub-order", "order_id": opened["order_id"], "step": "part"})
    assert done["steps"][0]["state"] == "done" and done["steps"][1]["state"] == "todo"
    assert done["steps"][0]["files"][0]["filename"] == "sub_order_preview.txt"
    assert Ledger(h.work, h.work.access).search("alice")["items"] == []
