"""Core work-order experience tests: resident prompts, live work_context, workspace_files, and inline action edits."""

from __future__ import annotations

from receipt_support import adopt
import pytest

from pulla.harness.bindings import chat_request
from pulla.harness.chat import CHAT_PROMPT
from pulla.harness.prompts import BUILDER_MISSION, BUILDER_RESIDENT, PULLA_MISSION, RESIDENT
from pulla.server.app import create_app
from pulla.templates.access import Access

httpx = pytest.importorskip("httpx")


def _client(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})))
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    return app, client


def test_chat_request_offers_templates_on_demand(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})))
    harness = app.state.harness
    session = harness.sessions.create("admin", title="排查问题")
    ws = harness.sessions.workspace("admin", session["id"])
    req = chat_request(
        session_id=session["id"],
        actor="admin",
        text="帮我正式排查一下 INC-1001 并写回结论",
        workspace=ws,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work_service=app.state.work,
        board=harness.sessions.workbench,
    )
    assert PULLA_MISSION in req.system_prompt
    assert RESIDENT in req.system_prompt
    assert BUILDER_RESIDENT not in req.system_prompt
    assert "issue_triage" not in req.system_prompt and "问题排查与回执" not in req.system_prompt
    load = next(t.handler for t in req.tools if t.name == "ListWorkTemplates")
    items = load({"query": "问题排查"})["templates"]
    assert any(i["kind"] == "issue_triage" for i in items)
    assert all("lamps" not in i and "default_route_label" not in i for i in items)
    detail, = load({"kind": "issue_triage"})["templates"]
    assert {r["id"] for r in detail["routes"]} == set(detail["route_lengths"])


def test_builder_session_injects_builder_resident_prompt(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})))
    harness = app.state.harness
    tpl = app.state.templates.create("admin", title="报销审核")
    session = harness.sessions.create("admin", title="设计报销模板")
    ws = harness.sessions.workspace("admin", session["id"])
    req = chat_request(
        session_id=session["id"],
        actor="admin",
        text="你是谁",
        workspace=ws,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work_service=app.state.work,
        board=harness.sessions.workbench,
        builder_id=tpl["id"],
    )
    assert BUILDER_MISSION in req.system_prompt
    assert BUILDER_RESIDENT in req.system_prompt
    assert "<template_context>" in req.system_prompt
    assert "报销审核" in req.system_prompt
    # Strictly isolated from general daily chat prompt and end-user OpenWork catalogue!
    assert PULLA_MISSION not in req.system_prompt
    assert CHAT_PROMPT not in req.system_prompt
    assert RESIDENT not in req.system_prompt
    assert "已发布企业工单目录" not in req.system_prompt
    tool_names = {t.name for t in req.tools}
    assert {"ReadLampBoard", "UpsertLamp", "ForgeSealedHandler", "DraftStarterSkill"}.issubset(tool_names)
    assert "OpenWork" not in tool_names
    assert "SavePersonalSkill" not in tool_names


def test_put_work_slot_accepts_workspace_files_and_refreshes_attention(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})))
    harness = app.state.harness
    session = harness.sessions.create("admin", title="排查 INC-1001")
    sid = session["id"]
    ws = harness.sessions.workspace("admin", sid)
    ws.write("report.md", b"# Root cause\nToken clock skew fixed.\n")

    card = harness.sessions.workbench.preview("admin", sid, "issue_triage", "排查登录超时", {"ticket_id": "INC-1001"})
    opened = harness.sessions.workbench.open("admin", sid, card["id"])
    # Leading capture lamp auto-lights on open!
    assert opened["steps"][0]["id"] == "snapshot"
    assert opened["steps"][0]["state"] == "todo"
    opened = adopt(harness.work, "admin", opened)
    assert opened["steps"][0]["state"] == "done"

    req = chat_request(
        session_id=sid,
        actor="admin",
        text="把报告交上去",
        workspace=ws,
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work={"kind": "issue_triage", "order_id": opened["order_id"]},
        work_service=app.state.work,
        board=harness.sessions.workbench,
    )
    assert "<work_context>" in req.system_prompt
    assert "交付进度：已完成 1 / 5 个步骤" in req.system_prompt
    assert "补充证据与材料" in req.system_prompt

    put_tool = next(t for t in req.tools if t.name == "PutWorkSlot")
    assert "workspace_files" in put_tool.input_schema["properties"]

    # Skip optional evidence first via store, then submit report directly from workspace_files.
    app.state.work.skip("admin", "issue_triage", opened["order_id"], "evidence", "无需额外材料")
    res = put_tool.handler(
        {"slot": "report", "data": {"summary": "根因已定位"}, "workspace_files": ["report.md"]}
    )
    assert res["rejected"] is False
    report_step = next(s for s in res["steps"] if s["id"] == "report")
    assert report_step["state"] == "done"
    assert any(f["filename"] == "report.md" for f in report_step["files"])
    assert "回执写回" in res["attention"]

    # Compaction hook restores both attention and work_context.
    aligned = req.refresh_work()
    assert "回执写回" in aligned["attention"]
    assert "当前待办步骤" in aligned["work_context"]


