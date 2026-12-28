"""The directory is configuration. Only a test or an authorized work-order stage calls a system."""
from receipt_support import adopt
import json
import os
from pathlib import Path

import pytest
from connector_endpoint import external as external
from starlette.testclient import TestClient

from pulla.harness.prompts import work_context_block
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import parameters
from pulla.work.errors import Conflict


def client_at(folder):
    app = create_app(folder, access=Access(frozenset({"admin"})), include_issue_triage=False, environ={})
    return TestClient(app, headers={"X-Pulla-Actor": "admin"})


def good(response):
    assert response.is_success, response.text
    return response.json()


def system(client, base):
    root = "/api/connectors"
    sys = good(client.post(root, json={"slug": "erp", "name": "采购系统", "allowed_hosts": ["localhost"],
        "base_url_test": base + "/test", "base_url_prod": base + "/prod", "credential_fields": ["token"]}))
    for env in ("test", "prod"):
        saved = good(client.put(f"/api/work/credentials/{env}/erp", json={"token": "fixture-secret-" + env}))
        assert saved["keys"] == ["token"]
    return root + "/" + sys["id"]


def field(name, label, kind):
    return {"name": name, "label": label, "type": kind, "required": True, "description": "由办理人核对"}


def test_trial_upgrade_keeps_existing_drafts_and_handles_both_previous_schemas(tmp_path):
    from pulla.templates.store import TemplateStore

    for has_status in (False, True):
        legacy = TemplateStore(tmp_path / f"old-{has_status}.sqlite")
        legacy.schema_upgrades = legacy.schema_upgrades[:2]
        with legacy.tx() as db:
            tid = legacy.create_template(db, "admin", "旧草稿")["id"]
            if has_status:
                db.execute("ALTER TABLE sealed_library ADD COLUMN http_status INTEGER")
        upgraded = TemplateStore(legacy.path)
        with upgraded.tx(False) as db:
            assert upgraded.current_draft(db, tid)["body"]["title"] == "旧草稿"
            assert db.execute("SELECT http_status FROM sealed_library").fetchone() is None
            assert db.execute("SELECT failed_at FROM handler_trial_failure").fetchone() is None


def test_settlement_lab_pack_roundtrip(tmp_path, external):
    base, calls = external
    pack = json.loads((Path(__file__).parents[1] / "docs/fixtures/settlement-lab.connector.json").read_text())
    client = client_at(tmp_path / "lab")
    # Only the test destination is redirected to this isolated, ephemeral TLS server.
    pack["connector"]["base_url_test"] = base + "/test/v1"
    pack["connector"]["allowed_hosts"].append("localhost")
    imported = good(client.post("/api/connectors/import", json={"pack": pack, "confirm": True}))
    cid = imported["id"]
    root = "/api/connectors/" + cid
    good(client.put(root, json={"credentials": {"test": {"app_key": "demo-app"}}}))
    good(client.put("/api/me/connector-credentials/" + cid,
                    json={"environment": "test", "credentials": {"staff_token": "demo-staff"}}))
    trial = root + "/capabilities/"
    good(client.post(trial + "statement/test", json={"parameters": {"statement_id": "ST-1127"}}))
    body = {"statement_id": "ST-1127", "return_id": "RT-90", "amount_fen": 218000, "expected_version": 7}
    result = good(client.post(trial + "claim/test", json={"parameters": body}))["result"]
    assert result["receipt"] == {"status": "pending", "request": result["request_id"]} and calls[-1][1] == body
    assert [c[0] for c in calls] == [
        "/test/v1/statements/ST-1127", "/test/v1/claims",
    ]


def payment():
    return {"name": "pay", "title": "支付申请", "kind": "action", "driver": "http_declarative",
            "default_output_file": "payment.json",
            "param_schema": [field("amount", "付款金额", "number"), field("supplier", "供应商", "string"),
                             field("approved", "开关", "boolean"), field("proof", "附件", "file")],
            "spec": {"endpoint": "payments/${supplier}", "method": "POST", "headers": {"X-Token": "${cred.token}"},
                     "body_template": {"value": "${amount}", "flag": "${approved}", "file": "${proof}"}}}


