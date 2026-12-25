"""One authorized revision and one receipt per submission, across client surfaces."""
from receipt_support import adopt
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from threading import Barrier

import pytest

from pulla.harness.bindings import _work_tools
from pulla.harness.chat import ChatHandler
from pulla.sessions.workspace import Workspace
from pulla.templates.schema import normalize_draft
from pulla.work.errors import Conflict
from pulla.work.pack import SlotSpec
from pulla.work.sealed_runner import SealedHandler
from test_mcp_server import Site, bearer
from test_order_trust_and_performance import delivery_pack


def test_visibility_and_personal_content_require_explicit_changes(tmp_path, backend):
    site = Site(tmp_path)
    for bad in (None, "", "privat", False, []):
        with pytest.raises(ValueError, match="可见性"):
            normalize_draft({"visibility": bad})
    assert normalize_draft({})["visibility"] == "enterprise_archive"
    templates = site.app.state.templates
    tid = templates.create("editor")["id"]
    templates.save_draft("editor", tid, {"title": "内部原件", "visibility": "private"})
    assert templates.save_draft("editor", tid, {"title": "更名"})["draft"]["body"]["visibility"] == "private"
    skills = site.app.state.harness.skills
    skills.save_personal("staff", name="guide", body="personal notes")
    skills.publish("editor", name="guide", body="company guide")
    def install(value):
        return site.web.post("/api/skills/guide/install", json={"overwrite_personal": value},
                             headers=bearer(site.sessions["staff"]))
    for bad in ("false", "true", 1, None, []):
        assert install(bad).status_code == 400
    assert install(False).status_code == 409
    assert "personal notes" in skills.detail("staff", "guide")["body"]
    assert install(True).status_code == 200


def test_workspace_override_is_not_an_enterprise_read(tmp_path, backend):
    site = Site(tmp_path)
    skills = site.app.state.harness.skills
    token = site.create("staff")["token"]
    skills.publish("editor", name="guide", body="company v1", files={"references/units.md": b"cents"})
    skills.install("staff", "guide", version=1)
    skills.publish("editor", name="guide", body="company v2", files={"references/units.md": b"yuan"})
    workspace = Workspace(tmp_path / "session")
    workspace.write("skills/guide/SKILL.md", "# Local draft\nlocal units")
    handler = ChatHandler(workspace=workspace, skills=skills, actor="staff")
    draft = handler.handle("ReadSkill", {"name": "guide"})
    assert draft["source"] == "workspace" and draft["version"] is None and "local units" in draft["body"]
    assert not skills.usage_stats("editor", scope="enterprise")
    assert skills.inventory("staff")[0]["usage_count"] == 0
    pinned = site.tool(token, "list_skills")["items"][0]
    assert pinned["version"] == pinned["pin_version"] == 1 and not pinned["follow_latest"]
    args = {"name": "guide", "file": "references/units.md"}
    assert site.tool(token, "read_skill", args)["content"] == "cents"
    skills.set_mandatory("editor", "guide", True)
    enforced = handler.handle("ReadSkill", {"name": "guide"})
    assert enforced["version"] == 2 and "company v2" in enforced["body"]
    assert site.tool(token, "read_skill", args)["content"] == "yuan"
    skills.set_mandatory("editor", "guide", False)
    assert site.tool(token, "read_skill", args)["version"] == 1
    assert handler.handle("ReadSkill", {"name": "guide"})["source"] == "workspace"
    assert skills.usage_stats("editor", scope="enterprise")[0]["loads"] == 4


def test_web_and_mcp_cannot_both_replace_the_same_revision(tmp_path, backend):
    site = Site(tmp_path)
    token = site.create("staff")["token"]
    headers = bearer(site.sessions["staff"])
    opened = site.tool(token, "open_order", {"kind": "document_release", "intent": "归档简报"})
    ref = {"kind": opened["kind"], "order_id": opened["order_id"], "step": "file"}
    original = site.tool(token, "submit_step", {
        **ref, "files": [{"filename": "brief.md", "content_text": "original"}],
    })
    revision = original["revision"]
    url = f"/api/work/document_release/{opened['order_id']}"
    sha = site.web.post(url + "/artifacts", headers=headers, content=b"web").json()["sha256"]
    files = [{"filename": "brief.md", "sha256": sha}]
    deliver = url + "/steps/file/deliver"
    for extra in ({}, {"revision": True}, {"revision": revision - 1}):
        assert site.web.post(deliver, headers=headers, json={"files": files, **extra}).status_code == 409
    ready = Barrier(2, timeout=5)

    def web_edit():
        ready.wait()
        response = site.web.post(deliver, headers=headers, json={"files": files, "revision": revision})
        assert response.status_code in (200, 409)
        return response.json() if response.status_code == 200 else None

    def mcp_edit():
        ready.wait()
        response = site.rpc(token, "tools/call", {"name": "pulla_submit_step", "arguments": {
            **ref, "revision": revision, "files": [{"filename": "brief.md", "content_text": "mcp"}],
        }}).json()["result"]
        if response.get("isError"):
            assert "工单已更新" in response["content"][0]["text"]
            return None
        return response["structuredContent"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(web_edit), pool.submit(mcp_edit)]
        web, mcp = (future.result(timeout=10) for future in attempts)
    assert bool(web) != bool(mcp)
    receipt = (web or mcp)["submitted_receipt"]
    current = site.web.get(url, headers=headers).json()
    assert receipt["revision"] == current["revision"] == revision + 1
    expected = sha if web else sha256(b"mcp").hexdigest()
    assert receipt["files"][0]["sha256"] == current["steps"][0]["files"][0]["sha256"] == expected
    assert not site.effect.receipts


