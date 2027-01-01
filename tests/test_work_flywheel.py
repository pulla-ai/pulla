"""Exercise the lamp workbench through the same HTTP and chat interfaces as members."""

from receipt_support import adopt_web
import io
import zipfile

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall
from pulla.mcp.client import StaticConnection, StaticConnector
from pulla.server.app import create_app
from pulla.templates.access import Access


def clients(tmp_path, **kwargs):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={}, **kwargs)
    return (app, *(TestClient(app, headers={"X-Pulla-Actor": actor}) for actor in ("admin", "alice", "bob")))


def checked(response):
    assert response.is_success, response.text
    return response.json()


def session(client):
    return checked(client.post("/api/sessions", json={}))["id"]


def post(client, url, **payload):
    return checked(client.post(url, json=payload))


def open_card(client, sid, kind="issue_triage", **scope):
    card = post(client, "/api/work/open/preview", session_id=sid, kind=kind, intent="排查样例", scope=scope)
    view = post(client, "/api/work/open", session_id=sid, card_id=card["id"])
    again = post(client, "/api/work/open", session_id=sid, card_id=card["id"])
    assert again["order_id"] == view["order_id"]
    if kind == "issue_triage" and view["steps"][0]["id"] == "snapshot":
        view = adopt_web(client, view)
    return f"/api/work/{kind}/{view['order_id']}", view


def test_confirmed_open_frozen_reconciliation_and_immutable_evidence(tmp_path):
    model = ScriptedModel(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall(
                        "OpenWork",
                        {"kind": "issue_triage", "intent": "排查回执", "scope": {"ticket_id": "INC-72"}},
                    )
                ]
            ),
            ModelTurn(text="请核对开单卡"),
        ]
    )
    app, admin, alice, bob = clients(tmp_path, model=model)
    sid = session(alice)
    post(alice, f"/api/sessions/{sid}/messages", text="请正式排查这张问题单并归档")
    detail = checked(alice.get(f"/api/sessions/{sid}"))
    card = detail["work_card"]
    assert card["route_type"] == "standard" and not detail["work_id"]
    assert bob.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}).status_code == 404
    view = post(alice, "/api/work/open", session_id=sid, card_id=card["id"])
    oid = view["order_id"]
    root = f"/api/work/issue_triage/{oid}"
    from receipt_support import capture_web
    assert not view["steps"][0]["receipts"]
    assert not checked(alice.get(root))["steps"][0]["receipts"]
    view = capture_web(alice, view)
    assert view["steps"][0]["state"] == "todo" and view["steps"][0]["receipts"]
    view = adopt_web(alice, view)
    assert [s["state"] for s in view["steps"]] == ["done", "todo", "grey", "grey", "grey"]
    assert bob.get(root).status_code == 404
    assert alice.post(root + "/steps/report/deliver", json={"data": {"summary": "过早"}}).status_code == 409
    post(alice, root + "/steps/evidence/skip", reason="无额外日志", revision=view["revision"])
    body = "唯一回归样本 lantern archive".encode()
    sha = checked(alice.post(root + "/artifacts", content=body))["sha256"]
    post(
        alice,
        root + "/steps/report/deliver",
        data={"summary": "已复核"},
        files=[{"filename": "report.md", "sha256": sha}],
    )
    proposal = post(
        alice, root + "/actions/writeback/prepare", proposal={"comment": "已复核", "simulate_pending": True}
    )
    assert checked(alice.get(root))["steps"][3]["waiting_confirm"]
    frozen = post(alice, root + "/actions/writeback/submit", token=proposal["token"])
    assert frozen["status"] == "pending"
    assert (
        alice.post(root + "/actions/writeback/submit", json={"token": proposal["token"]}).status_code == 409
    )
    summary, = checked(bob.get("/api/ledger"))["items"]
    assert summary["order_id"] == oid and summary["status"] == "pending"
    assert not checked(bob.get("/api/ledger", params={"status": "goal_met"}))["items"]
    assert bob.get(root + "/artifacts/" + sha).status_code == 404
    assert not checked(bob.get("/api/ledger", params={"q": "lantern"}))["items"]
    assert checked(alice.get("/api/ledger", params={"q": "lantern"}))["items"][0]["matches"]
    done = post(alice, root + "/actions/writeback/reconcile")
    assert not done["goal_met"] and not done["frozen"]
    done = adopt_web(alice, adopt_web(alice, done))
    assert done["goal_met"] and done["steps"][-1]["receipts"][0]["adopted"]
    assert (
        checked(bob.get("/api/ledger", params={"q": "lantern", "domain": "support"}))["items"][0]["order_id"]
        == oid
    )
    assert bob.get(root + "/artifacts/" + sha).content == body
    exported = bob.get(f"/api/ledger/issue_triage/{oid}/share?format=md")
    assert exported.is_success and "report.md" in exported.text and sha not in exported.text
    refused = alice.post(root + "/steps/evidence/redo", json={"reason":"补充原始记录"})
    assert refused.status_code == 409 and "新建后续工单" in refused.text
    assert checked(alice.get(root))["revision"] == done["revision"]
    assert alice.get(root + "/artifacts/" + sha).content == bob.get(root + "/artifacts/" + sha).content == body
    assert checked(bob.get("/api/ledger", params={"q": "lantern"}))["items"]