def test_directory_boundary_pack_and_mcp(external, tmp_path):
    base, calls = external
    client = client_at(tmp_path / "a")
    root = system(client, base)
    member = {"X-Pulla-Actor": "employee"}
    assert client.get(root, headers=member).status_code == 403
    assert client.post(root + "/capabilities", json=payment(), headers=member).status_code == 403
    assert "fixture-secret" not in (tmp_path / "a/secrets/work-test-erp.json").read_text()
    mcp = client.app.state.harness.mcp.store
    record = mcp.upsert_enterprise("admin", {"name": "native", "transport": "http", "config": {"url": base + "/mcp"},
        "auth_schema": [{"key": "token", "header": "X-Token"}],
        "tools": [{"name": "read_one", "readonly": True, "seal_for_work": False}]})
    cap = {"name": "read", "title": "查询", "kind": "capture", "driver": "mcp_sealed", "default_output_file": "read.json",
           "param_schema": [field("count", "数量", "integer")], "spec": {"service": "native", "capture": "read_one",
           "mcp_arg_map": {"limit": "${count}", "category": "supplier"}}}
    good(client.post(root + "/capabilities", json=cap))
    assert calls == []
    res = good(client.post(root + "/capabilities/read/test", json={"parameters": {"count": "0"}}))
    assert res["result"]["structuredContent"]["echo"]["arguments"] == {"limit": 0, "category": "supplier"}
    assert res["result"]["structuredContent"]["auth"] == calls[-1][2] == "fixture-secret-test"
    assert mcp.get_enterprise("native") == record and mcp.list_subscriptions("employee") == []
    lib = good(client.get("/api/sealed-library"))["tools"][0]
    assert lib["name"] == "erp.read" and lib["connector_name"] == "采购系统" and lib["verified_at"]
    py = {"name": "local", "title": "读取文件", "kind": "capture", "driver": "python_isolated",
          "default_output_file": "snapshot.json", "spec": {"source": "def capture(payload, ctx):\n    return {'ok': True}"}}
    good(client.post(root + "/capabilities", json=py))
    bundle = good(client.get(root + "/export"))
    assert "fixture-secret" not in json.dumps(bundle) and "verified_at" not in str(bundle)
    dest = client_at(tmp_path / "b")
    archive = client.get(root + "/export?format=zip").content
    upload = {"file": ("erp.zip", archive, "application/zip")}
    preview = good(dest.post("/api/connectors/import", files=upload))
    assert len(preview["capabilities"]) == 2 and not good(dest.get("/api/connectors"))["connectors"]
    imported = good(dest.post("/api/connectors/import", files=upload, data={"confirm": "true"}))
    assert not imported["credentials"]["test"]["keys"] and not any(t["verified_at"] for t in imported["capabilities"])
    assert good(dest.get("/api/connectors/" + imported["id"] + "/export")) == bundle
    # A pack carries the tool name, not an account subscription or the source company's credentials.
    dest.app.state.harness.mcp.store.upsert_enterprise("admin", record)
    imported_trial = f"/api/connectors/{imported['id']}/capabilities/read/test"
    assert dest.post(imported_trial, json={"parameters": {"count": 1}}).status_code == 409
    good(dest.put("/api/work/credentials/test/erp", json={"token": "destination-only-key"}))
    good(dest.post(imported_trial, json={"parameters": {"count": 1}}))
    assert calls[-1][2] == "destination-only-key"
    assert dest.post("/api/connectors/import", json={"pack": bundle, "confirm": True}).status_code == 409
    bad = {**bundle, "connector": {**bundle["connector"], "slug": "oops"},
           "capabilities": [bundle["capabilities"][0], {**bundle["capabilities"][0], "name": "bad", "default_output_file": "../bad"}]}
    assert dest.post("/api/connectors/import", json={"pack": bad, "confirm": True}).status_code == 400
    assert len(good(dest.get("/api/connectors"))["connectors"]) == 1
    assert good(client.get("/api/connectors"))["connectors"][0]["verified_count"] == 1
    mcp.upsert_enterprise("admin", {**record, "config": {"url": base + "/moved"}})
    assert good(client.get("/api/connectors"))["connectors"][0]["verified_count"] == 0
    assert not any(t["verified_at"] for t in good(client.get(root))["capabilities"])
    good(client.put(root, json={"base_url_test": base + "/sandbox"}))
    assert not any(t["verified_at"] for t in good(client.get(root))["capabilities"])


def test_bound_inputs_preview_human_dispatch_and_immutable_version(external, tmp_path):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    cap = payment()
    cap["param_schema"][0]["default"] = 123  # Prefill for a trial, never a live payment.
    good(client.post(root + "/capabilities", json=cap))
    bindings = {"amount": {"from": "proposal"}, "supplier": {"from": "scope", "key": "vendor", "locked": True},
                "approved": {"from": "const", "value": False}, "proof": {"from": "slot_files", "slot": "material"}}
    api = root + "/capabilities/pay"
    spec = good(client.post(api + "/binding", json={"input_bindings": bindings}))["spec"]
    tpl = "/api/templates/" + good(client.post("/api/templates", json={}))["id"]
    body = {"title": "采购付款", "kind": "payments", "opening_fields": [{"name": "vendor"}], "slots": [
        {"id": "material", "kind": "delivery", "label": "原件", "description": "提交原件", "expected_files": ["original.txt"]},
        {"id": "pay", "kind": "action", "label": "付款", "description": "核对申请", "expected_files": ["payment.json"],
         "handler": "local.pay", "connector_tool": "erp.pay", "input_bindings": bindings}],
        "routes": [{"id": "full", "steps": ["material", "pay"], "label": "付款"}], "goals": {"full": "交付付款回执"},
        "forged_handlers": {"local.pay": spec}}
    good(client.put(tpl + "/draft", json={"draft": body}))
    sample = {"scope": {"vendor": "SUP"}, "proposal": {"amount": "0"}, "slot_files": {"material": {"original.txt": "原件"}}}
    assert not calls
    node_trial = good(client.post(tpl + "/handlers/local.pay/test", json=sample))
    assert node_trial["transport_status"] == "received" and node_trial["http_status"] == 200
    trace = node_trial["request_preview"][0]
    assert trace["method"] == "POST" and trace["status_code"] == 200 and trace["latency_ms"] >= 0
    assert "fixture-secret" not in json.dumps(trace)
    assert calls[-1][0] == "/test/payments/SUP" and calls[-1][1]["value"] == 0
    assert good(client.post(tpl + "/publish", json={"confirmed": True}))["version"] == 1
    work = client.app.state.work
    oid = work.open("employee", "payments", "付款", {"goal": "full", "vendor": "SUP-2"}, approved_goal="full")["order_id"]
    args = ("employee", "payments", oid)
    work.put(*args, "material", uploads={"original.txt": "原件".encode()})
    context = work_context_block(work.read(*args))
    assert "付款金额" in context and "供应商" not in context and "cred.token" not in context
    with pytest.raises(ValueError, match="付款金额.*amount.*数字"):
        work.prepare_action(*args, "pay", {})
    with pytest.raises(ValueError, match="付款金额"):
        work.prepare_action(*args, "pay", {"amount": "无"})
    with pytest.raises(ValueError, match="已锁定.*supplier"):
        work.prepare_action(*args, "pay", {"amount": 5, "supplier": "other"})
    check = work.prepare_action(*args, "pay", {"amount": "-70.60"})
    assert check["prepared"]["after"] == {"amount": -70.6, "supplier": "SUP-2", "approved": False,
        "proof": {"filename": "original.txt", "content": "原件", "encoding": "utf-8"}}
    with pytest.raises(Conflict):
        work.submit_action(*args, "pay", token=check["token"])
    with pytest.raises(Conflict, match="重新核对"):
        work.prepare_action(*args, "pay", {"amount": 10}, editing_token="expired")
    assert len(calls) == 1
    cap["spec"]["endpoint"] = "new/${supplier}"
    good(client.post(root + "/capabilities", json=cap))
    assert "同步" in client.post(tpl + "/publish", json={"confirmed": True}).text
    body["forged_handlers"]["local.pay"] = good(client.post(api + "/binding", json={"input_bindings": bindings}))["spec"]
    good(client.put(tpl + "/draft", json={"draft": body}))
    assert client.post(tpl + "/publish", json={"confirmed": True}).status_code == 409
    good(client.post(tpl + "/handlers/local.pay/test", json=sample))
    assert good(client.post(tpl + "/publish", json={"confirmed": True}))["version"] == 2
    adopt(work, args[0], work.submit_action(*args, "pay", token=check["token"], user_confirmed=True))
    assert calls[-1][0:3] == ("/prod/payments/SUP-2", {"value": -70.6, "flag": False, "file": check["prepared"]["after"]["proof"]}, "fixture-secret-prod")
    result = work.read(*args)
    stored = result["steps"][1]["files"][0]
    assert stored["filename"] == "payment.json" and json.loads(work.get_artifact(*args, stored["sha256"]))["endpoint"] == "/prod/payments/SUP-2"