@pytest.mark.anyio
async def test_inline_edited_action_proposal_submits_and_explicitly_adopts(tmp_path):
    app, client = _client(tmp_path)
    headers = {"X-Pulla-Actor": "admin"}
    async with client:
        sess = (await client.post("/api/sessions", json={"title": "排查"}, headers=headers)).json()
        sid = sess["id"]
        preview = (
            await client.post(
                "/api/work/open/preview",
                json={"session_id": sid, "kind": "issue_triage", "intent": "排查 INC-1001", "scope": {"ticket_id": "INC-1001"}},
                headers=headers,
            )
        ).json()
        order = (
            await client.post("/api/work/open", json={"session_id": sid, "card_id": preview["id"]}, headers=headers)
        ).json()
        order = adopt(app.state.work, "admin", order)
        oid = order["order_id"]
        await client.post(
            f"/api/work/issue_triage/{oid}/steps/evidence/skip",
            json={"reason": "已有足够信息", "revision": order["revision"]},
            headers=headers,
        )
        r_sha = (
            await client.post(
                f"/api/work/issue_triage/{oid}/artifacts",
                content=b"# report\n",
                headers={**headers, "Content-Type": "application/octet-stream"},
            )
        ).json()["sha256"]
        await client.post(
            f"/api/work/issue_triage/{oid}/steps/report/deliver",
            json={"data": {"summary": "初步回复草稿"}, "files": [{"filename": "report.md", "sha256": r_sha}]},
            headers=headers,
        )
        await client.post(
            f"/api/work/issue_triage/{oid}/actions/writeback/prepare",
            json={"proposal": {"comment": "AI 拟定的原句"}},
            headers=headers,
        )
        # Human edits wording inline on the confirmation card and confirms in one click!
        final_view = (
            await client.post(
                f"/api/work/issue_triage/{oid}/actions/writeback/submit",
                json={"proposal": {"comment": "本人微调后的正式回复", "status": "resolved"}},
                headers=headers,
            )
        ).json()
        assert not final_view["goal_met"] and final_view["receipt"]["kind"] == "action"
        adopt(app.state.work, "admin", final_view)
        final_view = adopt(app.state.work, "admin", app.state.work.read("admin", "issue_triage", oid))
        assert final_view["goal_met"] is True
        wb = next(s for s in final_view["steps"] if s["id"] == "writeback")
        assert wb["state"] == "done"
        assert wb["evidence"]["ticket"]["comments"][-1]["body"] == "本人微调后的正式回复"
        assert wb["evidence"]["ticket"]["status"] == "resolved"
        ver = next(s for s in final_view["steps"] if s["id"] == "verified")
        assert ver["state"] == "done"