def test_revision_and_receipt_belong_to_accepted_files(tmp_path, backend, monkeypatch):
    s = Site(tmp_path)
    work = s.app.state.work
    work.registry.register(delivery_pack(2))
    token = s.create("staff")["token"]
    opened = s.tool(token, "open_order", {"kind": "deliveries", "intent": "季度对账"})
    oid = opened["order_id"]
    ref = {"kind": "deliveries", "order_id": oid}
    args = ("staff", "deliveries", oid)
    step = "delivery_00"
    def payload(text):
        return {**ref, "step": step, "files": [{"filename": step + ".md", "content_text": text}]}
    first = s.tool(token, "submit_step", payload("original"))
    work.put(*args, "delivery_01", uploads={"delivery_01.md": b"report"})
    for extra in ({}, {"revision": first["revision"]}):
        s.tool(token, "submit_step", {**payload("old"), **extra}, error=True)
    tools = {t.name: t.handler for t in _work_tools(work, *args)}
    request = {"slot": step, "uploads": {step + ".md": b"old"}}
    assert tools["PutWorkSlot"](request)["rejected"]
    assert tools["PutWorkSlot"]({**request, "revision": first["revision"]})["rejected"]
    curr = work.read(*args)
    assert curr["goal_met"] and curr["revision"] == 3
    put = work.put
    def with_interleaved_edit(*params, **kwargs):
        # A second editor commits between the first commit and refreshing the live card.
        result = put(*params, **kwargs)
        put(*args, step, uploads={step + ".md": b"later"}, revision=result["revision"])
        return result
    monkeypatch.setattr(work, "put", with_interleaved_edit)
    card = s.tool(token, "submit_step", {**payload("mine"), "revision": 3})
    receipt = card["submitted_receipt"]
    assert receipt["order_id"] == oid and receipt["revision"] == 4 and card["revision"] == 5
    assert receipt["files"][0]["sha256"] == sha256(b"mine").hexdigest()
    assert card["steps"][0]["files"][0]["sha256"] == sha256(b"later").hexdigest()
    file = work.put_artifact(*args, b"native")
    native = tools["PutWorkSlot"]({"slot": step, "files": [{**file, "filename": step + ".md", "size": 1}], "revision": 5})
    assert native["submitted_receipt"]["revision"] == 6
    assert native["submitted_receipt"]["files"] == [{"sha256": file["sha256"], "filename": step + ".md", "size": 6}]


def test_dispatch_and_reconciliation_use_the_same_checked_base(tmp_path, backend, monkeypatch):
    from pulla.work import WorkService, Registry
    base = ["https://one.example"]
    handler = SealedHandler({
        "driver": "http_declarative", "kind": "action", "connector_tool": "notes.write",
        "relative_endpoint": "notes", "relative_reconcile_endpoint": "status", "sync_receipt": False,
        "allowed_hosts": ["one.example", "two.example"], "param_schema": [],
        "test": {"execute": "https://one.example/notes", "reconcile": "https://one.example/status"},
        "prod": {"execute": "https://one.example/notes", "reconcile": "https://one.example/status"},
    }, environment="prod", secrets=None, mcp=None)
    handler.production_base = lambda ref: base[0]
    calls = []
    def fake_http(phase, data, credentials, config, request_id):
        # A directory edit AFTER the dispatch claim must not retarget the network call.
        base[0] = "https://two.example"
        calls.append(handler._http_url(config, phase))
        return {"request": request_id, "status": "pending" if phase == "execute" else "done"}
    monkeypatch.setattr(handler, "http", fake_http)
    slot = SlotSpec("delivery_00", "记录", "记录", "action", expected_files=("receipt.json",))
    pack = replace(delivery_pack(1), slots=(slot,), actions={slot.id: handler})
    w = WorkService(tmp_path, Registry([pack]))
    oid = w.open("alice", pack.kind, "memo", {"goal": "full"}, approved_goal="full")["order_id"]
    args = ("alice", pack.kind, oid, slot.id)
    preview = w.prepare_action(*args, {})
    base[0] = "https://two.example"
    with pytest.raises(Conflict):
        w.submit_action(*args, token=preview["token"], user_confirmed=True)
    assert calls == []
    base[0] = "https://one.example"
    pending = w.submit_action(*args, token=preview["token"], user_confirmed=True)
    assert adopt(w, args[0], w.reconcile(*args, request_id=pending["receipt"]["request_id"]))["goal_met"]
    assert calls == ["https://one.example/notes", "https://one.example/status"]
    assert handler._http_url(handler.spec, "execute") == "https://two.example/notes"
