"""The directory is configuration. Only a test or an authorized work-order stage calls a system."""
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
    assert result["receipt"]["received"] == body
    assert [c[0] for c in calls] == [
        "/test/v1/statements/ST-1127", "/test/v1/claims", "/test/v1/receipts/" + result["request_id"],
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
    assert res["result"]["echo"]["arguments"] == {"limit": 0, "category": "supplier"}
    assert res["result"]["auth"] == "[已隐藏]" and calls[-1][2] == "fixture-secret-test"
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
    work.submit_action(*args, "pay", token=check["token"], user_confirmed=True)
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
    assert res["result"] == {"reply": {"echo": {"entries": [1, 2]}, "auth": "[已隐藏]", "endpoint": "/test/lookup",
                                       "session": "session=[已隐藏]", "signed": True},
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
    assert work.capture(*args, "proof", {"entries": []})["goal_met"]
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
    assert "fixture-secret" not in str(actual) and "sample-pass" not in str(actual)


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
    cap = {"name": "lookup", "title": "采购回执", "kind": "capture", "driver": "http_declarative",
           "default_output_file": "receipt.json", "param_schema": [field("number", "采购单", "string")],
           "spec": {"method": "GET", "endpoint": "/lookup/${number}?token=${cred.token}"}}
    good(it.post(root + "/capabilities", json=cap))
    api = root + "/capabilities/lookup"
    trial = good(it.post(api + "/test", json={"parameters": {"number": "PO-20"}}))
    preview, = trial["request_preview"]
    assert preview["method"] == "GET" and "/test/lookup/PO-20?" in preview["url"]
    assert preview["params"]["token"] == "[已隐藏]" and "fixture-secret" not in str(trial)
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
    from pulla.templates.board import operate
    tid = target.split("/")[-1]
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

def test_live_production_address_and_async_trial(external, tmp_path, backend):
    base, calls = external
    client = client_at(tmp_path / "app")
    root = system(client, base)
    good(client.put(root, json={"base_url_prod": ""}))
    cap = {"name": "read", "title": "读取订单", "kind": "capture", "driver": "http_declarative",
           "default_output_file": "snapshot.json", "spec": {"endpoint": "lookup"}}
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
    good(client.post(tpl + "/publish", json={"confirmed":True}))
    work = client.app.state.work
    before = len(calls)
    oid = work.open("worker", "live_endpoint", "采购订单", {"goal":"full"}, approved_goal="full")["order_id"]
    args = ("worker","live_endpoint",oid,"snapshot")
    with pytest.raises(Conflict, match="生产地址"):
        work.capture(*args)
    assert len(calls) == before
    updated = good(client.put(root, json={"base_url_prod":base+"/newprod","description":"生产系统"}))
    assert updated["capabilities"][0]["verified_at"] == verified
    work.capture(*args)
    assert calls[-1][0] == "/newprod/lookup" and good(client.post(tpl + "/verify"))["prod_ready"]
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
    assert bad.status_code == 400 and "JSON" in bad.json()["error"]
    assert bad.json()["request_preview"][0]["status_code"] == 200
    cap.update(name="async", kind="action", spec={"endpoint":"queue","sync_receipt":False,
               "test":{"reconcile":base+"/test/poll"},"prod":{"reconcile":base+"/newprod/poll"}})
    good(client.post(root+"/capabilities", json=cap))
    trial = good(client.post(root+"/capabilities/async/test", json={}))
    assert [r["status_code"] for r in trial["request_preview"]] == [202,200]
    assert trial["result"]["receipt"]["received"] == {"amount":23}