def test_published_skill_reused_on_second_order(tmp_path):
    app, admin, alice, bob = clients(tmp_path)
    root, v = open_card(alice, session(alice))
    post(alice, root + "/steps/evidence/skip", reason="样例无附件")
    r_sha = checked(alice.post(root + "/artifacts", content=b"# report\n"))["sha256"]
    v = post(
        alice,
        root + "/steps/report/deliver",
        data={"summary": "证据给出结论"},
        files=[{"filename": "report.md", "sha256": r_sha}],
    )
    post(alice, root + "/steps/report/redo", reason="先核对报告中的原始记录")
    v = post(
        alice,
        root + "/steps/report/deliver",
        data={"summary": "报告再次复核"},
        files=[{"filename": "report.md", "sha256": r_sha}],
    )
    post(alice, root + "/confirm", step="report", revision=v["revision"])
    skill = post(alice, root + "/distill-skill")
    assert skill["source_order_id"] == v["order_id"] and "先核对报告中的原始记录" not in skill["body"]
    assert skill["warning"]
    skill["body"] += "\n由用户整理的核对方法。"
    post(alice, "/api/skills", name=skill["name"], body=skill["body"])
    sub = post(alice, "/api/skills/" + skill["name"] + "/submit")
    post(admin, "/api/enterprise/skill-submissions/" + sub["id"] + "/approve")
    sid = session(bob)
    root2, _ = open_card(bob, sid)
    assert checked(bob.get(f"/api/sessions/{sid}"))["skills"][0]["name"] == skill["name"]
    app.state.harness.sessions._model_override = ScriptedModel(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall("SearchWorkLedger", {"query": "再次复核"}),
                    ToolCall("ReadSkill", {"name": skill["name"]}),
                    ToolCall("SkipWorkStep", {"step": "evidence", "reason": "同类证据已归档"}),
                ]
            ),
            ModelTurn(text="请确认是否跳过"),
        ]
    )
    result = post(bob, f"/api/sessions/{sid}/messages", text="查看相似单据和办理方法")
    assert all(t["ok"] for t in result["tool_trace"]), result["tool_trace"]
    card = checked(bob.get(f"/api/sessions/{sid}"))["work_card"]
    assert card["type"] == "skip" and checked(bob.get(root2))["steps"][0]["state"] == "todo"
    post(bob, root2 + "/steps/evidence/skip", reason=card["reason"], revision=card["revision"])
    r2_sha = checked(bob.post(root2 + "/artifacts", content=b"# report 2\n"))["sha256"]
    v2 = post(
        bob,
        root2 + "/steps/report/deliver",
        data={"summary": "依据归档证据复核"},
        files=[{"filename": "report.md", "sha256": r2_sha}],
    )
    post(bob, root2 + "/confirm", step="report", revision=v2["revision"])
    stats = checked(admin.get("/api/skills/usage?scope=enterprise"))["items"]
    assert next(s for s in stats if s["name"] == skill["name"])["completed_orders"] == 1
    compact = post(bob, f"/api/sessions/{sid}/compact")
    assert "自动对齐" in str(compact)


