"""Shared read paths for chat, schedules, Web and Pulla MCP."""

import base64
import json

import pytest
from test_mcp_server import BODY, Site, bearer
from test_raw_receipts import wire as wire

from pulla.harness.bindings import chat_request
from pulla.harness.chat import skill_index
from pulla.templates.access import Forbidden
from pulla.work.declaration import load_pack
from pulla.work.handlers import HandlerRegistry
from pulla.work.sealed_runner import SealedHandler


@pytest.fixture
def site(tmp_path, backend):
    return Site(tmp_path)


def lookup(site, handler):
    lookup = {"id": "check", "label": "核对", "description": "检查当前状态", "kind": "capture",
              "expected_files": ["evidence.json"], "handler": "lookup"}
    spec = {"kind": "balance_check", "title": "查账", "goals": {"full": "校验", "fast": "查询"},
            "opening_fields": [{"name": "store", "label": "门店", "required": True, "type": "string"}],
            "slots": [BODY["slots"][0], lookup],
            "routes": [{"id": "full", "label": "校验", "steps": ["file", "check"]},
                       {"id": "fast", "label": "查询", "steps": ["check"]}]}
    site.app.state.work.registry.register(load_pack(spec, handlers=HandlerRegistry().register_capture("lookup", handler)))
    return spec["kind"]


def test_standalone_evidence_from_chat_job_and_mcp(site, wire):
    base, wire_responses, calls = wire
    handler = SealedHandler({"kind": "capture", "driver": "http_declarative",
                             "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                             "param_schema": [{"name": "store_id", "type": "string", "required": True}],
                             "input_bindings": {"store_id": {"from": "scope", "key": "store", "locked": True}},
                             "test": {"capture": base + "/400"}}, environment="test", secrets=None, mcp=None)
    kind = lookup(site, handler)
    token = site.create("staff")["token"]
    peer = site.create("peer")["token"]
    sessions = site.app.state.harness.sessions
    sid = sessions.create("staff")["id"]
    board = sessions.workbench
    skills = site.app.state.harness.skills
    skills.save_personal("staff", name="balance-method", title="核算依据", description="月度对账", body="绝不默认注入这一段。")
    info = site.tool(token, "whoami")
    assert "balance-method" in str(info["skills"]) and "绝不默认" not in str(info)
    text = site.rpc(token, "tools/call", {"name": "pulla_whoami", "arguments": {}}).json()["result"]["content"][0]["text"]
    assert "balance-method" in text and "绝不默认" not in text
    start = len(calls)
    args = {"kind": kind, "step": "check", "scope": {"route": "fast", "store": "S01"}}
    template = site.tool(token, "list_templates", {"kind": kind})["templates"][0]
    assert template["read_sources"][0]["handler"] == "lookup"
    for scheduled in (False, True):
        req = chat_request(session_id=sid, actor="staff", text="核对", workspace=sessions.workspace("staff", sid),
                           skills=skills, frozen_mcp={"services": [], "tools": []}, mcp_service=None,
                           board=board, work_service=site.app.state.work, runtime_name="sdk", non_interactive=scheduled)
        assert "balance-method" in req.system_prompt and "绝不默认" not in req.system_prompt
        tools = {t.name: t for t in req.tools}
        assert tools["ListWorkTemplates"].handler({"kind": kind})["templates"][0]["read_sources"]
        query = tools["QueryWorkSource"]
        assert query.auto_allow and query.input_schema["required"] == ["kind", "step"]
        assert query.handler(args)["evidence"] == json.loads(wire_responses[400][0])
    item = site.tool(token, "query_source", args)
    assert item["effective_inputs"] == {"store_id": "S01"}
    assert item["http_status"] == 400 and item["evidence"] == json.loads(wire_responses[400][0])
    assert item["archived"] is False and item["captured_at"] and item["route"] == "fast"
    assert not sessions.store.work_context("staff", sid)["work_id"]
    assert not site.tool(token, "search_orders", {"kind": kind})["items"]
    for invalid in ({"scope": {"store": "S01"}}, {"scope": {"route": "fast"}},
                    {"scope": {"route": "full", "store": "S01"}}, {"handler": "other"},
                    {"step": "file"}, {"proposal": {"store_id": "other"}}):
        site.tool(token, "query_source", {**args, **invalid}, error=True)
    site.tool(token, "query_source", {"kind": BODY["kind"], "step": "record"}, error=True)
    site.accounts.save_policy(kind, {"access_mode": "scoped", "allowed_actors": ["staff"], "allowed_groups": []})
    site.tool(peer, "query_source", args, error=True)
    with pytest.raises(Forbidden):
        board.query_source("peer", **args)
    pack = site.app.state.work.pack(kind)
    pack.step_captures["check"] = {"lookup": handler, "other_source": handler}
    site.tool(token, "query_source", args, error=True)
    assert site.tool(token, "query_source", {**args, "handler": "lookup"})["handler"] == "lookup"
    handler.spec["reads_slots"] = ["file"]
    assert not site.tool(token, "list_templates", {"kind": kind})["templates"][0]["read_sources"]
    site.tool(token, "query_source", args, error=True)
    assert calls[start:] == [400] * 4 and not site.effect.receipts