@pytest.mark.skipif(os.environ.get("PULLA_RUN_SEALED_TEST") != "1", reason="显式启用本机 Docker 集成")
def test_python_connector_host_proxy_and_capture_proposal(external, tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "docker")
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    code = """def capture(payload, ctx):
    import os
    login = ctx.http('POST', '/login')
    signature = ctx.hmac_sha256('token', 'lookup')
    response = ctx.http('POST', '/lookup', headers={'X-Token': '${cred.token}', 'X-Signature': signature}, json=payload)
    return {'reply': response['data'], 'secret_in_environment': 'token' in os.environ,
            'fresh': not login['data']['already_logged_in']}
"""
    cap = {"name": "lookup", "kind": "capture", "driver": "python_isolated", "default_output_file": "lookup.json",
           "param_schema": [field("entries", "项目清单", "json")], "spec": {"source": code}}
    good(client.post(root + "/capabilities", json=cap))
    res = good(client.post(root + "/capabilities/lookup/test", json={"parameters": {"entries": "[1,2]"}}))
    assert res["result"] == {"reply": {"echo": {"entries": [1, 2]}, "auth": "fixture-secret-test", "endpoint": "/test/lookup",
                                       "session": "session=transient-session", "signed": True},
                             "secret_in_environment": False, "fresh": True}
    assert calls[-1][2] == "fixture-secret-test"
    spec = good(client.post(root + "/capabilities/lookup/binding", json={}))["spec"]
    tpl = "/api/templates/" + good(client.post("/api/templates", json={}))["id"]
    draft = {"title": "取数", "kind": "lookup", "slots": [{"id": "proof", "label": "取数", "description": "归档原件",
             "kind": "capture", "expected_files": ["lookup.json"], "connector_tool": "erp.lookup", "handler": "read"}],
             "routes": [{"id": "full", "label": "取数", "steps": ["proof"]}], "goals": {"full": "完成取数"}, "forged_handlers": {"read": spec}}
    good(client.put(tpl + "/draft", json={"draft": draft}))
    good(client.post(tpl + "/handlers/read/test", json={"proposal": {"entries": []}}))
    good(client.post(tpl + "/publish", json={"confirmed": True}))
    work = client.app.state.work
    oid = work.open("owner", "lookup", "取数", {"goal": "full"}, approved_goal="full")["order_id"]
    args = ("owner", "lookup", oid)
    assert "CaptureWorkSlot" in work.advance_captures(*args)["actions"] and len(calls) == 4
    assert adopt(work, args[0], work.capture(*args, "proof", {"entries": []}))["goal_met"]
    assert calls[-1] == ("/prod/lookup", {"entries": []}, "fixture-secret-prod")


def test_physical_types_and_reserved_names():
    fields = [field("flag", "开关", "boolean"), field("n", "数量", "integer"), field("doc", "文档", "json")]
    assert parameters.normalize(fields, {"flag": "false", "n": "-2.0", "doc": "{}"}) == {"flag": False, "n": -2, "doc": {}}
    for bad in (True, 1.25, [], "NaN", "abc"):
        with pytest.raises(ValueError, match="数量"):
            parameters.normalize(fields[1:2], {"n": bad})
    for bad in ("request", "1bad"):
        with pytest.raises(ValueError):
            parameters.schema([field(bad, "", "number")])


def test_curl_preserves_query_and_nested_body_and_omits_absent_inputs(external, tmp_path):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    parsed = good(client.post("/api/connectors/catalog/parse-curl", json={
        "kind": "action", "curl": f"curl '{base}/test/new?region=z&token=curl-secret' --json " +
        """'{"order":{"amount":0,"enabled":false,"password":"body-secret"}}'"""}))
    assert "curl-secret" not in str(parsed) and "body-secret" not in str(parsed)
    spec = parsed["spec"]
    assert spec["body_template"]["order"]["password"] == "${cred.password}"
    cap = {"name": "call", "title": "提交金额", "kind": "action", "driver": "http_declarative",
           "default_output_file": "actual.json", "param_schema": [field("amount", "金额", "number"),
           field("enabled", "开关", "boolean"), field("region", "区域", "string"),
           {"name": "note", "type": "string"}], "spec": spec}
    spec["body_template"]["note"] = "${note}"
    good(client.put("/api/work/credentials/test/erp", json={"password": "sample-pass"}))
    good(client.post(root + "/capabilities", json=cap))
    actual = good(client.post(root + "/capabilities/call/test", json={"parameters": parsed["sample"]["proposal"]}))
    assert calls[-1][:2] == ("/test/new?region=z&token=fixture-secret-test",
                             {"order": {"amount": 0, "enabled": False, "password": "sample-pass"}})
    assert "fixture-secret" not in str(actual["request_preview"]) and "sample-pass" not in str(actual["request_preview"])
    assert actual["result"]["receipt"]["echo"] == calls[-1][1]