def test_builder_import_undo_trial_publication_and_old_order_pin(tmp_path):
    app, admin, alice, bob = clients(tmp_path)
    sid = session(admin)
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as bundle:
        bundle.writestr("project/check.py", "print('example')\n")
        bundle.writestr("project/notes.md", "核实票据金额")
    checked(
        admin.post(
            f"/api/sessions/{sid}/files",
            files={"file": ("sample.zip", zipped.getvalue())},
            data={"path": "uploads/sample.zip"},
        )
    )
    detail = post(admin, f"/api/sessions/{sid}/builder/attach", title="核对票据")
    base = "/api/templates/" + detail["id"]
    assert {m["filename"] for m in detail["materials"]} == {
        "sample/project/check.py",
        "sample/project/notes.md",
    }
    assert alice.post(f"/api/sessions/{sid}/builder/attach", json={}).status_code == 403
    body = {
        "kind": "invoice_check",
        "title": "核对票据",
        "visibility": "private",
        "goals": {"full": "完成"},
        "slots": [
            {"id": "proof", "label": "证据", "kind": "delivery", "description": "交付证据", "optional": True, "expected_files": ["*.md"]}
        ],
        "routes": [{"id": "full", "label": "办理", "steps": ["proof"]}],
    }
    saved = checked(admin.put(base + "/draft", json={"draft": body, "draft_no": 1}))
    assert saved["ready"]
    assert admin.put(base + "/draft", json={"draft": body, "draft_no": 1}).status_code == 409
    undone = post(admin, base + "/board", operation="UndoLampBoard", draft_no=saved["draft"]["draft_no"])
    assert not undone["draft"]["body"]["slots"]
    restored = post(admin, base + "/board", operation="RedoLampBoard", draft_no=undone["draft"]["draft_no"])
    assert restored["draft"]["body"] == saved["draft"]["body"]
    assert post(admin, base + "/verify")["checked_routes"] == ["full"]
    trial = post(admin, base + "/trial", scope={})
    assert post(admin, base + "/trial", op="skip", order_id=trial["order_id"], step="proof")["goal_met"]
    assert not checked(admin.get("/api/ledger?scope=mine"))["items"]
    assert alice.post(base + "/publish", json={"confirmed": True}).status_code == 403
    assert post(admin, base + "/publish", confirmed=True)["version"] == 1
    old, first = open_card(alice, session(alice), kind="invoice_check")
    post(alice, old + "/steps/proof/skip", reason="无补充")
    assert bob.get(old.replace("/api/work/", "/api/ledger/") + "/share").status_code == 404
    assert admin.get(old.replace("/api/work/", "/api/ledger/") + "/share").is_success
    assert checked(admin.get(base + "/friction?version=1"))["steps"]["proof"]["skip_rate"] == 1
    latest = post(
        admin,
        f"/api/sessions/{session(admin)}/builder/attach",
        template_id=detail["id"],
        from_version=1,
        friction=True,
    )
    body["title"] = "新版票据核对"
    checked(admin.put(base + "/draft", json={"draft_no": latest["draft"]["draft_no"], "draft": body}))
    assert post(admin, base + "/publish", confirmed=True)["version"] == 2
    restarted, admin2, alice2, bob2 = clients(tmp_path)
    assert checked(alice2.get(old))["title"] == "核对票据"
    assert open_card(bob2, session(bob2), kind="invoice_check")[1]["template_version"] == 2


