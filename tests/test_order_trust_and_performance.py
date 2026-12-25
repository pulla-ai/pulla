"""Trust boundaries and page-sized work at the public work-order entry points."""
import asyncio
import json
from dataclasses import replace
from threading import Lock

import httpx
import pytest

from pulla.executor import EngineSurface, focus
from pulla.harness.adapter import HarnessAdapter
from pulla.harness.bindings import _work_tools
from pulla.server.app import create_app
from pulla.work import Registry, line, parameters
from pulla.work.declaration import load_pack
from pulla.work.pack import BusinessPack, Route, SlotSpec
from pulla.work.preview import action_target, current_snapshot
from pulla.work.store import Store


def test_action_snapshot_and_target_require_an_explicit_link():
    def slot(id, kind, ref):
        return SlotSpec(id, id, "", kind, handler="connector." + id, connector_tool=ref, credential_slot="shared")

    slots = (slot("read_a", "capture", "orders.lookup"), slot("read_b", "capture", "returns.lookup"),
             slot("write_a", "action", "orders.update"))
    ids = tuple(s.id for s in slots)
    pack = BusinessPack("orders", "Orders", slots, (Route("all", "All", ids),), {"all": "Receipt"},
                        connector_names={"orders.update": "Orders API"})
    doc = line.new_order(ids, (), ["write_a"])
    for s in slots[:2]:
        doc["slots"][s.id] = {"data": {"from": s.id}}
    assert current_snapshot(pack, doc, "write_a") is None
    assert action_target(pack, "write_a", {"after": {"order_id": "ORD-123"}})["identifier"] == ""
    assert action_target(pack, "write_a", {"target_identifier": "ORD-123"}) == {
        "system": "Orders API", "identifier": "ORD-123"}

    explicit = replace(pack, slots=(*slots[:2], replace(slots[2], compare_step="read_b")))
    assert current_snapshot(explicit, doc, "write_a") == {"from": "read_b"}
    doc["slots"]["read_b"]["provenance"] = "self_reported"
    assert current_snapshot(explicit, doc, "write_a") is None
    doc["line"].remove("read_a")
    assert current_snapshot(pack, doc, "write_a") is None
    doc["skipped"]["read_b"] = "no receipt"
    assert current_snapshot(explicit, doc, "write_a") is None


def test_shared_credential_or_namespace_does_not_prove_a_shared_target():
    def source(name, kind, handler, credential=""):
        return SlotSpec(name, name, "", kind, handler=handler, credential_slot=credential)

    slots = (source("first", "capture", "local.lookup", "warehouse"),
             source("recent", "capture", "issues.read"),
             source("write", "action", "issues.update", "warehouse"))
    ids = tuple(s.id for s in slots)
    pack = BusinessPack("cases", "Cases", slots, (Route("all", "All", ids),), {"all": "Complete"})
    doc = line.new_order(ids, ())
    doc["slots"] = {s.id: {"data": {"id": s.id}} for s in slots[:2]}
    assert current_snapshot(pack, doc, "write") is None
    doc["line"].remove("first")
    assert current_snapshot(pack, doc, "write") is None


def test_required_proposal_rejects_trial_default_but_keeps_optional_defaults():
    fields = parameters.schema([
        {"name": "order", "type": "string", "label": "订单", "required": True, "default": "JD-1001"},
        {"name": "count", "type": "integer", "default": 0},
        {"name": "approved", "type": "boolean", "required": True, "default": True},
    ])
    offered = parameters.proposal_fields({"param_schema": fields})
    assert fields[0]["default"] == "JD-1001" and "default" not in offered[0]
    for missing in (None, "", "   "):
        with pytest.raises(ValueError, match="订单.*order"):
            parameters.normalize(fields, {"order": missing, "approved": False})
    assert parameters.normalize(fields, {"order": "JD-2002", "approved": False}) == {
        "order": "JD-2002", "count": 0, "approved": False}