def test_ungrouped_capability_can_be_moved_without_replacing_another(tmp_path):
    client = client_at(tmp_path)
    old = {"name": "legacy.read", "title": "读取", "spec": {"driver": "python_isolated", "kind": "capture",
           "source": "def capture(payload, ctx):\n    return {'ok': True}"}}
    good(client.post("/api/sealed-library", json=old))
    catalog = good(client.get("/api/connectors"))
    assert [t["name"] for t in catalog["ungrouped"]] == ["legacy.read"]
    sys = good(client.post("/api/connectors", json={"slug": "records", "name": "档案"}))
    path = "/api/connectors/" + sys["id"] + "/capabilities"
    item = {**old, "name": "read", "default_output_file": "report.json"}
    good(client.post(path, json=item))
    assert client.post(path, json={**item, "move_from": old["name"]}).status_code == 409
    moved = good(client.post(path, json={**item, "name": "history", "move_from": old["name"]}))
    assert moved["name"] == "records.history" and not good(client.get("/api/connectors"))["ungrouped"]


def test_designer_binds_verified_capability_without_access_to_implementation(external, tmp_path):
    base, calls = external
    app = create_app(tmp_path, include_issue_triage=False, environ={"PULLA_DESIGNERS": "lead"})
    h = app.state.harness
    h.accounts.setup_first_admin("it", "demo-admin")
    for name in ("lead", "member"):
        h.accounts.set_password(name, "demo-member")
    it, lead, member = [TestClient(app, headers={"Authorization": "Bearer " + h.accounts.issue(name)})
                        for name in ("it", "lead", "member")]
    root = system(it, base)
    good(it.put(root, json={"base_url_prod": ""}))
    cap = {"name": "lookup", "title": "采购回执", "kind": "capture", "driver": "http_declarative",
           "param_schema": [field("number", "采购单", "string")],
           "spec": {"method": "GET", "endpoint": "/lookup/${number}?token=${cred.token}"}}
    good(it.post(root + "/capabilities", json=cap))
    api = root + "/capabilities/lookup"
    trial = good(it.post(api + "/test", json={"parameters": {"number": "PO-20"}}))
    preview, = trial["request_preview"]
    assert preview["method"] == "GET" and "/test/lookup/PO-20?" in preview["url"]
    assert preview["params"]["token"] == "[已隐藏]" and "fixture-secret" not in str(preview)
    assert good(it.get("/api/connectors"))["connectors"][0]["verified_count"] == 1
    assert good(lead.get("/api/me"))["can_design_templates"] and not good(lead.get("/api/me"))["is_admin"]
    assert member.get(root).status_code == member.get("/api/templates").status_code == 403
    for client in (lead, member):
        assert client.get("/api/work/credentials/test/erp").status_code == 403
        assert client.get("/api/auth/accounts").status_code == (200 if client is lead else 403)
        assert client.get("/api/enterprise/mcp").status_code == 403
        assert client.post("/api/enterprise/mcp", json={}).status_code == 403
        assert client.post(root + "/capabilities", json=cap).status_code == 403
        assert client.post(api + "/test", json={}).status_code == 403
    assert member.get("/api/enterprise/skills").status_code == 403
    skill = {"name": "purchase-review", "body": "# 采购核对\n\n核对采购回执。"}
    assert lead.post("/api/enterprise/skills", json=skill).status_code == 403
    catalog = good(lead.get(root))
    assert catalog["capabilities"][0]["verified_at"]
    assert catalog["capabilities"][0]["default_output_file"] == "any_file"
    assert not ({"spec", "credential_fields", "base_url_prod"} & (catalog.keys() | catalog["capabilities"][0].keys()))
    target = "/api/templates/" + good(lead.post("/api/templates", json={}))["id"]
    bindings = {"number": {"from": "scope", "key": "po_id"}}
    adapter = good(lead.post(api + "/binding", json={"input_bindings": bindings}))["spec"]
    assert "allowed_hosts" not in adapter and "test" not in adapter
    body = {"kind": "purchase", "title": "查采购回执", "routes": [{"id": "full", "steps": ["receipt"]}],
            "slots": [{"id": "receipt", "kind": "capture", "label": "采购回执", "description": "外部回执入档",
                       "expected_files": ["receipt.json"], **adapter}], "goals": {"full": "收到回执"}}
    draft = good(lead.put(target + "/draft", json={"draft": body}))
    assert "po_id" in str(draft["issues"])
    assert lead.post(target + "/publish", json={"confirmed": True}).status_code == 409
    body["opening_fields"] = [{"name": "po_id", "required": True}]
    saved = good(lead.put(target + "/draft", json={"draft": body}))
    assert saved["ready"]
    supervisor = good(lead.post(target + "/verify"))
    admin = good(it.post(target + "/verify"))
    assert supervisor["runtime_readiness"] == admin["runtime_readiness"]
    assert supervisor["runtime_readiness"][0]["system"] == "采购系统"
    assert not supervisor["prod_ready"] and "prod_issues" not in supervisor
    assert "fixture-secret" not in str(supervisor) and base not in str(supervisor)
    good(it.put(root, json={"base_url_prod": base + "/prod"}))
    from pulla.templates.board import operate
    tid = target.split("/")[-1]
    saved = operate(app.state.templates, "lead", tid, "AdoptSealedLibraryTool", {
        "draft_no": saved["draft"]["draft_no"], "step": "receipt", "library_name": "erp.lookup", "input_bindings": bindings,
    })
    assert saved["audit"]["ok"] and not saved["issues"]
    assert "forged_handlers" not in saved["draft"]["body"]
    assert app.state.templates.get("it", tid)["audit"]["handlers"]["connector.receipt"]["tested"]
    for actor, action in (("it", "BindConnectorCapability"), ("lead", "AdoptSealedLibraryTool")):
        with pytest.raises(ValueError) as error:
            operate(app.state.templates, actor, tid, action, {
                "draft_no": saved["draft"]["draft_no"], "step": "receipt", "library_name": "erp.lookup",
                "input_bindings": {"number": {"from": "wrong-source"}},
            })
        msg = str(error.value)
        assert all(key in msg for key in ("必填：number", "po_id", "receipt", "scope", "slot_files", "const", "proposal")), msg
        assert "fixture-secret" not in msg and "不支持 slot_data" in msg
        assert app.state.templates.get(actor, tid)["draft"]["draft_no"] == saved["draft"]["draft_no"]
    assert good(lead.post(target + "/publish", json={"confirmed": True}))["version"] == 1
    assert not good(lead.get(target))["pending_publication"] and len(calls) == 1
    assert good(member.get("/api/work/templates"))["templates"][0]["connector_names"] == ["采购系统"]
    body["title"] = "核对本次采购"
    assert good(lead.put(target + "/draft", json={"draft": body}))["pending_publication"]
    assert "forged_handlers" not in good(lead.get(target + "/versions"))["versions"][0]["body"]
    internal = good(it.get(target))["draft"]["body"]["forged_handlers"]
    assert lead.put(target + "/draft", json={"draft": {**body, "forged_handlers": internal}}).status_code == 403
    account = "/api/auth/accounts/lead/designer"
    good(it.put(account, json={"enabled": False}))
    assert not good(lead.get("/api/me"))["can_design_templates"] and lead.get(target).status_code == 403
    good(it.put(account, json={"enabled": True}))
    assert good(lead.get(target))["pending_publication"]