def test_sealed_mcp_hidden_from_chat_and_raw_test_receipt(tmp_path):
    connection = StaticConnection(
        tools=[{"name": "commit"}, {"name": "lookup"}],
        results={
            "commit": lambda p: {"structuredContent": {"status": "done", "request": p["request"]}},
            "lookup": {"content": [{"type": "text", "text": '{"status":"done","note":"local-test-value"}'}]},
        },
    )
    app, admin, alice, bob = clients(tmp_path, connectors={"tickets": StaticConnector(connection)})
    post(
        admin,
        "/api/enterprise/mcp",
        name="tickets",
        transport="stdio",
        command="demo",
        tools=[
            {"name": "commit", "seal_for_work": True},
            {"name": "lookup", "readonly": True, "seal_for_work": True},
        ],
    )
    post(alice, "/api/mcp/subscriptions", service="tickets")
    assert not app.state.harness.mcp.freeze("alice")["tools"]
    detail = post(admin, "/api/templates", title="回执")
    base = "/api/templates/" + detail["id"]
    spec = {
        "driver": "mcp_sealed",
        "kind": "action",
        "service": "tickets",
        "execute": "commit",
        "reconcile": "lookup",
        "credential_slot": "ticket",
        "parameters": ["comment"],
    }
    body = {
        "kind": "ticket_write",
        "title": "回执",
        "slots": [
            {"expected_files": ["receipt.json"],
                "id": "send",
                "label": "提交",
                "description": "确认写回",
                "kind": "action",
                "handler": "tickets.send",
            }
        ],
        "goals": {"full": "完成"},
        "routes": [{"id": "full", "label": "完整", "steps": ["send"]}],
        "forged_handlers": {"tickets.send": spec},
    }
    assert not checked(admin.put(base + "/draft", json={"draft": body}))["ready"]
    checked(admin.put("/api/work/credentials/test/ticket", json={"token": "local-test-value"}))
    result = post(admin, base + "/handlers/tickets.send/test", proposal={"comment": "核实"})
    assert "local-test-value" not in str(result)
    assert result["result"]["receipt"]["structuredContent"] == {"status": "done", "request": result["result"]["request_id"]}
    assert post(admin, base + "/verify")["ok"]
    spec["parameters"].append("title")
    assert not checked(admin.put(base + "/draft", json={"draft": body}))["ready"]


def test_builder_agent_reads_source_and_edits_shared_lamps(tmp_path):
    import hashlib

    source = b"Capture the incoming request, collect evidence, review the report, then archive."
    sha = hashlib.sha256(source).hexdigest()
    turns = [
        ModelTurn(tool_calls=[ToolCall("ReadLampBoard", {}), ToolCall("ReadBoardMaterial", {"sha256": sha})])
    ]
    for n, step in enumerate(["request", "evidence", "report", "archive"], 1):
        turns.append(
            ModelTurn(
                tool_calls=[
                    ToolCall(
                        "UpsertLamp",
                        {
                            "draft_no": n,
                            "lamp": {
                                "id": step,
                                "label": step,
                                "description": "交齐" + step,
                                "kind": "delivery",
                                "optional": step == "evidence",
                                "expected_files": ["*.md"],
                            },
                            "source": "project/notes.md",
                        },
                    )
                ]
            )
        )
    turns.extend(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall(
                        "UpdateBoardMeta",
                        {"draft_no": 5, "meta": {"kind": "source_review", "title": "归档核对"}},
                    )
                ]
            ),
            ModelTurn(text="四盏灯已按材料排好"),
        ]
    )
    app, admin, _, _ = clients(tmp_path, model=ScriptedModel(turns))
    sid = session(admin)
    detail = post(admin, f"/api/sessions/{sid}/builder/attach", title="归档核对")
    base = "/api/templates/" + detail["id"]
    checked(
        admin.post(
            f"/api/sessions/{sid}/files",
            files={"file": ("notes.md", source)},
            data={"path": "uploads/project/notes.md"},
        )
    )
    result = post(admin, f"/api/sessions/{sid}/messages", text="请用刚导入的材料排灯")
    assert all(t["ok"] for t in result["tool_trace"]), result["tool_trace"]
    final = checked(admin.get(base))
    assert final["draft"]["editor"] == "assistant" and final["ready"]
    body = final["draft"]["body"]
    assert body["routes"][0]["steps"] == ["request", "evidence", "report", "archive"]
    assert set(body["sources"].values()) == {"project/notes.md"}
    assert final["current_version"] is None


def test_builtin_friction_can_be_revised_without_changing_old_orders(tmp_path):
    app, admin, alice, bob = clients(tmp_path)
    template = next(
        t for t in checked(admin.get("/api/templates"))["templates"] if t["kind"] == "issue_triage"
    )
    base = "/api/templates/" + template["id"]
    root, old = open_card(alice, session(alice))
    post(alice, root + "/steps/evidence/skip")
    assert checked(admin.get(base + "/friction?version=1"))["steps"]["evidence"]["skipped"] == 1
    detail = post(
        admin,
        f"/api/sessions/{session(admin)}/builder/attach",
        template_id=template["id"],
        from_version=1,
        friction=True,
    )
    body = detail["draft"]["body"]
    body["title"] = "问题排查与回执 · 新版"
    checked(admin.put(base + "/draft", json={"draft": body, "draft_no": detail["draft"]["draft_no"]}))
    assert post(admin, base + "/publish", confirmed=True)["version"] == 2
    _, _, alice2, bob2 = clients(tmp_path)
    assert checked(alice2.get(root))["template_version"] == 1
    assert open_card(bob2, session(bob2))[1]["title"] == body["title"]