@pytest.mark.anyio
async def test_historical_time_travel_search_matches_and_file_tools(tmp_path):
    app, client = _client(tmp_path)
    headers = {"X-Pulla-Actor": "admin"}
    harness = app.state.harness
    async with client:
        sess = (await client.post("/api/sessions", json={"title": "排查连接池"}, headers=headers)).json()
        sid = sess["id"]
        preview = (
            await client.post(
                "/api/work/open/preview",
                json={"session_id": sid, "kind": "issue_triage", "intent": "排查网关连接池抖动", "scope": {"ticket_id": "INC-1001"}},
                headers=headers,
            )
        ).json()
        order = (
            await client.post("/api/work/open", json={"session_id": sid, "card_id": preview["id"]}, headers=headers)
        ).json()
        order = adopt(app.state.work, "admin", order)
        oid = order["order_id"]

        # Upload a multi-page text artifact and deliver to evidence lamp (in-progress order!).
        big_text = ("网关连接池超时详细日志记录\n" * 60) + "UNIQUE_SENTINEL_TOKEN_987\n"
        art = (
            await client.post(
                f"/api/work/issue_triage/{oid}/artifacts",
                content=big_text.encode("utf-8"),
                headers={**headers, "Content-Type": "application/octet-stream"},
            )
        ).json()
        sha = art["sha256"]
        ev_res = (
            await client.post(
                f"/api/work/issue_triage/{oid}/steps/evidence/deliver",
                json={
                    "data": {"summary": "初步发现连接池耗尽"},
                    "files": [{"filename": "evidence.log", "sha256": sha}],
                },
                headers=headers,
            )
        ).json()
        rev_before_redo = ev_res["revision"]

        # 1. In-progress order is searchable in 'mine' scope with highlighted match clues + alive origin session!
        found = (await client.get("/api/ledger?scope=mine&q=UNIQUE_SENTINEL_TOKEN_987", headers=headers)).json()
        assert len(found["items"]) == 1
        row = found["items"][0]
        assert row["order_id"] == oid
        assert row["origin_session_id"] == sid
        assert row["origin_session_alive"] is True
        assert any(m.get("filename") == "evidence.log" and "UNIQUE_SENTINEL_TOKEN_987" in m.get("snippet", "") for m in row["matches"])

        # 2. Paginated text API works cleanly on the artifact.
        page1 = (
            await client.get(
                f"/api/work/issue_triage/{oid}/artifacts/{sha}/text?offset=0&limit=300",
                headers=headers,
            )
        ).json()
        assert page1["binary"] is False
        assert page1["next_offset"] == 300
        page2 = (
            await client.get(
                f"/api/work/issue_triage/{oid}/artifacts/{sha}/text?offset=300&limit=5000",
                headers=headers,
            )
        ).json()
        assert "UNIQUE_SENTINEL_TOKEN_987" in page2["text"]
        assert page2["next_offset"] is None

        # 3. Redo evidence lamp, then time-travel back to rev_before_redo via API AND ReadWork(revision=N)!
        after_redo = (
            await client.post(
                f"/api/work/issue_triage/{oid}/steps/evidence/redo",
                json={"reason": "重采最新日志"},
                headers=headers,
            )
        ).json()
        assert next(s for s in after_redo["steps"] if s["id"] == "evidence")["state"] == "todo"

        hist_view = (
            await client.get(f"/api/work/issue_triage/{oid}?revision={rev_before_redo}", headers=headers)
        ).json()
        assert hist_view["historical"] is True
        assert hist_view["can_write"] is False
        assert hist_view["current_revision"] == after_redo["revision"]
        hist_ev = next(s for s in hist_view["steps"] if s["id"] == "evidence")
        assert hist_ev["state"] == "done"
        assert hist_ev["evidence"]["summary"] == "初步发现连接池耗尽"

        # 4. Agent ReadWork(revision), ReadWorkFile, and RestoreWorkFile work on active order!
        ws = harness.sessions.workspace("admin", sid)
        req = chat_request(
            session_id=sid,
            actor="admin",
            text="查看历史快照并把日志拉回工作区",
            workspace=ws,
            skills=harness.skills,
            frozen_mcp={},
            mcp_service=harness.mcp,
            work={"kind": "issue_triage", "order_id": oid},
            work_service=app.state.work,
            board=harness.sessions.workbench,
        )
        read_tool = next(t for t in req.tools if t.name == "ReadWork")
        read_hist = read_tool.handler({"revision": rev_before_redo})
        assert read_hist["historical"] is True
        assert "只读历史快照" in read_hist["attention"]

        file_tool = next(t for t in req.tools if t.name == "ReadWorkFile")
        chunk = file_tool.handler({"sha256": sha, "offset": 0, "limit": 256, "revision": rev_before_redo})
        assert chunk["binary"] is False
        assert "网关连接池超时" in chunk["text"]

        restore_tool = next(t for t in req.tools if t.name == "RestoreWorkFile")
        restored = restore_tool.handler({"sha256": sha, "revision": rev_before_redo})
        assert restored["path"].startswith("imports/")
        raw_back, _ = ws.download(restored["path"])
        assert b"UNIQUE_SENTINEL_TOKEN_987" in raw_back