def test_mcp_receipt_mapping_error_shows_keys_and_reuses_request(external, tmp_path):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    client.app.state.harness.mcp.store.upsert_enterprise("admin", {
        "name": "srm", "transport": "http", "config": {"url": base + "/mcp"},
        "tools": [{"name": "lookup_receipt", "readonly": True,
                   "input_schema": {"type": "object", "properties": {"request": {"type": "string"}}}}],
    })
    spec = {"service": "srm", "capture": "lookup_receipt", "mcp_arg_map": {"request_no": "${number}"}}
    cap = {"name": "lookup", "title": "查询回执", "kind": "capture", "driver": "mcp_sealed",
           "default_output_file": "receipt.json", "param_schema": [field("number", "回执号", "string")], "spec": spec}
    url = root + "/capabilities/lookup/test"
    params = {"parameters": {"number": "SRM-421"}}
    good(client.post(root + "/capabilities", json=cap))
    bad = client.post(url, json=params)
    assert good(bad)["result"]["error"] == {"code": -32602, "message": "request is required"}
    assert not bad.json()["passed"] and not bad.json()["verified_at"]
    assert bad.json()["expected_schema_keys"] == ["request"]
    assert bad.json()["actual_sent_keys"] == ["request_no"]
    spec["mcp_arg_map"] = {"request": "${number}"}
    good(client.post(root + "/capabilities", json=cap))
    assert good(client.post(url, json=params))["result"]["structuredContent"]["echo"]["arguments"] == {"request": "SRM-421"}
    queries = [req["params"]["name"] for _, req, _ in calls if req["method"] == "tools/call"]
    assert queries == ["lookup_receipt", "lookup_receipt"]


def _bound_trial(client, base, driver, kind):
    root = system(client, base)
    if driver == "mcp_sealed":
        client.app.state.harness.mcp.store.upsert_enterprise("admin", {
            "name": "srm", "transport": "http", "config": {"url": base + "/mcp"},
            "tools": [{"name": "trial", "readonly": kind == "capture"}],
        })
        spec = {"service": "srm", **({"capture": "trial"} if kind == "capture" else {"execute": "trial", "sync_receipt": True})}
    else:
        spec = {"endpoint": "lookup/${sample}"}
    cap = {"name": "query", "title": "核对", "kind": kind, "driver": driver,
           "param_schema": [field("sample", "样例", "string")], "spec": spec}
    good(client.post(root + "/capabilities", json=cap))
    api = root + "/capabilities/query"
    bound = good(client.post(api + "/binding", json={}))["spec"]
    tid = good(client.post("/api/templates", json={}))["id"]
    tpl = f"/api/templates/{tid}"
    draft = {"kind": "trial", "title": "核对", "goals": {"full": "核对"}, "routes": [{"id": "full", "steps": ["check"]}],
             "slots": [{"id": "check", "kind": kind, "label": "核对", "description": "取得回执",
                        "expected_files": ["any_file"], "handler": "query", "connector_tool": "erp.query"}],
             "forged_handlers": {"query": bound}}
    good(client.put(tpl + "/draft", json={"draft": draft}))
    return root, api, tid, draft


@pytest.mark.parametrize(("driver", "kind", "failure"), [
    ("http_declarative", "capture", "unavailable"),
    ("http_declarative", "capture", "truncated"),
    ("mcp_sealed", "capture", "unavailable"),
    ("mcp_sealed", "action", "unavailable"),
    ("mcp_sealed", "capture", "rpc"),
    ("mcp_sealed", "capture", "html"),
    ("mcp_sealed", "action", "wrong-id"),
])
def test_protocol_failure_blocks_reuse_and_publication_but_preserves_reply(external, tmp_path, driver, kind, failure):
    client = client_at(tmp_path / "app")
    root, api, tid, draft = _bound_trial(client, external[0], driver, kind)
    tpl = f"/api/templates/{tid}"

    def run_trial(sample, *, enterprise=False):
        url = api + "/test" if enterprise else tpl + "/handlers/query/test"
        return good(client.post(url, json={"parameters" if enterprise else "proposal": {"sample": sample}}))

    # Vendor fields and nested MCP data have no say in either test gate.
    assert run_trial("business-fields", enterprise=True)["verified_at"]
    valid = run_trial("business-fields")
    assert valid["passed"]
    if driver == "mcp_sealed":
        raw = valid["result"] if kind == "capture" else valid["result"]["receipt"]
        assert valid["mcp_envelope_ok"] and raw["structuredContent"]["ok"] is False
    assert good(client.post(tpl + "/verify"))["ok"]
    failed = run_trial(failure)
    assert not failed["passed"]
    with client.app.state.templates.store.tx(False) as db:
        assert not db.execute("SELECT 1 FROM handler_test WHERE template_id=?", (tid,)).fetchone()
    assert not good(client.post(tpl + "/verify"))["ok"]
    # A bad step sample must not revoke the directory's proof for other templates.
    other = "/api/templates/" + good(client.post("/api/templates", json={}))["id"]
    assert good(client.put(other + "/draft", json={"draft": draft}))["ready"]
    failed_cap = run_trial(failure, enterprise=True)
    assert not failed_cap["verified_at"] and not good(client.get(root))["capabilities"][0]["verified_at"]
    for trial in (failed, failed_cap):
        assert not trial["passed"] and trial["transport_status"] == "received" and trial["request_preview"]
        raw = trial["result"] if kind == "capture" else trial["result"]["receipt"]
        if failure == "truncated":
            assert trial["http_status"] == 200 and trial["truncated"] and raw == '{"partial":'
        elif driver == "http_declarative":
            assert trial["http_status"] == 503 and "503" in raw
        elif failure in ("html", "wrong-id"):
            assert trial["http_status"] == 200 and not trial["mcp_envelope_ok"]
            assert raw == "<html>Login</html>" if failure == "html" else raw["id"] == "another-request"
        elif failure == "rpc":
            assert trial["http_status"] == 200 and raw["error"]["message"] == "bad arguments"
        else:
            assert trial["http_status"] == 200 and raw["isError"] and raw["content"][0]["text"] == "original"
    audit = good(client.post(tpl + "/verify"))
    assert not audit["handlers"]["query"]["tested"] and any(i["code"] == "test" for i in audit["issues"])
    assert client.post(tpl + "/publish", json={"confirmed": True}).status_code == 409
    assert run_trial("business-fields")["passed"]
    assert good(client.post(tpl + "/publish", json={"confirmed": True}))["version"] == 1