def test_studio_session_isolation_resume_and_board_undo(tmp_path):
    _, admin, member, _ = clients(tmp_path)
    daily = session(admin)
    assert member.post("/api/builder/studio", json={}).status_code == 403
    studio = post(admin, "/api/builder/studio", source_session_id=daily)
    tid, sid = studio["template_id"], studio["session_id"]
    assert sid != daily
    assert post(admin, "/api/builder/studio", template_id=tid) == studio
    for query in ("", "?source=chat", "?q=模板设计"):
        ids = [s["id"] for s in checked(admin.get("/api/sessions" + query))["sessions"]]
        assert sid not in ids
    assert checked(admin.get("/api/sessions/" + daily)).get("builder_id") is None
    assert checked(admin.get("/api/sessions/" + sid))["builder_id"] == tid
    base = "/api/templates/" + tid
    before = checked(admin.get(base))["draft"]
    result = post(
        admin,
        base + "/board",
        operation="UpsertLamp",
        draft_no=before["draft_no"],
        route="default",
        confirm=True,
        lamp={"expected_files": ["receipt.json"], "id": "notify", "kind": "action", "label": "通知回执", "description": "发送回执并核对"},
    )
    assert result["draft"]["body"]["slots"][-1]["kind"] == "action"
    assert not checked(admin.get("/api/sessions/" + daily))["messages"]
    restored = post(admin, base + "/board", operation="UndoLampBoard", draft_no=result["draft"]["draft_no"])
    assert restored["draft"]["body"] == before["body"]
    checked(admin.delete(base))
    assert admin.get("/api/sessions/" + sid).status_code == 404
    assert admin.get("/api/sessions/" + daily).is_success


def test_visual_rehearsal_frozen_receipt_cascade_and_draft_pin(tmp_path):
    _, admin, _, _ = clients(tmp_path)
    tid = post(admin, "/api/builder/studio", starter="sample")["template_id"]
    base = "/api/templates/" + tid
    draft = checked(admin.get(base))["draft"]
    payload = {"mode": "rehearsal", "draft_no": draft["draft_no"], "scope": {"route": "standard"}}
    order = post(admin, base + "/trial", **payload)
    events = []

    def act(op, step, **kwargs):
        nonlocal order
        order = post(admin, base + "/trial", **payload, op=op, step=step,
                     order_id=order["order_id"], revision=order["revision"], **kwargs)
        events.append([s["state"] for s in order["steps"]])

    act("capture", "snapshot")
    act("complete", "snapshot", receipt_ids=[order["steps"][0]["receipts"][0]["receipt_id"]])
    act("skip", "evidence")
    act("deliver", "report", data={"summary": "已核对"})
    assert order["steps"][2]["waiting_confirm"] and order["steps"][2]["files"][0]["filename"] == "report.md"
    act("confirm", "report")
    act("prepare", "writeback", proposal={"message": "演练"})
    act("submit", "writeback", delayed=True, token=order["preview"]["token"])
    assert order["frozen"]["step"] == "writeback"
    draft["body"]["title"] = "并行修订"
    checked(admin.put(base + "/draft", json={"draft": draft["body"], "draft_no": draft["draft_no"]}))
    act("reconcile", "writeback")
    act("complete", "writeback", receipt_ids=[order["steps"][3]["receipts"][0]["receipt_id"]])
    act("capture", "verified")
    act("complete", "verified", receipt_ids=[order["steps"][4]["receipts"][0]["receipt_id"]])
    assert order["goal_met"]
    act("redo", "report")
    assert events[-1] == ["done", "skipped", "todo", "grey", "grey"]
    assert not checked(admin.get("/api/ledger?scope=mine"))["items"]