@pytest.mark.anyio
async def test_source_dialogue_preserved_on_session_delete_and_order_chaining(tmp_path):
    app, client = _client(tmp_path)
    admin_h = {"X-Pulla-Actor": "admin"}
    colleague_h = {"X-Pulla-Actor": "bob"}
    async with client:
        sess = (await client.post("/api/sessions", json={"title": "首轮排查会话"}, headers=admin_h)).json()
        sid = sess["id"]
        # Store two sanitized dialogue turns directly in session store.
        app.state.harness.sessions.store.append("admin", sid, "user", {"text": "请帮我查一下 INC-1001 的超时问题"})
        app.state.harness.sessions.store.append("admin", sid, "assistant", {"text": "已查明原因，准备提交调查结论。"})

        preview = (
            await client.post(
                "/api/work/open/preview",
                json={
                    "session_id": sid,
                    "kind": "issue_triage",
                    "intent": "首轮排查 INC-1001",
                    "scope": {"ticket_id": "INC-1001", "goal": "report"},
                },
                headers=admin_h,
            )
        ).json()
        order1 = (
            await client.post("/api/work/open", json={"session_id": sid, "card_id": preview["id"]}, headers=admin_h)
        ).json()
        order1 = adopt(app.state.work, "admin", order1)
        oid1 = order1["order_id"]
        await client.post(
            f"/api/work/issue_triage/{oid1}/steps/evidence/skip",
            json={"reason": "跳过", "revision": order1["revision"]},
            headers=admin_h,
        )
        r1_sha = (
            await client.post(
                f"/api/work/issue_triage/{oid1}/artifacts",
                content=b"# report 1\n",
                headers={**admin_h, "Content-Type": "application/octet-stream"},
            )
        ).json()["sha256"]
        done1 = (
            await client.post(
                f"/api/work/issue_triage/{oid1}/steps/report/deliver",
                json={"data": {"summary": "第一轮结论已完成"}, "files": [{"filename": "report.md", "sha256": r1_sha}]},
                headers=admin_h,
            )
        ).json()
        assert done1["goal_met"] is True
        assert done1["outcome"]["flags"] == ["skipped"]

        # Delete the originating session -> dialogue snapshot MUST survive for colleagues!
        assert (await client.delete(f"/api/sessions/{sid}", headers=admin_h)).status_code == 200
        dlg = (await client.get(f"/api/ledger/issue_triage/{oid1}/dialogue", headers=colleague_h)).json()
        assert dlg["archived"] is True
        assert len(dlg["items"]) == 2
        assert dlg["items"][0]["role"] == "user"
        assert "INC-1001" in dlg["items"][0]["text"]

        # Open a follow-up order continuing order1!
        sess2 = (await client.post("/api/sessions", json={"title": "二轮承接"}, headers=admin_h)).json()
        sid2 = sess2["id"]
        prev2 = (
            await client.post(
                "/api/work/open/preview",
                json={
                    "session_id": sid2,
                    "kind": "issue_triage",
                    "intent": "二轮正式写回 INC-1001",
                    "scope": {"ticket_id": "INC-1001"},
                    "continues": oid1,
                    "continues_kind": "issue_triage",
                },
                headers=admin_h,
            )
        ).json()
        assert prev2["continues"]["order_id"] == oid1
        order2 = (
            await client.post("/api/work/open", json={"session_id": sid2, "card_id": prev2["id"]}, headers=admin_h)
        ).json()
        oid2 = order2["order_id"]
        assert order2["continues"]["order_id"] == oid1

        # Parent order archived view now shows continued_by -> order2!
        share1 = (await client.get(f"/api/ledger/issue_triage/{oid1}/share", headers=admin_h)).json()
        assert any(child["order_id"] == oid2 for child in share1["continued_by"])