def test_template_retest_timeout_only_invalidates_the_current_binding(external, tmp_path, monkeypatch):
    client = client_at(tmp_path / "app")
    _, api, tid, draft = _bound_trial(client, external[0], "http_declarative", "capture")
    tpl = f"/api/templates/{tid}"
    url = tpl + "/handlers/query/test"
    sample = {"sample": "business-fields"}
    assert good(client.post(api + "/test", json={"parameters": sample}))["verified_at"]
    assert good(client.post(url, json={"proposal": sample}))["passed"]
    assert good(client.post(tpl + "/verify"))["ok"]

    def timeout(*args):
        raise TimeoutError

    with monkeypatch.context() as m:
        m.setattr("pulla.work.sealed_runner._open_response", timeout)
        failed = client.post(url, json={"proposal": sample})
    assert failed.status_code == 409 and "超时" in failed.json()["error"] and failed.json()["request_preview"]
    with client.app.state.templates.store.tx(False) as db:
        assert not db.execute("SELECT 1 FROM handler_test WHERE template_id=?", (tid,)).fetchone()
    assert not good(client.post(tpl + "/verify"))["handlers"]["query"]["tested"]
    assert client.post(tpl + "/publish", json={"confirmed": True}).status_code == 409
    other = "/api/templates/" + good(client.post("/api/templates", json={}))["id"]
    assert good(client.put(other + "/draft", json={"draft": draft}))["ready"]
    assert good(client.post(url, json={"proposal": sample}))["passed"]
    assert good(client.post(tpl + "/verify"))["ok"]


def test_connector_stop_reports_prior_writes_without_counting_queries(external, tmp_path):
    from pulla.harness.work_tools import connector_tools

    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    sid = good(client.post("/api/connectors/studio", json={}))["id"]
    sessions = client.app.state.harness.sessions
    for name, kind in (("reserve", "action"), ("zero", "capture")):
        good(client.post(root + "/capabilities", json={
            "name": name, "title": name, "kind": kind, "driver": "http_declarative",
            "default_output_file": "snapshot.json", "spec": {"endpoint": name},
        }))
        sessions.store.record_turn("admin", sid, name)
        tools = {t.name: t.handler for t in connector_tools(sessions.workbench, "admin", sid, turn_id=name)}
        result = tools["TestConnectorCapability"]({"connector_slug": "erp", "name": name, "parameters": {}})
        assert result["ok"], result
        summary = sessions._build_interrupt_summary("admin", sid, name, status="stopped")
        assert summary["test_write_count"] == 1 and summary["test_unconfirmed"] == 0
        assert summary["turn_test_attempts"] == int(kind == "action")
        sessions.store.finish_turn(name, "stopped", {"interrupt_summary": summary})
    assert len(calls) == 2
    assert not sessions.store.connector_test_writes("other", sid, "zero")


def test_connector_batch_exposes_http_response_and_local_rejection_is_distinct(external, tmp_path):
    from pulla.harness.work_tools import connector_tools
    from pulla.sdkhost.tools import _as_result

    base, calls = external
    client = client_at(tmp_path)
    system(client, base)
    sid = good(client.post("/api/connectors/studio", json={}))["id"]
    tools = {t.name: t.handler for t in connector_tools(client.app.state.harness.sessions.workbench, "admin", sid)}
    cap = {"name": "lookup", "title": "查账", "kind": "capture", "driver": "http_declarative",
           "spec": {"endpoint": "forbidden", "method": "GET"}}
    result = tools["BatchSaveConnectorCapabilities"]({"connector_slug": "erp", "capabilities": [cap],
                                                      "test_readonly": True})
    trial = result["saved"][0]["test"]
    assert trial["http_status"] == 403 and "403" in trial["result"]
    assert trial["transport_status"] == "received"
    for name, args in [("ProbeConnector", {"mode": "invalid"}),
                       ("TestConnectorCapability", {"name": "lookup", "parameters": {"x": 0}})]:
        assert _as_result(tools[name]({"connector_slug": "erp", **args}))["is_error"]
    assert len(calls) == 1