def test_skill_index_is_bounded():
    result = skill_index([{"name": f"sku-{i}", "source": "enterprise", "body": "private body",
                           "description": "按月核对", "mandatory": i == 0} for i in range(23)])
    assert "sku-0 [企业强推]" in result and "sku-19 [enterprise]" in result and "按月核对" in result
    assert "sku-20" not in result and "private body" not in result and "ListSkills" in result


def test_close_without_write_and_archive_followups(site):
    sessions = site.app.state.harness.sessions
    token = site.create("staff")["token"]
    peer = site.create("peer")["token"]
    sid = sessions.create("staff")["id"]
    board = sessions.workbench
    kind = BODY["kind"]
    headers = bearer(site.sessions["staff"])
    preview = site.web.post("/api/work/open/preview", headers=headers, json={
        "kind": kind, "intent": "发布", "session_id": sid}).json()
    order = site.web.post("/api/work/open", headers=headers, json={"session_id": sid, "card_id": preview["id"]}).json()
    oid = order["order_id"]
    ref = {"kind": kind, "order_id": oid}
    assert not order["steps"][0].get("can_close_without_write")
    content = base64.b64encode(b"unchanged").decode()
    supplied = site.tool(token, "submit_step", {**ref, "step": "file", "files": [
        {"filename": "brief.md", "content_base64": content}]})
    site.tool(token, "app_order_control", {**ref, "step": "file", "op": "confirm", "revision": supplied["revision"]})
    ready = site.tool(token, "prepare_action", {**ref, "step": "record", "proposal": {"value": "draft"}})
    assert ready["steps"][-1]["can_close_without_write"]
    done = site.tool(token, "app_order_control", {**ref, "step": "record", "op": "close", "revision": ready["revision"]})
    assert done["goal_met"] and not site.effect.receipts and "early_close" in done["outcome"]["flags"]
    assert not done.get("preview")
    sha = done["steps"][0]["files"][0]["sha256"]

    def append(role, text):
        sessions.store.append("staff", sid, role, {"text": text})

    sessions.store.append("staff", sid, "user", {"text": "系统移交", "work_relay_id": "open:auto"})
    append("assistant", "归档当轮总结")
    assert "post_archive_updates" not in site.tool(peer, "search_archive", ref)
    # Snapshot written, deletion interrupted. The source chat is still live.
    sessions._preserve_work_dialogues("staff", sid, sessions.store.get("staff", sid))
    append("user", "余额需要更正")
    append("assistant", "已收到补充")
    sessions.store.set_work("staff", sid, None, None)
    append("user", "其他会话内容")
    url = f"/api/ledger/{kind}/{oid}"
    user = bearer(site.sessions["peer"])
    for after_delete in (False, True):
        if after_delete:
            sessions.delete("staff", sid)
        archive = site.tool(peer, "search_archive", ref)
        meta = archive["post_archive_updates"]
        assert meta["message_count"] == 2 and meta["latest_at"]
        card = site.tool(peer, "get_order", {**ref, "filename": "brief.md", "sha256": sha, "offset": 0})
        assert card["post_archive_updates"] == meta and card["file"]["text"] == "unchanged"
        assert archive["revision"] == done["revision"] and archive["steps"][0]["files"][0]["sha256"] == sha
        assert site.web.get(url + "/share", headers=user).json()["post_archive_updates"] == meta
        assert board.card("peer", "", "ReadArchivedWork", ref)["post_archive_updates"] == meta
        page = site.tool(peer, "search_archive", {**ref, "view": "updates", "limit": 1})
        assert page["items"][0]["text"] == "余额需要更正" and page["next_offset"] == 1
        more = board.card("peer", "", "ReadArchivedWork", {**ref, "view": "updates", "offset": 1})
        assert more["read_only"] and [m["text"] for m in more["items"]] == ["已收到补充"]
        http = site.web.get(url + "/dialogue?view=updates", headers=user).json()
        assert http["view"] == "updates" and "其他会话内容" not in json.dumps(http, ensure_ascii=False)
    site.accounts.save_policy(kind, {"access_mode": "scoped", "allowed_actors": ["staff"], "allowed_groups": []})
    site.tool(peer, "search_archive", {**ref, "view": "updates"}, error=True)
    assert site.web.get(url + "/dialogue?view=updates", headers=user).status_code in (403, 404)