@pytest.mark.anyio
async def test_delete_order_blocks_when_pending_and_unbinds_session_when_safe(tmp_path):
    app, client = _client(tmp_path)
    headers = {"X-Pulla-Actor": "admin"}
    async with client:
        sess = (await client.post("/api/sessions", json={"title": "删除测试"}, headers=headers)).json()
        sid = sess["id"]
        preview = (
            await client.post(
                "/api/work/open/preview",
                json={"session_id": sid, "kind": "issue_triage", "intent": "测试删除保护", "scope": {"ticket_id": "INC-1001"}},
                headers=headers,
            )
        ).json()
        order = (
            await client.post("/api/work/open", json={"session_id": sid, "card_id": preview["id"]}, headers=headers)
        ).json()
        order = adopt(app.state.work, "admin", order)
        oid = order["order_id"]
        await client.post(
            f"/api/work/issue_triage/{oid}/steps/evidence/skip",
            json={"reason": "skip", "revision": order["revision"]},
            headers=headers,
        )
        r_del_sha = (
            await client.post(
                f"/api/work/issue_triage/{oid}/artifacts",
                content=b"# report\n",
                headers={**headers, "Content-Type": "application/octet-stream"},
            )
        ).json()["sha256"]
        await client.post(
            f"/api/work/issue_triage/{oid}/steps/report/deliver",
            json={"data": {"summary": "ok"}, "files": [{"filename": "report.md", "sha256": r_del_sha}]},
            headers=headers,
        )
        prep = (
            await client.post(
                f"/api/work/issue_triage/{oid}/actions/writeback/prepare",
                json={"proposal": {"comment": "delay", "simulate_pending": True}},
                headers=headers,
            )
        ).json()
        frozen_view = (
            await client.post(
                f"/api/work/issue_triage/{oid}/actions/writeback/submit",
                json={"token": prep["token"]},
                headers=headers,
            )
        ).json()
        assert frozen_view["frozen"] is not None

        # Deleting while waiting for external receipt MUST be rejected (409)!
        blocked = await client.delete(f"/api/work/issue_triage/{oid}", headers=headers)
        assert blocked.status_code == 409

        # Blind redo while pending is refused (409); closing the pending step unfreezes so deletion succeeds!
        redo_blocked = await client.post(
            f"/api/work/issue_triage/{oid}/steps/writeback/redo", json={"reason": "放弃"}, headers=headers
        )
        assert redo_blocked.status_code == 409
        await client.post(f"/api/work/issue_triage/{oid}/steps/writeback/close", json={"reason": "终止等待"}, headers=headers)
        deleted = await client.delete(f"/api/work/issue_triage/{oid}", headers=headers)
        assert deleted.status_code == 200
        sess_after = (await client.get(f"/api/sessions/{sid}", headers=headers)).json()
        assert sess_after["work_id"] is None


def test_per_lamp_skill_annotates_todo_lamp_and_attention(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})))
    harness = app.state.harness
    tpl = app.state.templates.create("admin", title="周报核对")
    app.state.templates.save_draft(
        "admin",
        tpl["id"],
        {
            "kind": "weekly_check",
            "title": "周报核对",
            "domain": "ops",
            "slots": [
                {
                    "id": "collect",
                    "label": "汇总周报",
                    "description": "收集各模块本周交付事实",
                    "kind": "delivery",
                    "expected_files": ["weekly.md"],
                    "skill": "weekly-audit-sop",
                }
            ],
            "routes": [{"id": "default", "label": "默认", "steps": ["collect"], "confirm": []}],
            "goals": {"default": "周报已汇总"},
        },
        base_revision=tpl["draft"]["draft_no"],
    )
    app.state.templates.publish("admin", tpl["id"], confirmed=True)

    sess = harness.sessions.create("admin", title="汇总本周周报")
    sid = sess["id"]
    card = harness.sessions.workbench.preview("admin", sid, "weekly_check", "汇总本周运维周报", {})
    opened = harness.sessions.workbench.open("admin", sid, card["id"])

    req = chat_request(
        session_id=sid,
        actor="admin",
        text="开始汇总",
        workspace=harness.sessions.workspace("admin", sid),
        skills=harness.skills,
        frozen_mcp={},
        mcp_service=harness.mcp,
        work={"kind": "weekly_check", "order_id": opened["order_id"]},
        work_service=app.state.work,
        board=harness.sessions.workbench,
    )
    assert "weekly-audit-sop" in req.system_prompt
    read_tool = next(t for t in req.tools if t.name == "ReadWork")
    view = read_tool.handler({})
    assert view["steps"][0]["skill"] == "weekly-audit-sop"
    assert view["steps"][0]["method"]["skill"] == "weekly-audit-sop"
    assert "weekly-audit-sop" in view["attention"]