def test_connector_empty_vs_no_response_and_credential_changes(external, tmp_path, backend):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    errors = {"forbidden": 403, "unavailable": 503}
    for name in ("zero", "holds", "blank", *errors):
        good(client.post(root + "/capabilities", json={
            "name": name, "title": "预留记录" + name, "kind": "capture", "driver": "http_declarative",
            "description": "核对库存明细", "default_output_file": "snapshot.json", "spec": {"endpoint": name},
        }))
        response = client.post(f"{root}/capabilities/{name}/test", json={})
        trial = good(response)
        assert trial["ok"] and "empty_result" not in trial
        assert bool(trial["verified_at"]) == (name not in errors)
        assert trial["http_status"] == errors.get(name, 200)
        cap = next(c for c in good(client.get(root))["capabilities"] if c["name"] == "erp." + name)
        assert cap["http_status"] == trial["http_status"] and cap["verified_at"] == trial["verified_at"]
        if name in errors:
            assert str(errors[name]) in trial["result"]
        else:
            assert trial["result"] == {"zero": [], "holds": {"holds": []}, "blank": ""}[name]
    for query in ("预留", "库存"):
        matches = good(client.get("/api/connectors", params={"q": query}))["connectors"]
        assert len(matches) == 1 and matches[0]["verified_count"] == 3
    slot = "/api/work/credentials/test/erp"
    assert not good(client.put(slot, json={"token": "fixture-secret-test"}))["retest"]
    assert not good(client.put(slot, json={"other_key": "unused"}))["retest"]
    assert good(client.get("/api/connectors"))["connectors"][0]["verified_count"] == 3
    assert sorted(good(client.put(slot, json={"token": "replaced"}))["retest"]) == ["erp.blank", "erp.holds", "erp.zero"]
    assert good(client.get("/api/connectors"))["connectors"][0]["verified_count"] == 0
    assert len(calls) == 5


def test_live_production_address_and_async_trial(external, tmp_path, backend):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    good(client.put(root, json={"base_url_prod": ""}))
    cap = {"name": "read", "title": "读取订单", "kind": "capture", "driver": "http_declarative",
           "default_output_file": "snapshot.json", "spec": {"endpoint": "zero"}}
    good(client.post(root + "/capabilities", json=cap))
    api = root + "/capabilities/read"
    verified = good(client.post(api + "/test", json={}))["verified_at"]
    bound = good(client.post(api + "/binding", json={}))["spec"]
    tpl = "/api/templates/" + good(client.post("/api/templates", json={}))["id"]
    draft = {"kind":"live_endpoint","title":"原始订单","slots":[{"id":"snapshot","label":"原件","kind":"capture",
             "description":"保存原始订单","handler":"local.read","connector_tool":"erp.read","expected_files":["snapshot.json"]}],
             "routes":[{"id":"full","steps":["snapshot"]}],"goals":{"full":"交付订单"},"forged_handlers":{"local.read":bound}}
    good(client.put(tpl + "/draft", json={"draft":draft}))
    audit = good(client.post(tpl + "/verify"))
    assert audit["prod_issues"] and not audit["prod_ready"]
    assert audit["runtime_readiness"][0]["count"] == 1 and "fixture-secret" not in str(audit["runtime_readiness"])
    good(client.post(tpl + "/publish", json={"confirmed":True}))
    work = client.app.state.work
    before = len(calls)
    oid = work.open("worker", "live_endpoint", "采购订单", {"goal":"full"}, approved_goal="full")["order_id"]

    def counts():
        item = next(t for t in good(client.get("/api/templates"))["templates"] if t["kind"] == "live_endpoint")
        return item["active_count"], item["archived_count"]

    def opening():
        return client.app.state.harness.sessions.workbench.opening_details(
            "worker", "live_endpoint", "采购订单", {"goal": "full"})["runtime_readiness"]

    assert opening()[0]["code"] == "prod_address"
    assert counts() == (1, 0)
    args = ("worker","live_endpoint",oid,"snapshot")
    with pytest.raises(Conflict, match="生产地址"):
        work.capture(*args)
    assert len(calls) == before
    updated = good(client.put(root, json={"base_url_prod":base+"/newprod","description":"生产系统"}))
    assert updated["capabilities"][0]["verified_at"] == verified
    capture = adopt(work, args[0], work.capture(*args))
    row = capture["steps"][0]
    assert row["provenance"] == "system_issued" and row["files"] and row["receipts"][0]["raw_body"] == []
    assert capture["external_write_count"] == 0 and not capture["external_attempted"]
    assert not opening()
    assert counts() == (0, 1)
    assert calls[-1][0] == "/newprod/zero" and good(client.post(tpl + "/verify"))["prod_ready"]
    def warnings():
        return [next(t["connector_unverified"] for t in good(client.get(path))["templates"]
                     if t["kind"] == "live_endpoint") for path in ("/api/templates", "/api/work/templates")]

    assert warnings() == [False, False]
    good(client.put(root, json={"base_url_test": base + "/another-test"}))
    assert warnings() == [True, True]
    assert work.read(*args[:3])["goal_met"]
    good(client.post(api + "/test", json={}))
    assert warnings() == [False, False]
    good(client.put(root, json={"base_url_prod": base + "/moved-prod"}))
    assert warnings() == [True, True]
    cap["spec"]["endpoint"] = "plain"
    good(client.post(root + "/capabilities", json=cap))
    bad = client.post(api + "/test", json={})
    assert good(bad)["result"] == "not json"
    assert bad.json()["request_preview"][0]["status_code"] == 200
    cap.update(name="async", kind="action", spec={"endpoint":"queue","sync_receipt":False,
               "test":{"reconcile":base+"/test/poll"},"prod":{"reconcile":base+"/newprod/poll"}})
    good(client.post(root+"/capabilities", json=cap))
    trial = good(client.post(root+"/capabilities/async/test", json={}))
    assert [r["status_code"] for r in trial["request_preview"]] == [202]
    assert trial["http_status"] == 202 and trial["result"]["receipt"] == {"status": "pending"}


