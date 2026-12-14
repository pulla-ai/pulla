"""Enterprise scope ends at the template boundary. The order still has one owner."""

import pytest
from starlette.testclient import TestClient

from pulla.harness.prompts import format_catalogue
from pulla.mcp.service import merge_tools
from pulla.server.app import create_app
from pulla.templates.access import Forbidden
from pulla.work.errors import Missing
from pulla.work.ledger import result_summary


def ok(response):
    assert response.is_success, response.text
    return response.json()


@pytest.fixture
def team(tmp_path, backend):
    app = create_app(tmp_path, environ={"PULLA_DESIGNERS": "lead"})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("root", "local-test-password")
    clients = {}
    for name in ("root", "lead", "finance", "support"):
        if name != "root":
            accounts.set_password(name, "local-test-password")
        clients[name] = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue(name)})
    return app, clients


def test_module_directory_assignments_and_last_admin(team):
    app, clients = team
    root, lead, staff = (clients[k] for k in ("root", "lead", "support"))
    assert ok(lead.get("/api/me"))["roles"] == ["template_admin"]
    assert ok(lead.get("/api/auth/accounts"))["accounts"] == [
        {"name": n} for n in ("finance", "lead", "root", "support")
    ]
    assert lead.get("/api/enterprise/skills").status_code == 403
    assert root.put("/api/auth/accounts/root/roles", json={"roles": []}).status_code == 409
    roles = ["connector_admin", "mcp_admin"]
    ok(root.put("/api/auth/accounts/support/roles", json={"roles": roles}))
    me = ok(staff.get("/api/me"))
    assert me["roles"] == roles and me["can_manage_connectors"] and me["can_manage_mcp"]
    assert not me["can_manage_skills"] and not me["can_manage_templates"] and not me["is_super_admin"]
    for path in ("/api/connectors", "/api/enterprise/mcp", "/api/connectors/catalog/mcp-tools"):
        assert staff.get(path).status_code == 200
    for path in ("/api/templates", "/api/groups", "/api/auth/accounts", "/api/enterprise/skills"):
        assert staff.get(path).status_code == 403
    page = ok(root.get("/api/auth/accounts?limit=2&offset=2"))
    assert len(page["accounts"]) == 2 and page["total"] == 4 and not page["more"]
    group = ok(root.post("/api/groups", json={"name": "财务", "members": ["finance"]}))["id"]
    ok(root.put("/api/groups/" + group, json={"name": "结算"}))
    ok(root.put("/api/groups/" + group + "/members", json={"members": ["finance", "lead"]}))
    assert ok(root.get("/api/groups"))["groups"][0]["members"] == ["finance", "lead"]
    ok(root.delete("/api/groups/" + group))
    assert app.state.harness.accounts.exists("finance") and not app.state.harness.accounts.groups()


