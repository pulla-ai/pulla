"""End-to-end tests for cross-account collaboration:
1. Cross-account reviewer assignment, approval, return, notifications, and isolation.
2. Cross-account ownership transfer and session handoff.
3. Related archived cases injected on opening.
4. Delivery export (report + audit appendix) and template preview cards.
"""

from __future__ import annotations

from receipt_support import adopt_web
import time

import pytest
from starlette.testclient import TestClient

from pulla.harness.bindings import chat_request
from pulla.server.app import create_app
from pulla.templates.access import Access


def _setup(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    chen = TestClient(app, headers={"X-Pulla-Actor": "chen_expert"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    return app, admin, alice, chen, bob


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def _session(client):
    return _ok(client.post("/api/sessions", json={}))["id"]


def _open(client, sid, intent="排查样例", kind="issue_triage", **scope):
    card = _ok(
        client.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": kind, "intent": intent, "scope": scope},
        )
    )
    view = _ok(client.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    if kind == "issue_triage":
        view = adopt_web(client, view)
    return f"/api/work/{kind}/{view['order_id']}", view


def _deliver_report(client, root, summary: str):
    r_sha = _ok(client.post(root + "/artifacts", content=f"# 排查报告\n\n{summary}\n".encode("utf-8")))["sha256"]
    return _ok(
        client.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": summary}, "files": [{"filename": "report.md", "sha256": r_sha}]},
        )
    )


def test_single_owner_in_progress_isolation_and_enterprise_archive_handoff(tmp_path):
    """Pure Pull model: in-progress orders are strictly single-owner; completed enterprise_archive orders are visible to colleagues for inspection & continuation."""
    app, admin, alice, chen, bob = _setup(tmp_path)
    sid = _session(alice)
    root, view = _open(alice, sid, intent="示例支付退款异常排查", ticket_id="INC-201")
    oid = view["order_id"]

    # Deliver evidence, report, and prepare writeback.
    body = b"payment gateway timeout log line"
    sha = _ok(alice.post(root + "/artifacts", content=body))["sha256"]
    _ok(alice.post(root + "/steps/evidence/deliver", json={"data": {"summary": "原始日志已留档"}, "files": [{"filename": "evidence.log", "sha256": sha}]}))
    _deliver_report(alice, root, "初步判断为第三方支付网关超时导致重复扣款")
    prep = _ok(alice.post(root + "/actions/writeback/prepare", json={"proposal": {"comment": "初版写回说明"}}))
    cur = _ok(alice.get(root))
    assert cur["owner"] == "alice"
    assert cur["can_write"] is True
    assert cur["can_approve"] is True
    assert any(s["id"] == "writeback" and s["waiting_confirm"] for s in cur["steps"])

    # In-progress order is strictly isolated to owner (no OA reviewer/transfer routes).
    assert chen.get(root).status_code == 404
    assert chen.get(f"/api/ledger/issue_triage/{oid}/share?include_in_progress=1").status_code == 404
    assert bob.get(root).status_code == 404
    assert alice.post(root + "/assign-reviewer", json={"reviewer": "chen_expert"}).status_code == 404
    assert alice.post(root + "/transfer", json={"to_actor": "chen_expert"}).status_code == 404
    assert alice.get("/api/work/collaborators").status_code == 404

    # Owner completes writeback -> archived to enterprise ledger where colleagues can inspect & continue cleanly.
    done = adopt_web(alice, adopt_web(alice, _ok(alice.post(root + "/actions/writeback/submit", json={"token": prep["token"]}))))
    assert done["goal_met"] is True
    wb_step = next(s for s in done["steps"] if s["id"] == "writeback")
    assert wb_step["confirmed_by"] == "alice"
    assert done["steps"][-1]["id"] == "verified" and done["steps"][-1]["state"] == "done"

    chen_share = _ok(chen.get(f"/api/ledger/issue_triage/{oid}/share"))
    assert chen_share["goal_met"] is True
    assert chen_share["owner"] == "alice"
    assert chen_share["can_write"] is False

    from pulla.harness.work_tools import discovery_tools
    read = next(t for t in discovery_tools(app.state.harness.sessions.workbench, "alice", sid) if t.name == "ReadArchivedWork")
    assert read.input_schema["required"] == ["kind", "order_id"]
    with pytest.raises(ValueError, match="SearchWorkLedger"):
        read.handler({"order_id": oid})

    # Send a link, not ownership or permissions. Repeated clicks are idempotent.
    accounts = app.state.harness.accounts
    def login(name):
        accounts.set_password(name, "test-handoff-only")
        return TestClient(app, headers={"Authorization": "Bearer " + accounts.issue(name)})
    alice, chen, bob = map(login, ("alice", "chen_expert", "bob"))
    url = f"/api/ledger/issue_triage/{oid}/handoff"
    data = {"recipient": "chen_expert", "revision": done["revision"]}
    assert bob.post(url, json=data).status_code == 409
    assert alice.post(url, json=dict(data, revision=1)).status_code == 409
    assert alice.post(url, json=dict(data, recipient="missing")).status_code == 404
    assert _ok(alice.post(url, json=data))["sent"]
    assert not _ok(alice.post(url, json=data))["sent"]
    item, = _ok(chen.get("/api/notifications"))["items"]
    assert item["kind"] == "archive_handoff" and item["revision"] == done["revision"]
    assert item["work_id"] == oid and not item["read"]
    assert not _ok(bob.get("/api/notifications"))["items"]
    assert _ok(chen.get(f"/api/ledger/issue_triage/{oid}/share"))["owner"] == "alice"


@pytest.mark.parametrize("card_kind", ["question", "form"])
def test_owner_confirms_delivery_lamp_directly(tmp_path, monkeypatch, card_kind):
    """Pure Pull model: owner directly confirms delivery lamps requiring human sign-off."""
    app, admin, alice, chen, bob = _setup(tmp_path)
    created = _ok(admin.post("/api/templates", json={"title": "人工确认执行交付单"}))
    tid = created["id"]
    draft = dict(created["draft"])
    draft.update(
        {
            "kind": "owner_gate",
            "title": "人工确认执行交付单",
            "domain": "finance",
            "trigger_hint": "需要人工确认执行的财务核查",
            "opening_fields": [],
            "slots": [
                {
                    "id": "final_report",
                    "label": "核查结论报告",
                    "description": "给出清晰金额与退款建议",
                    "kind": "delivery",
                    "optional": False,
                    "stoppable": True,
                    "expected_files": ["report.md"],
                }
            ],
            "routes": [
                {"id": "standard", "label": "标准路线", "steps": ["final_report"], "confirm": ["final_report"]}
            ],
            "goals": {"standard": "已完成财务核查并归档。", "final_report": "完成核查报告"},
        }
    )
    _ok(admin.put(f"/api/templates/{tid}/draft", json={"draft": draft}))
    _ok(admin.post(f"/api/templates/{tid}/publish", json={"confirmed": True}))

    sid = _session(alice)
    root, view = _open(alice, sid, intent="大额退款申请复核", kind="owner_gate")
    r_sha = _ok(alice.post(root + "/artifacts", content=b"# Refund Report\n"))["sha256"]
    delivered = _ok(
        alice.post(
            root + "/steps/final_report/deliver",
            json={"data": {"summary": "建议退款 ¥8,500"}, "files": [{"filename": "report.md", "sha256": r_sha}]},
        )
    )
    assert delivered["steps"][0]["waiting_confirm"] is True
    assert delivered["goal_met"] is False
    # Other user cannot touch alice's in-progress order.
    assert chen.post(root + "/confirm", json={"step": "final_report", "revision": delivered["revision"]}).status_code == 404
    from pulla.harness.runtime import WorkQuestionClosed
    sessions = app.state.harness.sessions
    assert sessions._question_target("alice", sid, {"header": "交接确认"}) is None
    answers = []
    class Waiting:
        name = "waiting"
        def run(self, request, controller):
            target = {"order_id": view["order_id"], "revision": delivered["revision"], "step": "final_report"}
            if card_kind == "form":
                form = {"title": "交接", "fields": [{"name": "note", "type": "text", "label": "备注"}]}
                controller.emit("permission", kind="form", request_id="q1", tool="RequestUserInteraction", **form)
                answers.append(controller.ask_form("q1", form, {"work_target": target}))
            else:
                questions = [{"header": "交接确认", "question": "是否交接？"}]
                controller.emit("permission", kind="question", questions=questions, work_target=target, request_id="q1", tool="AskUserQuestion")
                answers.append(controller.ask_question("q1", questions, {"work_target": target}))
            return {"text": "已读取最新进度"}
    monkeypatch.setattr(sessions, "_runtime", lambda *_: Waiting())
    turn = sessions.start_turn("alice", sid, "查看交接", include_session=False)["turn_id"]
    deadline = time.monotonic() + 5
    while "q1" not in sessions._permission_meta and time.monotonic() < deadline:
        time.sleep(.02)
    assert sessions._permission_meta["q1"]["work_target"]["step"] == "final_report"
    confirmed = _ok(alice.post(root + "/confirm", json={"step": "final_report", "revision": delivered["revision"]}))
    assert confirmed["goal_met"] is True
    assert confirmed["steps"][0]["confirmed_by"] == "alice"
    deadline = time.monotonic() + 4
    while not answers and time.monotonic() < deadline:
        time.sleep(.02)
    assert isinstance(answers[0], WorkQuestionClosed)
    assert answers[0].revision == confirmed["revision"]
    assert "q1" not in sessions._permission_meta
    events = sessions.turn_events("alice", sid, turn)["events"]
    note, = [e["data"] for e in events if e["type"] == "work_question_closed"]
    assert note["request_id"] == "q1" and "已处理" in note["text"]
    assert any(m["body"] == note for m in sessions.store.get("alice", sid)["messages"])


def test_related_archives_remain_available_but_out_of_current_agent_context(tmp_path):
    app, admin, alice, chen, bob = _setup(tmp_path)
    sid_a = _session(alice)
    root_a, v_a = _open(alice, sid_a, intent="示例支付退款重复扣款核查", goal="report", ticket_id="INC-301")
    oid_a = v_a["order_id"]
    _ok(alice.post(root_a + "/steps/evidence/skip", json={"reason": "样例"}))
    rep_a = _deliver_report(alice, root_a, "历史标杆：重复扣款 2 笔已退回")
    if not rep_a["goal_met"]:
        _ok(alice.post(root_a + "/confirm", json={"step": "report", "revision": rep_a["revision"]}))

    # The archive is available on demand. Opening the order does not rank previous cases.
    sid_b = _session(bob)
    root_b, v_b = _open(bob, sid_b, intent="客户退款异常排查", goal="report", ticket_id="INC-302")
    oid_b = v_b["order_id"]

    fetched = _ok(bob.get(root_b))
    assert "related_cases" not in fetched
    visible = _ok(bob.get("/api/ledger?scope=enterprise&status=goal_met&kind=issue_triage"))
    assert any(rc["order_id"] == oid_a for rc in visible["items"])

    # The owner can discover past cases without seeding this turn with another order’s facts.
    harness = app.state.harness
    req = chat_request(
        actor="bob",
        session_id=sid_b,
        text="请开始办理",
        workspace=harness.sessions.workspace("bob", sid_b),
        skills=harness.skills,
        browser=harness.browser,
        frozen_mcp=None,
        mcp_service=None,
        work_service=harness.work,
        work={"kind": "issue_triage", "order_id": oid_b},
        board=harness.sessions.workbench,
    )
    assert "历史标杆" not in req.system_prompt
    assert "标杆案例" not in req.system_prompt
    assert oid_a not in req.system_prompt
    assert "本次真实材料为准" in req.system_prompt or "本次真实材料" in req.system_prompt


def test_clean_executive_delivery_export_and_catalogue_lamps(tmp_path):
    app, admin, alice, chen, bob = _setup(tmp_path)
    # 1. Catalogue includes lamps preview and route_count for Work Center template cards.
    cat = _ok(alice.get("/api/work/templates"))["templates"]
    triage = next(t for t in cat if t["kind"] == "issue_triage")
    assert triage["route_count"] >= 1
    assert len(triage["lamps"]) >= 2
    assert all("label" in l and "kind" in l for l in triage["lamps"])

    # Preview every published route without opening a conversation or exposing handler definitions.
    sessions = _ok(alice.get("/api/sessions"))
    preview = _ok(alice.get("/api/work/templates/issue_triage/preview"))
    assert _ok(alice.get("/api/sessions")) == sessions
    pack = app.state.work.pack("issue_triage")
    assert len(preview["routes"]) == len(pack.routes)
    for route in preview["routes"]:
        declaration = pack.route(route["id"])
        assert [s["id"] for s in route["steps"]] == list(declaration.steps)
        for step in route["steps"]:
            slot = pack.slot(step["id"])
            assert preview["descriptions"][slot.id] == slot.description
            assert step["confirm"] == (slot.id in declaration.confirm)
            assert step["expected_files"] == list(slot.expected_files)
            assert "handler" not in step and "tool" not in step

    # 2. Complete an order with an attachment and inspect both report & audit Markdown exports.
    sid = _session(alice)
    root, v = _open(alice, sid, intent="导出报告版与审计版验证", goal="report", ticket_id="INC-401")
    oid = v["order_id"]
    sha = _ok(alice.post(root + "/artifacts", content=b"clean report evidence"))["sha256"]
    _ok(
        alice.post(
            root + "/steps/evidence/deliver",
            json={
                "data": {"summary": "核心证据摘要文本", "amount": "¥1,280.00"},
                "files": [{"filename": "evidence.txt", "sha256": sha}],
            },
        )
    )
    rep = _deliver_report(alice, root, "最终结论：建议全额退款。")
    if not rep["goal_met"]:
        _ok(alice.post(root + "/confirm", json={"step": "report", "revision": rep["revision"]}))

    result = alice.get(root + "/export")
    assert result.is_success
    assert "核心证据摘要文本" in result.text
    assert "最终结论：建议全额退款。" in result.text
    assert "evidence.txt" in result.text and "report.md" in result.text
    assert sha not in result.text and "<details>" not in result.text and "```json" not in result.text