def test_contract_check_and_trial_use_the_chosen_upstream_capability(external, tmp_path):
    from pulla.templates.board import operate

    base, calls = external
    client = client_at(tmp_path)
    root = system(client, base)
    good(client.post(root + "/capabilities", json=payment()))
    tid = good(client.post("/api/templates", json={}))["id"]
    templates = client.app.state.templates
    body = {"kind": "sourcing", "title": "两份原件", "slots": [
        {"id": "src", "kind": "capture", "label": "核对", "description": "读取两份原件",
         "expected_files": ["res.json"], "capabilities": [{"handler": "erp"}, {"handler": "srm"}]},
        {"id": "pay", "kind": "action", "label": "支付", "description": "提交付款",
         "expected_files": ["invoice.pdf", "details.xlsx"]}],
        "routes": [{"id": "full", "label": "支付", "steps": ["src", "pay"]}], "goals": {"full": "交付"}}
    good(client.put(f"/api/templates/{tid}/draft", json={"draft": body}))
    bindings = {"supplier": {"from": "slot_data", "slot": "src", "key": "vendor.id"},
                "proof": {"from": "slot_files", "slot": "src", "filename": "res.json"}}

    def bind():
        return operate(templates, "admin", tid, "BindConnectorCapability", {
            "draft_no": templates.get("admin", tid)["draft"]["draft_no"], "step": "pay",
            "library_name": "erp.pay", "input_bindings": bindings, "replace": True,
        })

    bind()
    warnings = operate(templates, "admin", tid, "RunTemplateContractCheck", {})["warnings"]
    assert {w["code"] for w in warnings if "handler" in w["message"]} == {"binding:pay:proof", "binding:pay:supplier"}
    for rule in bindings.values():
        rule["handler"] = "erp"
    saved = bind()
    assert not saved["warnings"]
    node = saved["draft"]["body"]["slots"][1]
    assert node["expected_files"] == ["invoice.pdf", "details.xlsx"] and node["input_bindings"] == bindings
    trial = {"proposal": {"amount": 1, "approved": True},
             "slot_files": {"src": {"res.json": "other", "proof-res.json": "original"}},
             "slots": {"src": {"receipt_ids": ["a", "b"], "files": [
                 {"filename": "res.json", "handler": "srm"},
                 {"filename": "proof-res.json", "original_filename": "res.json", "handler": "erp"}]}},
             "receipts": {"src": [{"receipt_id": "a", "handler": "erp", "raw_body": {"vendor": {"id": "SUP"}}},
                                  {"receipt_id": "b", "handler": "srm", "raw_body": {"vendor": {"id": "other"}}}]}}
    good(client.post(f"/api/templates/{tid}/handlers/{node['handler']}/test", json=trial))
    assert calls[-1][0] == "/test/payments/SUP"
    assert calls[-1][1]["file"]["content"] == "original"
    assert calls[-1][1]["file"]["filename"] == "res.json"


def test_multi_source_board_edits_keep_route_membership_and_exact_capabilities(external, tmp_path):
    from pulla.templates.board import operate
    from pulla.templates.rehearsal import rehearsal_pack

    base, _ = external
    client = client_at(tmp_path)
    erp = system(client, base)
    crm = good(client.post("/api/connectors", json={"slug": "crm", "name": "客户系统",
               "allowed_hosts": ["localhost"], "base_url_test": base + "/test", "base_url_prod": base + "/prod"}))
    for root, title in ((erp, "查采购回执"), ("/api/connectors/" + crm["id"], "查客户回执")):
        good(client.post(root + "/capabilities", json={"name": "query_receipt", "title": title,
             "kind": "capture", "driver": "http_declarative", "spec": {"endpoint": "lookup"}}))
    templates = client.app.state.templates
    tid = templates.create("admin")["id"]
    body = {"kind": "receipts", "title": "读取回执", "slots": [
        {"id": key, "kind": "delivery", "label": key, "description": "交付", "expected_files": ["any_file"]}
        for key in ("first", "lookup")],
        "goals": {"a": "只读", "b": "核对"}, "routes": [
            {"id": "a", "label": "只读", "steps": ["first"]}, {"id": "b", "label": "核对", "steps": ["lookup"]}]}
    templates.save_draft("admin", tid, body)

    def run(action, **args):
        draft = templates.get("admin", tid)["draft"]
        return operate(templates, "admin", tid, action, {"draft_no": draft["draft_no"], **args})

    renamed = run("UpsertLamp", lamp={"id": "lookup", "label": "回执原件"})
    assert [r["steps"] for r in renamed["draft"]["body"]["routes"]] == [["first"], ["lookup"]]
    bad = run("UpdateBoardMeta", meta={"select": [{"when": {"x": 1}, "outcome": "b"}]})
    message = next(item["message"] for item in bad["issues"] if item["code"] == "select")
    assert '{"when": {"equals": ["开单字段名", "值"]}, "route": "路线ID"}' in message
    invalid = run("UpdateBoardMeta", meta={"select": [{"when": {"开通范围": "完整上线"}, "route": "a"}]})
    assert not invalid["ready"] and any("开通范围" in i["message"] for i in invalid["issues"])
    run("UpdateBoardMeta", meta={"select": []})
    names = ["erp.query_receipt", "crm.query_receipt"]
    for name in names:
        saved = run("BindConnectorCapability", step="lookup", library_name=name)
    draft = saved["draft"]["body"]
    caps = draft["slots"][1]["capabilities"]
    handlers = {c["handler"] for c in caps}
    assert [c["connector_tool"] for c in caps] == names and len(handlers) == 2
    assert handlers == set(draft["forged_handlers"]) == set(rehearsal_pack(draft, "b").step_captures["lookup"])
    issues = {i["handler"]: i for i in saved["audit"]["issues"] if i["code"] == "test"}
    for cap, system_name in zip(caps, ["采购系统", "客户系统"]):
        issue = issues[cap["handler"]]
        assert issue["reference"] == cap["connector_tool"] and issue["system"] == system_name
        assert issue["capability_title"] == cap["title"]
    with pytest.raises(ValueError) as exc:
        run("UnbindConnectorCapability", step="lookup", connector_tool="query_receipt")
    assert all(key in str(exc.value) for key in [*names, *handlers])
    assert templates.get("admin", tid)["draft"]["draft_no"] == saved["draft"]["draft_no"]
    replaced = run("BindConnectorCapability", step="lookup", library_name=names[1], replace=True)
    assert len(replaced["draft"]["body"]["forged_handlers"]) == 1
    run("BindConnectorCapability", step="lookup", library_name=names[0])
    removed = run("RemoveLamp", step="lookup")
    assert not removed["draft"]["body"].get("forged_handlers")
    assert not any(i["code"] == "test" for i in removed["issues"])
