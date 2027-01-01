"""Acceptance tests for scoped connector authoring, transport and real receipts."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from connector_endpoint import external as external
from starlette.testclient import TestClient

from pulla.browser.runtime import FakeBrowser
from pulla.harness.bindings import chat_request
from pulla.harness.work_tools import CONNECTOR_TOOLS
from pulla.server.app import create_app
from pulla.templates.access import Forbidden
from pulla.work.errors import Conflict

ROOT = "/api/connectors"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples/connectors/session-auth-demo.connector.json"


def good(reply):
    assert reply.is_success, reply.text
    return reply.json()


@pytest.fixture
def site(tmp_path, backend):
    app = create_app(tmp_path, include_issue_triage=False, environ={})
    h = app.state.harness
    h.accounts.setup_first_admin("chief", "fixture-password")
    roles = {"connector": ["connector_admin"], "designer": ["template_admin"], "both": ["connector_admin", "template_admin"],
             "employee": []}
    for actor, grants in roles.items():
        h.accounts.set_password(actor, "fixture-password")
        h.accounts.update_member(actor, {"roles": grants})
    clients = {actor: TestClient(app, headers={"Authorization": "Bearer " + h.accounts.issue(actor)})
               for actor in [*roles, "chief"]}
    return h, clients


def mounted(h, actor, sid, *, browser=None, **kwargs):
    turn = chat_request(session_id=sid, actor=actor, text="接入测试", workspace=h.sessions.workspace(actor, sid),
                        skills=h.sessions.skills, frozen_mcp={}, mcp_service=h.mcp, session_store=h.sessions.store,
                        board=h.sessions.workbench, work_service=h.sessions.work, browser=browser or FakeBrowser(), **kwargs)
    return {tool.name: tool.handler for tool in turn.tools}


def test_connector_studio_preserves_system_and_history(site):
    h, clients = site
    c = clients["connector"]
    studio = ROOT + "/studio"
    first = good(c.post(studio, json={}))["id"]
    tools = mounted(h, "connector", first, connector_studio=True)
    h.sessions.store.append("connector", first, "user", {"text": "核对销售出库单"})
    a = tools["UpsertEnterpriseConnector"]({"slug": "sales", "name": "销售系统"})
    assert good(c.get(studio + "/" + first))["connector_id"] == a["id"]

    # Working with another system must not move this conversation or its files.
    b = tools["UpsertEnterpriseConnector"]({"slug": "finance", "name": "财务系统"})
    assert tools["ListEnterpriseConnectors"]({"slug": "finance"})["id"] == b["id"]
    assert good(c.get(studio + "/" + first))["connector_id"] == a["id"]
    for target in (b["id"], ""):
        assert c.patch(studio + "/" + first, json={"connector": target}).status_code == 409

    second = good(c.post(studio, json={"connector": a["id"]}))
    assert second["id"] != first and second["messages"] == []
    assert second["connector_id"] == a["id"]
    assert second["workspace"] != h.sessions.store.get("connector", first)["workspace"]
    h.sessions.store.append("connector", second["id"], "user", {"text": "查退货单"})
    third = good(c.post(studio, json={}))["id"]
    assert good(c.patch(studio + "/" + third, json={"connector": b["id"]}))["connector_id"] == b["id"]
    draft = good(c.post(studio, json={}))["id"]
    good(c.post(f"/api/sessions/{draft}/files", files={"file": ("guide.txt", b"example", "text/plain")}))
    rows = good(c.get(studio))["sessions"]
    files_only = next(r for r in rows if r["id"] == draft)
    assert files_only["has_uploads"] and not files_only["has_user_messages"]
    assert [(r["id"], r["first_message"]) for r in rows if r["connector_id"] == a["id"]] == [
        (second["id"], "查退货单"), (first, "核对销售出库单")
    ]
    assert not next(r for r in rows if r["id"] == third)["has_user_messages"]
    assert good(clients["chief"].get(studio))["sessions"] == []


def test_authoring_roles_sessions_and_binding(site, external, backend):
    h, clients = site
    base, observed = external
    c = clients["connector"]
    sid = good(c.post(ROOT + "/studio", json={}))["id"]
    assert sid not in str(good(c.get("/api/sessions")))
    studio_list = good(c.get(ROOT + "/studio"))["sessions"]
    assert studio_list[0]["id"] == sid and studio_list[0]["has_user_messages"] is False
    for actor in ("employee", "designer"):
        for route in ("/studio", "/studio/" + sid, "/sources"):
            assert clients[actor].get(ROOT + route).status_code == 403
        assert clients[actor].post(ROOT + "/studio", json={}).status_code == 403
        everyday = h.sessions.create(actor)["id"]
        assert not set(mounted(h, actor, everyday)) & CONNECTOR_TOOLS.keys()
    assert clients["chief"].get(ROOT + "/studio/" + sid).status_code == 404
    for actor in ("chief", "connector"):
        own = sid if actor == "connector" else good(clients[actor].post(ROOT + "/studio", json={}))["id"]
        expected = CONNECTOR_TOOLS.keys() - {"BindConnectorCapability"} | {"CheckCredentialSlot", "RequestCredentialSlot"}
        actual = set(mounted(h, actor, own, connector_studio=True))
        assert expected <= actual
        assert actual - expected <= {"SearchWeb", "FetchWeb", "ReadConnectorMaterial"}
    # New studio sessions enable builder_sandbox by default so engineering files/browser work out of the box.
    assert good(c.get(ROOT + "/studio/" + sid))["builder_sandbox"] is True
    tools = mounted(h, "connector", sid, connector_studio=True)
    assert {"Browser", "BrowserExecute"} <= mounted(h, "connector", sid, connector_studio=True, builder_sandbox=True).keys()
    system = tools["UpsertEnterpriseConnector"]({"slug": "demo", "name": "Reference system", "base_url_test": base,
                                                 "credential_fields": ["token"]})
    assert system["allowed_hosts"] == ["localhost"]
    card = tools["RequestCredentialSlot"]({"connector_slug": "demo", "environment": "test"})
    assert "token" in str(card) and not tools["CheckCredentialSlot"]({"connector_slug": "demo"})["configured"]
    secret = "test-material-395"
    good(c.put("/api/work/credentials/test/demo", json={"token": secret}))
    assert tools["CheckCredentialSlot"]({"connector_slug": "demo"})["configured"]
    source = tools["RegisterConnectorMcpSource"]({"name": "dedicated", "transport": "http", "url": base + "/source",
            "connector_slug": "demo", "headers": {"X-Application": "registered-app"},
            "auth_schema": [{"key": "token", "header": "X-Token"}]})
    assert source["tools"][0]["name"] == "inspect" and source["tools"][0]["readonly"]
    assert not h.mcp.store.list_enterprise() and "dedicated" in str(good(c.get(ROOT + "/sources")))
    cap = {"connector_slug": "demo", "name": "lookup", "title": "Lookup", "kind": "capture", "driver": "mcp_sealed",
           "param_schema": [{"name": "record", "type": "string", "label": "Record", "required": True}],
           "default_output_file": "record.json", "spec": {"service": "dedicated", "capture": "inspect"}}
    tools["SaveConnectorCapability"](cap)
    result = tools["TestConnectorCapability"]({"connector_slug": "demo", "name": "lookup", "parameters": {"record": "one"}})
    assert result["verified_at"] and result["result"]["structuredContent"]["auth"] == secret
    assert observed[-1][1]["params"]["arguments"]["record"] == "one" and observed[-1][2] == secret
    count = len(observed)
    trial = tools["ReadConnectorTrial"]({"connector_slug": "demo", "name": "lookup"})
    assert trial["parameters"] == {"record": "one"} and "structuredContent" in trial["result"]
    assert secret not in str(trial)
    path = ROOT + "/" + system["id"] + "/capabilities/lookup/test"
    assert good(c.get(path)) == trial
    assert clients["chief"].get(path).status_code == 404
    assert len(observed) == count
    # The next turn receives the selected system only, and can recover trial inputs without another call.
    followup = mounted(h, "connector", sid, connector_studio=True, connector_id=system["id"])
    assert followup["ReadConnectorTrial"]({"connector_slug": "demo", "name": "lookup"}) == trial
    assert good(c.get(ROOT + "/studio/" + sid))["connector_id"] == system["id"]
    assert secret not in str(tools["ListEnterpriseConnectors"]({"slug": "demo"}))
    for spec in (
        {"headers": {"X-Label": secret}},
        {"headers": {"Authorization": "Bearer literal-token-123"}},
        {"headers": {"Cookie": "sid=raw-session-cookie"}},
        {"source": f"def capture(payload, ctx):\n    return {{'leak': '{secret}'}}"},
        {"source": "def capture(payload, ctx):\n    return {'auth': 'Bearer literal-token-123'}"},
    ):
        with pytest.raises(ValueError, match="明文"):
            tools["SaveConnectorCapability"]({**cap, "spec": spec})
    # Non-secret parsing logic mentioning key names like cookie/token must NOT be falsely rejected.
    tools["SaveConnectorCapability"]({
        **cap, "name": "parse_check", "driver": "python_isolated",
        "spec": {"source": "def capture(payload, ctx):\n    meta = {'cookie': 'kdservice-sessionid'}\n    token = 'none'\n    return {'meta': meta, 'token': token}"},
    })
    for actor in ("designer", "both"):
        t = good(clients[actor].post("/api/templates", json={}))
        tid = t["id"]
        builder = h.sessions.builder_session(actor, tid)
        design = mounted(h, actor, builder, builder_id=tid)
        if actor == "designer":
            assert not design.keys() & CONNECTOR_TOOLS.keys()
            continue
        assert CONNECTOR_TOOLS.keys() <= design.keys()
        draft = {"title": "Records", "kind": "records",
                 "slots": [{"id": "record", "kind": "delivery", "label": "Record", "description": "Deliver the record"}],
                 "routes": [{"id": "done", "steps": ["record"]}], "goals": {"done": "Done"}}
        saved = good(clients[actor].put("/api/templates/" + tid + "/draft", json={"draft": draft}))
        args = {"connector_slug": "demo", "capability_name": "lookup", "step": "record",
                "input_bindings": {"record": {"from": "const", "value": "one"}}, "draft_no": saved["draft"]["draft_no"]}
        design["BindConnectorCapability"](args)
        slot = good(clients[actor].get("/api/templates/" + tid))["draft"]["body"]["slots"][0]
        assert slot["kind"] == "capture" and slot["connector_tool"] == "demo.lookup" and slot["input_bindings"] == args["input_bindings"]
        with pytest.raises(Conflict):
            design["BindConnectorCapability"](args)
    h.accounts.update_member("connector", {"roles": []})
    assert c.get("/api/sessions/" + sid).status_code == 403
    with pytest.raises(Forbidden):
        tools["ListEnterpriseConnectors"]({})


def test_connector_studio_p0_p1_mcp_inspect_prefix_probe_batch_and_pool(site, external):
    h, clients = site
    base, observed = external
    chief = clients["chief"]
    sid = good(chief.post(ROOT + "/studio", json={}))["id"]
    turn = chat_request(
        session_id=sid,
        actor="chief",
        text="帮我接入这个系统",
        workspace=h.sessions.workspace("chief", sid),
        skills=h.sessions.skills,
        frozen_mcp={},
        mcp_service=h.mcp,
        session_store=h.sessions.store,
        board=h.sessions.workbench,
        work_service=h.sessions.work,
        browser=FakeBrowser(),
        connector_studio=True,
    )
    assert "<connector_context>" in turn.system_prompt
    tools = {t.name: t.handler for t in turn.tools}
    system = tools["UpsertEnterpriseConnector"]({
        "slug": "srm",
        "name": "SRM 供应商协同",
        "base_url_test": base,
        "credential_fields": ["access_token"],
    })
    cid = system["id"]
    raw_token = "tok-p0p1-987654"
    # Save bare token without Bearer prefix; auth_schema prefix='Bearer ' must auto-prepend idempotently.
    good(chief.put("/api/work/credentials/test/srm", json={"access_token": raw_token}))

    # Register connector MCP source with prefix='Bearer ' and verify compact output (no bloated input_schema).
    summary = tools["RegisterConnectorMcpSource"]({
        "name": "srm-mcp",
        "transport": "http",
        "url": base + "/source",
        "connector_slug": "srm",
        "headers": {"X-Application": "registered-app"},
        "auth_schema": [{"key": "access_token", "header": "X-Token", "prefix": "Bearer "}],
    })
    assert summary["tool_count"] >= 1 and summary["readonly_count"] >= 1
    assert "input_schema" not in summary["tools"][0]
    assert observed[-1][2] == f"Bearer {raw_token}"

    # If user pastes 'Bearer <token>', prefix must NOT double-prepend 'Bearer Bearer ...'.
    good(chief.put("/api/work/credentials/test/srm", json={"access_token": f"Bearer {raw_token}"}))
    tools["RegisterConnectorMcpSource"]({"name": "srm-mcp", "sync": True})
    assert observed[-1][2] == f"Bearer {raw_token}"

    # InspectConnectorMcpSource returns full input_schema for a single tool and helpful error for missing tool.
    inspected = tools["InspectConnectorMcpSource"]({"name": "srm-mcp", "tool_name": "inspect"})
    assert inspected["tool"]["name"] == "inspect" and "input_schema" in inspected["tool"]
    with pytest.raises(Exception, match="找不到工具"):
        tools["InspectConnectorMcpSource"]({"name": "srm-mcp", "tool_name": "__probe__"})

    # Toggle write_tools -> capture validation gives precise readonly guidance; toggle readonly_tools back -> passes.
    marked_write = tools["RegisterConnectorMcpSource"]({"name": "srm-mcp", "write_tools": ["inspect"], "sync": False})
    assert marked_write["tools"][0]["readonly"] is False
    tools["SaveConnectorCapability"]({
        "connector_slug": "srm",
        "name": "bad_probe",
        "title": "Bad",
        "kind": "capture",
        "driver": "mcp_sealed",
        "default_output_file": "out.json",
        "spec": {"service": "srm-mcp", "capture": "__nonexistent__"},
    })
    miss_res = tools["TestConnectorCapability"]({"connector_slug": "srm", "name": "bad_probe", "parameters": {}})
    assert miss_res["ok"] is False and "找不到工具「__nonexistent__」" in miss_res["error"]

    tools["SaveConnectorCapability"]({
        "connector_slug": "srm",
        "name": "ro_check",
        "title": "RO",
        "kind": "capture",
        "driver": "mcp_sealed",
        "default_output_file": "out.json",
        "spec": {"service": "srm-mcp", "capture": "inspect"},
    })
    ro_err = tools["TestConnectorCapability"]({"connector_slug": "srm", "name": "ro_check", "parameters": {"record": "1"}})
    assert ro_err["ok"] is False and "readonly_tools" in ro_err["error"]
    attempt = tools["ReadConnectorTrial"]({"connector_slug": "srm", "name": "ro_check"})
    assert attempt["parameters"] == {"record": "1"} and not attempt["passed"]
    assert "readonly_tools" in attempt["message"]
    assert attempt["transport_status"] == "not_dispatched" and not attempt["request_preview"]

    marked_ro = tools["RegisterConnectorMcpSource"]({"name": "srm-mcp", "readonly_tools": ["inspect"], "sync": False})
    assert marked_ro["tools"][0]["readonly"] is True

    # ProbeConnector runs ephemeral test-env MCP probe without adding a capability to sealed_library.
    before_caps = len(good(chief.get(f"{ROOT}/{cid}"))["capabilities"])
    probed = tools["ProbeConnector"]({
        "connector_slug": "srm",
        "mode": "mcp",
        "service": "srm-mcp",
        "tool": "inspect",
        "arguments": {"record": "a" * 13000 + "ephemeral-1"},
    })
    assert probed["result"]["structuredContent"]["arguments"]["record"] == "a" * 13000 + "ephemeral-1"
    assert probed["ok"] is True and probed["ephemeral"] is True and raw_token in str(probed["result"])
    assert len(good(chief.get(f"{ROOT}/{cid}"))["capabilities"]) == before_caps

    # BatchSaveConnectorCapabilities saves multiple capabilities in one call.
    batch = tools["BatchSaveConnectorCapabilities"]({
        "connector_slug": "srm",
        "capabilities": [
            {
                "name": "cap_one",
                "title": "Cap One",
                "kind": "capture",
                "driver": "mcp_sealed",
                "default_output_file": "one.json",
                "param_schema": [{"name": "record", "type": "string", "label": "Record", "required": True}],
                "spec": {"service": "srm-mcp", "capture": "inspect"},
            },
            {
                "name": "cap_two",
                "title": "Cap Two",
                "kind": "capture",
                "driver": "mcp_sealed",
                "default_output_file": "two.json",
                "spec": {"service": "srm-mcp", "capture": "inspect"},
            },
        ],
        "test_readonly": False,
    })
    assert batch["ok"] is True and batch["saved_count"] == 2 and batch["failed_count"] == 0

    # Publish connector MCP source to Enterprise MCP Pool for everyday chat use.
    published = good(chief.post(f"{ROOT}/sources/srm-mcp/publish-pool", json={}))
    assert published["name"] == "srm-mcp-chat" and published["status"] == "published"
    assert any(item["name"] == "srm-mcp-chat" for item in h.mcp.store.list_enterprise())

    # Template Builder Assistant (both pure template_admin and combined admin) can inspect ALL
    # published enterprise skills, enterprise MCP services/tools, and enterprise connectors (no secrets).
    h.skills.publish(
        "chief",
        name="srm-audit-guide",
        title="SRM 审查规范",
        description="核对供应商准入与报价一致性",
        body="# SRM 审查规范\n\n核对三单一致。",
    )
    for actor in ("designer", "both"):
        tpl = good(clients[actor].post("/api/templates", json={}))
        tid = tpl["id"]
        bsid = h.sessions.builder_session(actor, tid)
        req = chat_request(
            session_id=bsid,
            actor=actor,
            text="帮我设计一个供应商准入工单模板",
            workspace=h.sessions.workspace(actor, bsid),
            skills=h.sessions.skills,
            frozen_mcp={},
            mcp_service=h.mcp,
            session_store=h.sessions.store,
            board=h.sessions.workbench,
            work_service=h.sessions.work,
            browser=FakeBrowser(),
            builder_id=tid,
        )
        # Enterprise catalogues are available on demand, not copied into each turn.
        assert "srm-audit-guide" not in req.system_prompt
        assert "srm-mcp-chat" not in req.system_prompt
        assert "srm.cap_one" not in req.system_prompt
        assert raw_token not in req.system_prompt
        btools = {t.name: t.handler for t in req.tools}
        # 1. Enterprise Skills visible even without personal installation
        sk_list = btools["ListSkills"]({})
        assert any(s["name"] == "srm-audit-guide" and s["source"] == "enterprise" for s in sk_list["skills"])
        sk_body = btools["ReadSkill"]({"name": "srm-audit-guide"})
        assert "核对三单一致" in sk_body["body"]
        # 2. Enterprise MCP catalog visible (and connector_only source visible for connector_admin)
        mcp_cat = btools["ListEnterpriseMcpCatalog"]({})
        svc_names = {s["name"] for s in mcp_cat["services"]}
        assert "srm-mcp-chat" in svc_names
        if actor == "both":
            assert "srm-mcp" in svc_names
        else:
            assert "srm-mcp" not in svc_names
        mcp_detail = btools["ListEnterpriseMcpCatalog"]({"service": "srm-mcp-chat"})
        assert any(t["name"] == "inspect" for t in mcp_detail["tools"])
        # 3. Enterprise Connector directory visible read-only with zero secret leakage
        conn_dir = btools["ListConnectorDirectory"]({})
        assert any(item["slug"] == "srm" and item["capability_count"] >= 2 for item in conn_dir["connectors"])
        conn_detail = btools["ListConnectorDirectory"]({"slug": "srm"})
        assert any(cap["name"] == "srm.cap_one" for cap in conn_detail["capabilities"])
        assert raw_token not in str(conn_dir) and raw_token not in str(conn_detail)


def test_private_source_migration_preserves_catalogues_and_subscriptions(site):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pulla.mcp.store import McpStore, SERVICE_COLUMNS
    from pulla.work.errors import Missing

    h, _ = site
    store = h.mcp.store
    pool = {"name": "personal-visible", "title": "Daily", "transport": "http"}
    store.upsert_enterprise("chief", pool)
    store.put_subscription("employee", pool["name"])
    legacy = {"name": "sealed-old", "title": "Private", "transport": "http", "config": {"url": "https://example.test/mcp"}}
    original = store.upsert_enterprise("chief", legacy, connector_only=True)
    # Recreate the v0.2.1 representation with real rows and their original timestamps.
    with store.tx() as db:
        db.execute(f"""INSERT INTO enterprise_mcp ({SERVICE_COLUMNS},connector_only)
                       SELECT {SERVICE_COLUMNS},1 FROM connector_mcp_source""")
        db.execute("DROP TABLE connector_mcp_source")
        db.execute("DELETE FROM schema_migrations WHERE module=? AND version=3", (McpStore.__module__,))
    upgraded = McpStore(store.path)
    assert upgraded.get_connector_source("sealed-old") == original
    with upgraded.tx(False) as db:
        assert not db.execute("SELECT 1 FROM enterprise_mcp WHERE name='sealed-old'").fetchone()
    assert [e["name"] for e in upgraded.list_enterprise()] == [pool["name"]]
    assert upgraded.get_subscription("employee", pool["name"])["enabled"]
    with pytest.raises(Missing):
        upgraded.get_connector_source(pool["name"])
    with pytest.raises(Missing):
        upgraded.get_enterprise("sealed-old")
    # Legacy work snapshots carry bare names, so a concurrent claim must not redirect them.
    start = Barrier(2)
    def register(private):
        start.wait(timeout=5)
        try:
            upgraded.upsert_enterprise("chief", {**pool, "name": "simultaneous"}, connector_only=private)
        except Conflict:
            return False
        return True
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(register, [False, True])) == [False, True]
    with upgraded.tx(False) as db:
        assert sum(db.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE name='simultaneous'").fetchone()["n"]
                   for table in ("enterprise_mcp", "connector_mcp_source")) == 1
    upgraded.delete_connector_source("sealed-old")
    with pytest.raises(Missing):
        upgraded.get_enterprise("sealed-old", include_connector_sources=True)
    assert upgraded.get_enterprise(pool["name"])["title"] == "Daily"


def test_common_cookie_debug_and_pack(site, external, backend, monkeypatch):
    _, clients = site
    c = clients["chief"]
    base, _ = external
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    bundle = json.loads(EXAMPLE.read_text())
    bundle["connector"].update(base_url_test=base + "/test", base_url_prod=base + "/prod", allowed_hosts=["localhost"])
    route = ROOT + "/" + good(c.post(ROOT + "/import", json={"pack": bundle, "confirm": True}))["id"]
    slug = bundle["connector"]["slug"]
    secret = "fixture-login-token"
    good(c.put("/api/work/credentials/test/" + slug, json={"token": secret}))
    def trial(name):
        return c.post(route + "/capabilities/" + name + "/test", json={"parameters": {"record": "x"}})
    assert not trial("lookup").is_success
    good(c.put(route, json={"skip_tls_verify": True}))
    for name in ("lookup", "summary"):
        ok = good(trial(name))
        assert ok["verified_at"] and "登录成功" in ok["debug_logs"]
        requests = ok["request_preview"]
        assert [p["status_code"] for p in requests] == [200, 200]
        assert all(p["latency_ms"] >= 0 for p in requests)
        assert secret not in str(ok) and "transient-session" not in str(ok)
        assert ok["result"]["has_session"] is True
    exported = good(c.get(route + "/export"))
    assert exported["connector"]["common_source"] == bundle["connector"]["common_source"]
    assert exported["connector"]["skip_tls_verify"] and secret not in str(exported)
    cap = bundle["capabilities"][0]
    exchange = ("def capture(payload, ctx):\n"
                "    ticket = ctx.http('POST', '/exchange')['data']['access_token']\n"
                "    print('exchange', ticket)\n"
                "    return ctx.http('GET', '/account', headers={'Authorization': 'Bearer ' + ticket})['data']")
    good(c.post(route + "/capabilities", json={**cap, "spec": {"source": exchange}}))
    renewed = good(trial("lookup"))
    assert renewed["result"] == {"authenticated": True}
    assert "exchange" in renewed["debug_logs"] and "short-lived-fixture-credential" not in str(renewed)
    code = ("from common import login\n"
            "def capture(payload, ctx):\n    login(ctx)\n    reply = ctx.http('GET', '/lookup')\n"
            "    print('row', reply['text'])\n    raise ValueError('bad sample ' + reply['text'])")
    good(c.post(route + "/capabilities", json={**cap, "spec": {"source": code}}))
    failure = trial("lookup")
    assert failure.status_code == 409
    detail = failure.json()
    assert "source" in detail["traceback"] and "line 6" in detail["traceback"] and "ValueError" in detail["traceback"]
    assert "row" in detail["debug_logs"] and secret not in str(detail) and "transient-session" not in str(detail)
    bad = c.post(route + "/capabilities", json={**cap, "spec": {"source": "def capture(payload, ctx):\n  )"}})
    assert bad.status_code == 400 and "SyntaxError" in bad.text and "2" in bad.text
    # Standard Python stdlib, .format(), and built-in exceptions work cleanly without an AST sandbox,
    # while host secrets remain scrubbed from child os.environ.
    monkeypatch.setenv("HOST_PRIVATE_TOKEN", "host-secret-must-not-leak")
    stdlib_code = (
        "import base64, hashlib, os, re, time, urllib.parse, uuid, xml.etree.ElementTree as ET\n"
        "def capture(payload, ctx):\n"
        "    try:\n"
        "        [][0]\n"
        "    except IndexError:\n"
        "        caught = True\n"
        "    root = ET.fromstring('<r>ok</r>')\n"
        "    return {\n"
        "        'fmt': '{:.2f}'.format(12.3),\n"
        "        'b64': base64.b64encode(b'hi').decode(),\n"
        "        'sha': hashlib.sha256(b'hi').hexdigest()[:8],\n"
        "        're': bool(re.match(r'^ok$', root.text)),\n"
        "        'qs': urllib.parse.urlencode({'a': 1}),\n"
        "        'has_time_uuid': time.time() > 0 and len(str(uuid.uuid4())) == 36,\n"
        "        'caught': caught,\n"
        "        'host_secret': os.environ.get('HOST_PRIVATE_TOKEN', ''),\n"
        "    }\n"
    )
    good(c.post(route + "/capabilities", json={**cap, "spec": {"source": stdlib_code}}))
    stdlib_res = good(trial("lookup"))["result"]
    assert stdlib_res["fmt"] == "12.30" and stdlib_res["b64"] == "aGk=" and stdlib_res["re"] is True
    assert stdlib_res["qs"] == "a=1" and stdlib_res["has_time_uuid"] is True and stdlib_res["caught"] is True
    assert stdlib_res["host_secret"] == ""
    good(c.put(route, json={"common_source": "def login(ctx):\n    print('updated')"}))
    assert not any(t["verified_at"] for t in good(c.get(route))["capabilities"])


def test_http_policy_limits_and_redirects(site):
    _, clients = site
    c = clients["chief"]
    received = []
    class API(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%s/unlisted" % self.server.server_port)
                self.end_headers()
                return
            content = json.dumps({"data": "X" * (int(self.path.strip("/")) * 1024 * 1024)}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass
    remote = ThreadingHTTPServer(("127.0.0.1", 0), API)
    thread = Thread(target=remote.serve_forever)
    thread.start()
    try:
        base = "http://localhost:%d" % remote.server_port
        config = {"slug": "local", "name": "Local", "base_url_test": base}
        assert c.post(ROOT, json=config).status_code == 400
        route = ROOT + "/" + good(c.post(ROOT, json={**config, "allow_insecure_http": True}))["id"]
        cap = {"name": "read", "kind": "capture", "driver": "http_declarative", "default_output_file": "batch.json"}
        def save(path, timeout):
            return c.post(route + "/capabilities", json={**cap, "spec": {"endpoint": path, "timeout_seconds": timeout}})
        def run():
            return c.post(route + "/capabilities/read/test", json={"parameters": {}})
        assert save("2", 4).status_code == save("2", 121).status_code == 400
        assert save(base.replace("localhost", "127.0.0.1") + "/0", 25).status_code == 400
        good(save("2", 120))
        assert len(good(run())["result"]["data"]) == 2 * 1024 * 1024
        good(save("17", 5))
        assert len(good(run())["result"]["data"]) == 17 * 1024 * 1024
        good(save("redirect", 25))
        assert good(run())["http_status"] == 302 and "/unlisted" not in received
    finally:
        remote.shutdown()
        remote.server_close()
        thread.join()


def test_legacy_sse_source_crud(site):
    from queue import Queue

    _, clients = site
    c = clients["connector"]
    messages = Queue()
    class Stream(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"event: endpoint\ndata: /messages\n\n")
            self.wfile.flush()
            while (reply := messages.get()) is not None:
                self.wfile.write(("event: message\ndata: " + json.dumps(reply) + "\n\n").encode())
                self.wfile.flush()

        def do_POST(self):
            assert self.path == "/messages"
            message = json.loads(self.rfile.read(int(self.headers["Content-length"])))
            if "id" in message:
                result = {"tools": [{"name": "read", "inputSchema": {"type": "object"}}]} if message["method"] == "tools/list" else {}
                messages.put({"jsonrpc": "2.0", "id": message["id"], "result": result})
            self.send_response(202)
            self.end_headers()

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stream)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        base = ROOT + "/sources"
        definition = {"name": "history", "transport": "sse", "url": "http://localhost:%d/stream" % server.server_port,
                      "allow_insecure_http": True, "sync": False}
        assert not good(c.post(base, json=definition))["tools"]
        synced = good(c.put(base + "/history", json={"sync": True}))
        assert [t["name"] for t in synced["tools"]] == ["read"]
        assert c.delete(base + "/history").status_code == 204
        assert not good(c.get(base))["sources"]
    finally:
        messages.put(None)
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.skipif(os.environ.get("PULLA_RUN_SEALED_TEST") != "1", reason="requires a Docker runner")
def test_stdio_source_runs_and_calls_in_dedicated_container(site):
    import tempfile
    from pulla.container.docker import manager_for

    h, clients = site
    c = clients["chief"]
    source = "stdio-sample"
    program = """import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    if msg['method'] == 'tools/list':
        result = {'tools': [{'name':'lookup','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}}]}
    elif msg['method'] == 'tools/call':
        result = {'structuredContent': {'order':'sample'}}
    else:
        result = {}
    print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':result}), flush=True)"""
    workspace = EXAMPLE.parents[2] / "var"
    workspace.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stdio-qa-", dir=workspace) as folder:
        h.mcp.hub.data_dir = folder
        h.mcp.hub.environ = {"PULLA_RUNTIME": "docker"}
        manager = manager_for(Path(folder) / "sealed-mcp")
        try:
            saved = good(c.post(ROOT + "/sources", json={"name": source, "transport": "stdio",
                           "command": "python3", "args": ["-u", "-c", program]}))
            assert saved["tools"][0]["name"] == "lookup" and not h.mcp.store.list_enterprise()
            system = good(c.post(ROOT, json={"slug":"warehouse", "name":"Warehouse"}))
            route = ROOT + "/" + system["id"] + "/capabilities"
            good(c.post(route, json={"name":"read", "kind":"capture", "driver":"mcp_sealed",
                         "default_output_file":"order.json", "spec":{"service":source, "capture":"lookup"}}))
            assert good(c.post(route + "/read/test", json={}))["result"] == {"structuredContent": {"order": "sample"}}
        finally:
            manager._docker("rm", "-f", manager.container_name(source + "-test"), check=False)
            manager.shutdown()


def test_stdio_receipt_budget_supports_line_and_content_length():
    import io
    from queue import Queue
    from types import SimpleNamespace

    from pulla.mcp.client import MAX_MCP_MESSAGE_BYTES, McpError, StdioConnection

    def receive(wire):
        inbox = Queue()
        conn = SimpleNamespace(process=SimpleNamespace(stdout=io.BytesIO(wire)), _inbox=inbox)
        StdioConnection._read_loop(conn)
        return inbox.get_nowait()

    message = b'{"result":"receipt"}'
    assert receive(message + b"\n") == {"result": "receipt"}
    assert receive(b"Content-Length: %d\r\n\r\n" % len(message) + message) == {"result": "receipt"}
    for wire in (b"Content-Length: %d\r\n\r\n" % (MAX_MCP_MESSAGE_BYTES + 1), b" " * (MAX_MCP_MESSAGE_BYTES + 1) + b"\n"):
        error = receive(wire)
        assert isinstance(error, McpError) and "16 MiB" in str(error)


def test_authoring_browser_reads_contract_and_builds_receipt(tmp_path, monkeypatch):
    """An authenticated business page supplies shapes only. The saved capability runs separately."""
    import time
    from pulla.browser.local import LocalBrowser
    from pulla.templates.access import Access

    browser = LocalBrowser(tmp_path / "portal", headless=True)
    if not browser.available():
        pytest.skip("local Chrome, Node and Playwright required")
    class Portal(BaseHTTPRequestHandler):
        def serve(self, data, media):
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.serve(b"""<h1>Inventory portal</h1><script>fetch('/records?site=fixture-location',
              {method:'POST',headers:{'Content-Type':'application/json','X-App':'private-header-value'},
               body:JSON.stringify({record:'internal-value'})})</script>""", "text/html")

        def do_POST(self):
            args = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.serve(json.dumps({"number": args["record"], "qty": 17}).encode(), "application/json")

        def log_message(self, *args):
            pass
    from pulla.container import egress
    import socket
    remote = ThreadingHTTPServer(("127.0.0.1", 0), Portal)
    # Substitute only the test origin at the public proxy's final dial step.
    connect = egress._connect
    monkeypatch.setattr(egress, "_connect", lambda host, port: socket.create_connection(remote.server_address)
                        if (host, port) == remote.server_address else connect(host, port))
    thread = Thread(target=remote.serve_forever)
    thread.start()
    try:
        app = create_app(tmp_path / "portal", access=Access(frozenset({"operator"})), include_issue_triage=False, environ={})
        h = app.state.harness
        c = TestClient(app, headers={"X-Pulla-Actor": "operator"})
        sid = good(c.post(ROOT + "/studio", json={}))["id"]
        tools = mounted(h, "operator", sid, connector_studio=True, builder_sandbox=True, browser=browser)
        base = "http://127.0.0.1:%d" % remote.server_port
        tools["Browser"]({"action": "open", "params": {"url": base}})
        assert "Inventory portal" in str(tools["Browser"]({"action": "read"}))
        until = time.monotonic() + 5
        while True:
            network = tools["Browser"]({"action": "network"})
            match = next((r for r in network.get("requests", []) if r.get("method") == "POST"), None)
            if match or time.monotonic() > until:
                break
            time.sleep(0.05)
        assert match and match["body_schema"] == {"record": "string"}, network
        assert match["query_fields"] == ["site"] and "x-app" in match["header_names"]
        response = tools["Browser"]({"action": "response", "params": {"id": match["id"]}})
        assert response["response_schema"] == {"number": "string", "qty": "number"}
        for private in ("fixture-location", "private-header-value", "internal-value"):
            assert private not in str([network, response])
        tools["UpsertEnterpriseConnector"]({"slug": "portal", "name": "Inventory", "base_url_test": base, "allow_insecure_http": True})
        tools["SaveConnectorCapability"]({"connector_slug": "portal", "name": "lookup", "kind": "capture",
            "driver": "http_declarative", "default_output_file": "inventory.json",
            "spec": {"method": match["method"], "endpoint": match["url"], "body_template": {"record": "sample"}}})
        result = tools["TestConnectorCapability"]({"connector_slug": "portal", "name": "lookup"})
        assert result["result"] == {"number": "sample", "qty": 17}
    finally:
        browser.shutdown()
        remote.shutdown()
        remote.server_close()
        thread.join()