def test_rehearsal_can_explicitly_simulate_missing_files_without_changing_receipts(tmp_path):
    _, admin, _, _ = clients(tmp_path)
    tid = post(admin, "/api/builder/studio", starter="sample")["template_id"]
    base = "/api/templates/" + tid
    draft = checked(admin.get(base))["draft"]
    node = next(s for s in draft["body"]["slots"] if s["id"] == "snapshot")
    node["expected_files"] = ["invoice.pdf", "details.xlsx"]
    checked(admin.put(base + "/draft", json={"draft": draft["body"], "draft_no": draft["draft_no"]}))
    payload = {"mode": "rehearsal", "scope": {"route": "standard"}}
    trial = base + "/trial"
    payload.update(order_id=post(admin, trial, **payload)["order_id"], step="snapshot")
    receipt = post(admin, trial, **payload, op="capture")["steps"][0]["receipts"][0]
    payload.update(op="complete", receipt_ids=[receipt["receipt_id"]])
    failed = admin.post(trial, json=payload)
    assert not failed.is_success and "invoice.pdf" in failed.text
    row = post(admin, trial, **payload, simulate_supplements=True)["steps"][0]
    assert row["state"] == "done" and not row["receipt_modified"]
    assert row["files"][0]["sha256"] == receipt["sha256"]
    assert {f["filename"] for f in row["files"] if f.get("file_source") == "supplemental"} == set(node["expected_files"])
    assert not checked(admin.get("/api/ledger?scope=mine"))["items"]


def test_template_enable_delete_lifecycle_and_lamp_card_summaries(tmp_path):
    _, admin, alice, bob = clients(tmp_path)

    # 1. Template summaries include domain, route_count, order_count, and primary route lamps.
    listed = checked(admin.get("/api/templates"))["templates"]
    builtin = next(t for t in listed if t["kind"] == "issue_triage")
    assert builtin["domain"] == "support"
    assert builtin["route_count"] >= 1
    assert builtin["order_count"] == 0
    assert len(builtin["lamps"]) >= 3
    assert all({"id", "label", "kind", "confirm", "optional", "stoppable"} <= set(l) for l in builtin["lamps"])

    # 2. Create, publish, disable, re-enable, and hard-delete an unused template (order_count == 0).
    created = post(admin, "/api/templates", title="审批单")
    tid = created["id"]
    body = {
        "kind": "approval_demo",
        "title": "审批单",
        "domain": "finance",
        "slots": [
            {"id": "apply", "label": "申请材料", "kind": "delivery", "description": "提交明细", "expected_files": ["*.md"]},
            {"id": "sign", "label": "财务确认", "kind": "delivery", "description": "确认金额", "expected_files": ["sign.md"]},
        ],
        "routes": [{"id": "main", "label": "标准审批", "steps": ["apply", "sign"], "confirm": ["sign"]}],
        "goals": {"main": "审批完成"},
    }
    checked(admin.put(f"/api/templates/{tid}/draft", json={"draft": body, "draft_no": created["draft"]["draft_no"]}))
    pub = post(admin, f"/api/templates/{tid}/publish", confirmed=True)
    assert pub["version"] == 1
    assert any(t["kind"] == "approval_demo" for t in checked(alice.get("/api/work/templates"))["templates"])

    # Disable removes it from opening catalogue; enable restores it.
    disabled = post(admin, f"/api/templates/{tid}/disable")
    assert disabled["status"] == "disabled"
    assert not any(t["kind"] == "approval_demo" for t in checked(alice.get("/api/work/templates"))["templates"])
    enabled = post(admin, f"/api/templates/{tid}/enable")
    assert enabled["status"] == "published"
    assert any(t["kind"] == "approval_demo" for t in checked(alice.get("/api/work/templates"))["templates"])

    # Hard-delete unused published template removes it cleanly.
    deleted = checked(admin.delete(f"/api/templates/{tid}"))
    assert deleted["mode"] == "deleted" and deleted["order_count"] == 0
    assert admin.get(f"/api/templates/{tid}").status_code == 404
    assert not any(t["kind"] == "approval_demo" for t in checked(alice.get("/api/work/templates"))["templates"])

    # 3. Open a real order on a published template, check ledger lamps summary, then archive-delete template.
    sid = session(alice)
    _, order = open_card(alice, sid, kind="issue_triage", intent="核查工单灯轨卡片")
    oid = order["order_id"]
    mine = checked(alice.get("/api/ledger?scope=mine"))["items"]
    row = next(item for item in mine if item["order_id"] == oid)
    assert row["title"]
    assert row["total_count"] == len(order["steps"])
    assert len(row["lamps"]) == len(order["steps"])
    assert row["lit_count"] == sum(1 for s in order["steps"] if s["state"] == "done")
    assert all({"id", "label", "kind", "state", "waiting_confirm", "optional"} <= set(l) for l in row["lamps"])

    # Archive-delete issue_triage because it now has 1 real order: hidden from template list & opening catalogue,
    # while the existing order and ledger remain completely readable (including after app restart).
    triage_id = next(t["id"] for t in checked(admin.get("/api/templates"))["templates"] if t["kind"] == "issue_triage")
    archived = checked(admin.delete(f"/api/templates/{triage_id}"))
    assert archived["mode"] == "archived" and archived["order_count"] == 1
    assert not any(t["id"] == triage_id for t in checked(admin.get("/api/templates"))["templates"])
    assert not any(t["kind"] == "issue_triage" for t in checked(bob.get("/api/work/templates"))["templates"])
    assert checked(alice.get(f"/api/work/issue_triage/{oid}"))["order_id"] == oid
    assert any(item["order_id"] == oid for item in checked(alice.get("/api/ledger?scope=mine"))["items"])