def delivery_pack(length):
    ids = [f"delivery_{n:02d}" for n in range(length)]
    return load_pack({
        "kind": "deliveries", "title": "Receipts", "goals": {"full": "All receipts"},
        "slots": [{"id": s, "label": s, "kind": "delivery", "description": "Deliver the original receipt.",
                   "expected_files": [s + ".md"]} for s in ids],
        "routes": [{"id": "full", "label": "All", "steps": ids}],
    })


def test_long_order_tool_keeps_recent_receipts_and_early_originals(tmp_path, backend):
    pack = delivery_pack(50)
    app = create_app(tmp_path, registry=Registry([pack]), include_issue_triage=False, environ={})
    work = app.state.work
    oid = work.open("member", pack.kind, "Receipts", {"goal": "full"}, approved_goal="full")["order_id"]
    tool = HarnessAdapter(EngineSurface(work))
    board = app.state.harness.sessions.workbench
    tools = {t.name: t.handler for t in _work_tools(work, "member", pack.kind, oid, board=board)}
    args = {"kind": pack.kind, "order_id": oid}
    with pytest.raises(ValueError, match="读取") as error:
        tools["ReadWorkFile"]({"order_id": "unrelated"})
    assert "写入" not in str(error.value)
    for n, slot in enumerate(pack.slots, 1):
        result = tools["PutWorkSlot"]({
            "slot": slot.id, "data": {"summary": slot.id + " receipt details " * 44},
            "uploads": {slot.expected_files[0]: f"original {n}".encode()},
        })
        assert not result["rejected"]
        if n == 46:
            raw = work.read("member", pack.kind, oid)
            raw_bytes = len(json.dumps(raw).encode())
            tool_bytes = len(json.dumps(result).encode())
            print(f"{backend} step 46: full={raw_bytes}, agent={tool_bytes} bytes")
            assert tool_bytes < raw_bytes / 3
            assert {k for k in result["steps"][0]} == {"id", "label", "state", "filenames"}
            assert result["steps"][0]["filenames"] == ["delivery_00.md"]
            assert result["steps"][44:47] == raw["steps"][44:47]
            assert result["attention"] == focus(raw)
            assert result["steps"][46]["expected_files"] == ["delivery_46.md"]
            recalled = tools["ReadWorkFile"]({"step": "delivery_00", "filename": "delivery_00.md"})
            assert recalled["text"] == "original 1"
    assert result["goal_met"]
    assert tool.handle("member", "ReadWork", args)["steps"] == result["steps"]


def test_concurrent_ledger_hydrates_only_the_globally_selected_page(tmp_path, backend, monkeypatch):
    base = delivery_pack(1)
    packs = [replace(base, kind=f"receipts_{n}") for n in range(4)]
    app = create_app(tmp_path, registry=Registry(packs), include_issue_triage=False, environ={})
    work = app.state.work
    expected = []
    for n in range(5):
        for p in packs:
            oid = work.open("member", p.kind, f"Receipt {n}", {"goal": "full"}, approved_goal="full")["order_id"]
            expected.insert(0, oid)
    work.open("peer", packs[0].kind, "Private draft", {"goal": "full"}, approved_goal="full")
    # Observe real rendering on the request path, after the unrelated writes have completed.
    rendered = []
    lock = Lock()
    render = Store.render

    def count(store, doc):
        with lock:
            rendered.append(doc["order_id"])
        return render(store, doc)

    monkeypatch.setattr(Store, "render", count)
    async def batch():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"X-Pulla-Actor": "member"}) as client:
            async def get_page(i):
                offset = i % 7
                response = await client.get("/api/ledger", params={"scope": "mine", "offset": offset, "limit": 3})
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["total"] == 20 and body["more"]
                assert [row["order_id"] for row in body["items"]] == expected[offset:offset+3]
            await asyncio.gather(*(get_page(i) for i in range(30)))
    asyncio.run(batch())
    assert len(rendered) == 30 * 3