@pytest.mark.anyio
async def test_clear_context_blank_studio_and_template_clone_export_import(tmp_path):
    app, client = _client(tmp_path)
    headers = {"X-Pulla-Actor": "admin"}
    async with client:
        # 1. Clear context resets sdk_session_id, usage context_tokens, and appends clear divider.
        sess = (await client.post("/api/sessions", json={"title": "清空测试"}, headers=headers)).json()
        sid = sess["id"]
        app.state.harness.sessions.store.append("admin", sid, "user", {"text": "历史第一句"})
        app.state.harness.sessions.store.set_sdk_session("admin", sid, "sdk-old-id")
        app.state.harness.sessions.store.set_usage("admin", sid, {"context_tokens": 5000, "ratio": 0.25})
        cleared = (await client.post(f"/api/sessions/{sid}/clear-context", json={}, headers=headers)).json()
        assert cleared["ok"] is True
        detail = cleared["session"]
        assert detail["sdk_session_id"] is None
        assert detail["usage"]["context_tokens"] == 0
        assert detail["messages"][-1]["role"] == "system"
        assert detail["messages"][-1]["body"]["kind"] == "clear"

        # 2. New studio starts clean blank by default (NOT cloning issue_triage!).
        studio = (await client.post("/api/builder/studio", json={}, headers=headers)).json()
        tid = studio["template_id"]
        tpl = (await client.get(f"/api/templates/{tid}", headers=headers)).json()
        assert tpl["draft"]["body"]["slots"] == []
        assert tpl["draft"]["body"]["title"] == ""

        # 3. Duplicate, Export, and Import-Pack work cleanly end-to-end.
        draft_body = {
            "kind": "expense_audit",
            "title": "报销审核",
            "domain": "finance",
            "trigger_hint": "员工提交差旅报销单据需要核对留档时触发",
            "slots": [
                {"id": "receipt", "label": "报销凭证", "description": "上传发票与明细", "kind": "delivery"}
            ],
            "routes": [{"id": "default", "label": "默认路线", "steps": ["receipt"], "confirm": ["receipt"]}],
            "goals": {"default": "报销已审核"},
        }
        await client.put(
            f"/api/templates/{tid}/draft",
            json={"draft": draft_body, "draft_no": tpl["draft"]["draft_no"]},
            headers=headers,
        )
        dup = (await client.post(f"/api/templates/{tid}/duplicate", json={}, headers=headers)).json()
        assert dup["title"] == "报销审核（副本）"
        assert dup["id"] != tid
        assert dup["draft"]["body"]["slots"][0]["id"] == "receipt"

        exported = (await client.get(f"/api/templates/{tid}/export", headers=headers)).json()
        assert exported["title"] == "报销审核"
        assert "sealed_services" not in exported

        imported = (
            await client.post("/api/templates/import-pack", json={"declaration": exported}, headers=headers)
        ).json()
        assert imported["title"] == "报销审核"
        assert imported["id"] not in {tid, dup["id"]}
        assert imported["draft"]["body"]["slots"][0]["label"] == "报销凭证"