def test_rehearsal_mixed_capabilities_are_optional_and_individually_addressable(tmp_path):
    _, admin, _, _ = clients(tmp_path)
    tid = post(admin, "/api/builder/studio", starter="blank")["template_id"]
    base = "/api/templates/" + tid
    caps = [{"handler": "sample." + key, "title": key, "kind": kind}
            for key, kind in (("stock", "capture"), ("holds", "capture"), ("drafts", "capture"),
                              ("erp", "action"), ("srm", "action"))]
    body = {"kind": "mixed_trial", "title": "备货",
            "slots": [{"id": "plan", "kind": "action", "label": "备货", "description": "按缺口办理",
                       "capabilities": caps, "expected_files": ["result.json"]}],
            "routes": [{"id": "full", "steps": ["plan"]}], "goals": {"full": "备货完成"}}
    draft = checked(admin.get(base))["draft"]
    saved = checked(admin.put(base + "/draft", json={"draft": body, "draft_no": draft["draft_no"]}))
    payload = {"mode": "rehearsal", "draft_no": saved["draft"]["draft_no"], "scope": {"route": "full"}}
    for sequence in (caps[:3], caps[3:4], caps[3:]):
        order = post(admin, base + "/trial", **payload)
        assert len(order["steps"][0]["capabilities"]) == 5

        def act(op, **values):
            return post(admin, base + "/trial", **payload, order_id=order["order_id"], op=op,
                        step="plan", revision=order["revision"], **values)
        for cap in sequence:
            if cap["kind"] == "capture":
                order = act("capture", handler=cap["handler"], keep_open=True)
            else:
                order = act("prepare", handler=cap["handler"], proposal={"summary": "预演"}, keep_open=True)
                assert order["preview"]["handler"] == cap["handler"]
                order = act("submit", token=order["preview"]["token"], keep_open=True)
            assert not order["goal_met"] and order["steps"][0]["receipts"] and not order["steps"][0]["files"]
        order = act("complete", receipt_ids=[r["receipt_id"] for r in order["steps"][0]["receipts"]])
        assert order["goal_met"]
        assert [e["handler"] for e in order["steps"][0]["executions"]] == [c["handler"] for c in sequence]
        assert order["external_write_count"] == sum(1 for c in sequence if c["kind"] == "action")
        if not order["external_write_count"]:
            assert not order["steps"][0].get("verification")
            assert not order["steps"][0]["confirmation_mode"]


def test_published_business_diff_is_scoped_to_changes():
    from copy import deepcopy
    from pulla.templates.service import draft_diff
    previous = {"slots": [{"id": str(i), "label": str(i), "prompt": "保留原号"} for i in range(1, 15)],
                "routes": [{"id": "r", "steps": [str(i) for i in range(1, 15)]}]}
    new = deepcopy(previous)
    new["slots"][9]["prompt"] = "沿用未发送原号"
    new["routes"][0]["confirm"] = ["14"]
    diff = draft_diff(previous, new)
    assert [s["id"] for s in diff["changed"]] == ["10", "14"]
    assert diff["unchanged"] == 12 and not diff["order"]
    assert diff["changed"][0]["fields"] == [{"field": "prompt", "before": "保留原号", "after": "沿用未发送原号"}]