def test_template_scope_excludes_catalogue_open_archive_files_and_revoked_mutations(team):
    app, c = team
    root, finance, support, lead = [c[k] for k in ("root", "finance", "support", "lead")]
    kind = "general_delivery"
    group = ok(root.post("/api/groups", json={"name": "财务", "members": ["finance"]}))["id"]
    policy = f"/api/work/templates/{kind}/access"
    ok(
        lead.put(
            policy,
            json={"access_mode": "scoped", "allowed_groups": [group], "tags": [" 财务 ", "财务", "结算"]},
        )
    )
    get_catalog = lambda client: {x["kind"]: x for x in ok(client.get("/api/work/templates"))["templates"]}
    assert get_catalog(finance)[kind]["tags"] == ["财务", "结算"]
    assert kind not in get_catalog(support)
    preview_url = f"/api/work/templates/{kind}/preview"
    assert support.get(preview_url).status_code == 403
    preview = ok(finance.get(preview_url))
    assert preview["default_route"] == "standard"
    assert len(preview["routes"]) == len(app.state.work.pack(kind).routes)
    standard = next(r for r in preview["routes"] if r["id"] == "standard")
    assert standard["steps"] == get_catalog(finance)[kind]["lamps"]
    assert standard["steps"][0]["confirm"] and preview["descriptions"]["delivery"]
    assert "handler" not in standard["steps"][0]
    board = app.state.harness.sessions.workbench
    assert kind not in format_catalogue(app.state.work.catalogue(actor="support"))
    sid = ok(support.post("/api/sessions", json={}))["id"]
    assert kind not in {x["kind"] for x in board.card("support", sid, "ListWorkTemplates", {})["templates"]}
    args = {
        "kind": kind,
        "intent": "本月结算",
        "scope": {"po_id": "PO-R2-604", "route": "standard", "goal": "delivery"},
    }
    assert support.post("/api/work/open/preview", json={**args, "session_id": sid}).status_code == 403
    with pytest.raises(Forbidden):
        board.card("support", sid, "OpenWork", args)
    sid = ok(finance.post("/api/sessions", json={}))["id"]
    card = ok(finance.post("/api/work/open/preview", json={**args, "session_id": sid}))
    order = ok(finance.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    oid = order["order_id"]
    path = f"/api/work/{kind}/{oid}"
    sha = ok(finance.post(path + "/artifacts", content=b"original finance receipt"))["sha256"]
    view = ok(
        finance.post(
            path + "/steps/delivery/deliver", json={"files": [{"sha256": sha, "filename": "settlement.md"}]}
        )
    )
    ok(finance.post(path + "/confirm", json={"step": "delivery", "revision": view["revision"]}))
    mine = ok(finance.get("/api/ledger?scope=mine&q=PO-R2-604&tag=财务"))
    assert mine["total"] == 1 and mine["items"][0]["opening_values"]["po_id"] == "PO-R2-604"
    assert not ok(finance.get("/api/ledger?scope=mine&tag=客服"))["items"]
    assert not ok(support.get("/api/ledger?q=PO-R2-604"))["items"]
    assert not board.card("support", "", "SearchWorkLedger", {"query": "PO-R2-604"})["items"]
    assert not board.related_cases("support", kind, "another", "本月结算")
    with pytest.raises(Missing):
        board.card("support", "", "ReadArchivedWork", {"kind": kind, "order_id": oid})
    for endpoint in [
        path,
        path + "/artifacts/" + sha,
        path + "/artifacts/" + sha + "/text",
        path + "/export",
        path + "/dialogue",
        f"/api/ledger/{kind}/{oid}/share",
        f"/api/ledger/{kind}/{oid}/history",
    ]:
        assert support.get(endpoint).status_code == 404, endpoint
    ok(root.put("/api/auth/accounts/support/roles", json={"direct_templates": [kind]}))
    assert support.get(path + "/artifacts/" + sha).content == b"original finance receipt"
    ok(root.put("/api/groups/" + group + "/members", json={"members": []}))
    assert kind not in get_catalog(finance)
    for view in [
        ok(finance.get(path)),
        ok(finance.get("/api/ledger?scope=mine"))["items"][0],
        ok(finance.get(f"/api/ledger/{kind}/{oid}/share")),
    ]:
        assert view["can_write"] is False and view["can_approve"] is False
    assert finance.get(path + "/artifacts/" + sha).content == b"original finance receipt"
    assert finance.patch(path, json={"subject": "更名"}).status_code == 403
    assert finance.post(path + "/steps/delivery/redo", json={"reason": "重新办理"}).status_code == 403


def test_alternative_route_and_shortened_goal_match_approved_card(team):
    app, c = team
    root = c["root"]
    base = "/api/templates/" + ok(root.post("/api/templates", json={}))["id"]
    slots = [
        {
            "id": s,
            "label": s,
            "description": s,
            "kind": "delivery",
            "stoppable": True,
            "expected_files": [s + ".md"],
        }
        for s in ["brief", "report", "review", "send"]
    ]
    body = {
        "kind": "alternate_demo",
        "title": "路线校验",
        "tags": ["履约"],
        "slots": slots,
        "goals": {"full": "完成", "plan_only": "仅方案", "review": "复核"},
        "routes": [
            {"id": "full", "steps": ["brief", "report", "review", "send"]},
            {"id": "plan_only", "steps": ["report", "review", "send"]},
        ],
    }
    ok(root.put(base + "/draft", json={"draft": body}))
    ok(root.post(base + "/publish", json={"confirmed": True}))
    sid = ok(root.post("/api/sessions", json={}))["id"]
    args = {
        "kind": body["kind"],
        "intent": "准备方案",
        "scope": {"goal": "review", "route": "plan_only"},
        "session_id": sid,
    }
    options = ok(root.post("/api/work/open/options", json=args))
    card = ok(root.post("/api/work/open/preview", json=args))
    view = ok(root.post("/api/work/open", json={"card_id": card["id"], "session_id": sid}))
    assert view["scope"] == card["scope"] == args["scope"]
    assert [s["id"] for s in view["steps"]] == card["steps"] == options["steps"] == ["report", "review"]


def test_empty_opening_cleanup_and_supplement_cancellation(team):
    app, c = team
    root = c["root"]
    ordinary = ok(root.post("/api/sessions", json={}))["id"]
    assert root.delete("/api/sessions/" + ordinary + "?if_empty=1").status_code == 409
    empty = ok(root.post("/api/sessions", json={"work_opening": True}))["id"]
    ok(root.delete("/api/sessions/" + empty + "?if_empty=1"))
    active = ok(root.post("/api/sessions", json={"work_opening": True}))["id"]
    service = app.state.harness.sessions
    service.store.append("root", active, "user", {"text": "保留这段对话"})
    assert root.delete("/api/sessions/" + active + "?if_empty=1").status_code == 409
    turn = service.store.record_turn("root", active, "test-starting-turn")
    service._running[active] = turn["id"]
    service._pending_supplements[turn["id"]] = []
    path = "/api/sessions/" + active + "/turns/" + turn["id"] + "/supplement"
    msg = ok(root.post(path, json={"text": "未送达补充"}))
    assert msg["state"] == "queued"
    ok(root.delete(path + "/" + msg["input_id"]))
    assert "未送达补充" not in str(service.store.get("root", active)["messages"])
    assert service._pending_supplements[turn["id"]] == []
    assert root.delete(path + "/" + msg["input_id"]).status_code == 409


def test_mcp_operator_override_survives_service_refresh(team):
    app, c = team
    mcp = app.state.harness.mcp
    ok(
        c["root"].post(
            "/api/enterprise/mcp",
            json={
                "name": "office",
                "transport": "stdio",
                "command": "noop",
                "tools": [{"name": "update", "annotations": {"readOnlyHint": True}}],
            },
        )
    )
    tool = mcp.store.get_enterprise("office")["tools"][0]
    mcp.set_tools("root", "office", [{**tool, "readonly": False}])
    persisted = mcp.store.get_enterprise("office")["tools"]
    assert persisted[0]["readonly_source"] == "admin"
    assert not merge_tools([tool], persisted)[0]["readonly"]


def test_receipt_summary_uses_values_from_current_write():
    summary = result_summary(
        [
            {
                "id": "update",
                "kind": "action",
                "label": "写入",
                "state": "done",
                "evidence": {
                    "previous": {"amount": "OLD"},
                    "before": {"sku": "OLD-ID"},
                    "after": {"amount": "NEW"},
                    "received": {"sku": "NEW-ID"},
                },
            }
        ]
    )
    assert "NEW" in summary and "NEW-ID" in summary and "OLD" not in summary


def test_draft_opening_matches_employee_conditions_and_session_identity(team):
    _, clients = team
    admin, staff, peer = (clients[k] for k in ("root", "finance", "support"))
    base = "/api/templates/" + ok(admin.post("/api/templates", json={}))["id"]
    body = {
        "kind": "close_review", "title": "月结试算",
        "opening_fields": [{"name": "close", "label": "正式关账", "type": "boolean", "default": True}],
        "slots": [
            {"id": step, "label": step, "description": step, "kind": "delivery", "expected_files": [step + ".md"]}
            for step in ("report", "final")
        ],
        "routes": [
            {"id": "full", "steps": ["report", "final"], "available_when": {"truthy": "close"}},
            {"id": "draft", "steps": ["report"], "available_when": {"falsy": "close"}},
        ],
        "goals": {"full": "正式关账", "draft": "仅试算"},
    }
    draft = ok(admin.put(base + "/draft", json={"draft": body}))["draft"]
    url = base + "/opening-options"
    assert staff.post(url, json={"draft_no": draft["draft_no"]}).status_code == 403
    assert admin.post(url, json={"draft_no": draft["draft_no"] - 1}).status_code == 409
    previews = []
    for scope in ({}, {"close": False}):
        previews.append(ok(admin.post(url, json={"scope": scope, "draft_no": draft["draft_no"]})))
    assert [p["steps"] for p in previews] == [["report", "final"], ["report"]]
    assert not ok(admin.get("/api/works"))["works"]
    ok(admin.post(base + "/publish", json={"confirmed": True}))
    for scope, preview in zip(({}, {"close": False}), previews):
        args = {"kind": body["kind"], "intent": "汀桥 DZ-4683", "scope": scope}
        actual = ok(staff.post("/api/work/open/options", json=args))
        for key in ("routes", "route_type", "goal", "steps", "expected_files", "scope"):
            assert preview[key] == actual[key]
    sid = ok(staff.post("/api/sessions", json={"title": "办理月结"}))["id"]
    card = ok(staff.post("/api/work/open/preview", json={**args, "session_id": sid}))
    order = ok(staff.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    matches = ok(staff.get("/api/sessions", params={"q": "DZ-4683"}))["sessions"]
    assert [m["id"] for m in matches] == [sid]
    assert matches[0]["work_brief"]["id"] == order["order_id"]
    assert not ok(peer.get("/api/sessions", params={"q": "汀桥"}))["sessions"]