def test_intent_first_opening_merges_actor_fields_and_requires_human_confirmation(tmp_path, backend, monkeypatch):
    from starlette.testclient import TestClient
    from pulla.work.declaration import load_pack

    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    sessions = app.state.harness.sessions
    declaration = {
        "kind": "lab_record", "title": "实验交付", "version": 1, "domain": "general", "trigger_hint": "记录实验成果",
        "opening_fields": [{"name": "experiment", "label": "实验名称", "type": "text", "required": True},
                           {"name": "lead", "label": "负责人", "type": "text"}],
        "slots": [{"id": "report", "kind": "delivery", "label": "实验报告", "description": "留存本次实验的报告", "expected_files": ["report.md"]}],
        "routes": [{"id": "standard", "label": "实验交付", "steps": ["report"]}],
    }
    pack = load_pack(declaration)
    app.state.work.registry.register(pack)
    app.state.templates.seed_builtin(declaration)
    def post(path, **body):
        response = client.post(path, json=body)
        assert response.is_success, response.text
        return response.json()

    initial_count = len(sessions.list("admin"))
    options = post("/api/work/open/options", kind="lab_record", scope={})
    assert not options["ready"] and options["expected_files"]["report"] == ["report.md"]
    assert len(sessions.list("admin")) == initial_count
    created = post("/api/sessions", intended_template_kind="lab_record")
    sid = created["id"]
    assert created["intended_template_kind"] == "lab_record" and created["title"] == "办理：实验交付"
    assert not created["messages"]

    cards = []
    class Assistant:
        name = "local"
        def run(self, request, controller):
            assert all(fragment in request.system_prompt for fragment in ("lab_record", "记录实验成果", "experiment", "负责人", "OpenWork"))
            update = next(tool.handler for tool in request.tools if tool.name == "OpenWork")
            delta = ({"intent": "归档实验结果", "scope": {"lead": "张三"}} if not cards else
                     {"scope": {"experiment": "光照试验", "lead": "  "}})
            cards.append(update(delta))
            return {"text": "已更新开单草稿", "runtime": self.name, "model_configured": True, "tool_trace": []}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Assistant())
    sessions.turn("admin", sid, "我要归档实验结果，负责人张三")
    assert len(cards) == 1
    partial = cards[0]
    assert not partial["ready"] and partial["missing_fields"] == [{"name": "experiment", "label": "实验名称"}]
    assert sessions.get("admin", sid)["work_card"]["scope"]["lead"] == "张三"
    turn = sessions.store.latest_turn("admin", sid)
    events = sessions.turn_events("admin", sid, turn["id"])["events"]
    assert next(e["data"]["card"]["id"] for e in events if e["type"] == "work_card") == partial["id"]
    assert client.post("/api/work/open", json={"session_id": sid, "card_id": partial["id"], "ready": True}).status_code == 400
    sessions.turn("admin", sid, "实验名称是光照试验")
    ready = cards[1]
    assert ready["ready"] and not ready["missing_fields"] and ready["intent"] == partial["intent"]
    assert ready["scope"]["experiment"] == "光照试验" and ready["scope"]["lead"] == "张三"
    assert not sessions.get("admin", sid)["work_id"]
    stale = client.post("/api/work/open/preview", json={"session_id": sid, "kind": "lab_record", "intent": "旧草稿",
                        "expected_card_id": partial["id"], "scope": {"experiment": "旧值"}})
    assert stale.status_code == 409
    edited = post("/api/work/open/draft", session_id=sid, kind="lab_record", intent=ready["intent"],
                  scope={**ready["scope"], "lead": "李四"}, expected_card_id=ready["id"])
    order = post("/api/work/open", session_id=sid, card_id=edited["card_id"])
    assert order["scope"]["lead"] == "李四"
    assert post("/api/work/open", session_id=sid, card_id=edited["card_id"])["order_id"] == order["order_id"]
    assert sessions.get("admin", sid)["intended_template_kind"] == ""
    follow = post("/api/sessions", intended_template_kind="lab_record", continues=order["order_id"], continues_kind="lab_record")
    continued = sessions.workbench.card("admin", follow["id"], "OpenWork", {"intent": "继续实验", "scope": {"experiment": "复测"}})
    assert continued["continues"]["order_id"] == order["order_id"]
    post("/api/work/open/cancel", session_id=follow["id"])
    cancelled = sessions.get("admin", follow["id"])
    assert not cancelled["work_card"] and not cancelled["intended_template_kind"]
