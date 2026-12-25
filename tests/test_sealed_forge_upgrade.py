"""Tests for Phase 1-4 sealed tool forging upgrades: cURL parser, prior-slot bindings, host RPC proxy, credential cards, inline MCP sealing, and sealed library."""

from __future__ import annotations

from receipt_support import adopt
import json
import shutil
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from starlette.testclient import TestClient

from pulla.secrets import SecretBox
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.templates.board import operate
from pulla.templates.curl_parser import parse_curl_command
from pulla.work.declaration import load_pack
from pulla.work.errors import Conflict
from pulla.work.registry import Registry
from pulla.work.sealed_runner import SealedHandler
from pulla.work.service import WorkService


def test_parse_curl_extracts_auth_without_leaking_secret():
    raw = (
        "curl -X PUT 'https://api.internal.example.com/v2/jobs?env=staging' \\\n"
        "  -H 'Authorization: Bearer super-secret-xyz-999' \\\n"
        "  -H 'X-App-Name: pulla-test' \\\n"
        "  -H 'Content-Type: application/json' \\\n"
        "  -d '{\"job_id\": \"J-42\", \"cron\": \"0 2 * * *\"}'"
    )
    parsed = parse_curl_command(raw, kind="action")
    spec = parsed["spec"]
    assert spec["driver"] == "http_declarative"
    assert spec["method"] == "PUT"
    assert spec["allowed_hosts"] == ["api.internal.example.com"]
    assert spec["sync_receipt"] is True
    assert spec["headers"] == {"X-App-Name": "pulla-test"}
    assert spec["credential_headers"] == {"Authorization": "authorization"}
    assert spec["credential_slot"]
    assert set(spec["parameters"]) == {"env", "job_id", "cron"}
    assert parsed["detected_secret_keys"] == ["authorization"]
    assert "super-secret-xyz-999" not in json.dumps(parsed, ensure_ascii=False)


@pytest.mark.skipif(not shutil.which("openssl"), reason="本地 TLS 测试需要 openssl")
def test_prior_slot_files_input_bindings_sync_receipt_and_host_rpc_proxy(tmp_path, monkeypatch):
    pem, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-days", "1", "-keyout", str(key), "-out", str(pem),
        ],
        check=True,
        capture_output=True,
    )
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def handle_req(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
            received.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "token": self.headers.get("X-Platform-Token"),
                    "custom": self.headers.get("X-Client"),
                    "body": body,
                }
            )
            resp = json.dumps({"published_id": "DEF-100", "echo_secret": self.headers.get("X-Platform-Token")}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(resp)

        do_PUT = handle_req
        do_POST = handle_req
        do_GET = handle_req

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("SSL_CERT_FILE", str(pem))
        secrets = SecretBox(tmp_path / "secrets")
        secrets.put_json("work-prod-platform", {"token": "prod-secret-777"})
        base = f"https://localhost:{server.server_port}"

        spec = {
            "kind": "action",
            "driver": "http_declarative",
            "method": "PUT",
            "headers": {"X-Client": "pulla"},
            "allowed_hosts": ["localhost"],
            "credential_slot": "platform",
            "credential_headers": {"X-Platform-Token": "token"},
            "reads_slots": ["scripts"],
            "parameters": ["cron", "script_code", "note", "env_tag"],
            "input_bindings": {
                "cron": {"from": "proposal", "key": "cron"},
                "script_code": {"from": "slot_files", "slot": "scripts", "filename": "list.py"},
                "note": {"from": "slot_data", "slot": "scripts", "key": "summary"},
                "env_tag": {"from": "const", "value": "prod-v1"},
            },
            "test": {"execute": f"{base}/test-publish"},
            "prod": {"execute": f"{base}/publish"},
            "sync_receipt": True,
            "preview_template": "发布定时 {cron}（{env_tag}）",
        }
        handler = SealedHandler(spec, environment="prod", secrets=secrets, mcp=None)
        pack_decl = {
            "kind": "collect_demo",
            "title": "采集发布示例",
            "slots": [
                {"id": "scripts", "label": "脚本", "description": "提交 list.py", "kind": "delivery", "expected_files": ["list.py"]},
                {"expected_files": ["receipt.json"], "id": "publish", "label": "预发布", "description": "发布定义", "kind": "action", "handler": "pub"},
            ],
            "routes": [{"id": "full", "label": "完整", "steps": ["scripts", "publish"], "confirm": []}],
            "goals": {"full": "已完成发布"},
        }
        from pulla.work.handlers import HandlerRegistry

        reg = HandlerRegistry()
        reg.register_action("pub", handler)
        pack = load_pack(pack_decl, handlers=reg)
        svc = WorkService(tmp_path / "work", Registry([pack]))
        order = svc.open("alice", "collect_demo", "发布采集任务", {"goal": "full"}, approved_goal="full")
        oid = order["order_id"]
        svc.put("alice", "collect_demo", oid, "scripts", data={"summary": "修复分页"}, uploads={"list.py": b"def fetch(): return [1,2,3]"})
        prep = svc.prepare_action("alice", "collect_demo", oid, "publish", {"cron": "0 3 * * *"})
        assert prep["prepared"]["summary"] == "发布定时 0 3 * * *（prod-v1）"
        assert prep["prepared"]["after"]["script_code"] == "def fetch(): return [1,2,3]"
        done = adopt(svc, "alice", svc.submit_action("alice", "collect_demo", oid, "publish", token=prep["token"], user_confirmed=True))
        assert done["goal_met"] is True
        assert done["steps"][1]["evidence"]["published_id"] == "DEF-100"
        assert done["steps"][1]["evidence"]["echo_secret"] == "prod-secret-777"
        assert received[-1]["method"] == "PUT"
        assert received[-1]["custom"] == "pulla"
        assert received[-1]["body"]["script_code"] == "def fetch(): return [1,2,3]"
        assert received[-1]["body"]["note"] == "修复分页"

        # Verify host-mediated RPC proxy security directly (without needing Docker daemon in unit tests)
        py_spec = {
            "kind": "action",
            "driver": "python_isolated",
            "allowed_hosts": ["localhost"],
            "allowed_mcp_tools": ["erp.query"],
            "reads_slots": ["scripts"],
            "credential_slot": "platform",
            "credential_headers": {"X-Platform-Token": "token"},
            "sync_receipt": True,
            "source": "def prepare(p, ctx): return {'after': p}\ndef execute(p, ctx): return {'status':'done','request':p['request']}",
        }
        py_handler = SealedHandler(py_spec, environment="prod", secrets=secrets, mcp=None)
        doc = {"scope": {}, "slots": {"scripts": {"data": {"ok": True}, "files": []}}}
        with py_handler.blob_context(None, {"scripts": {"list.py": b"print('hi')"}}):
            # Allowed host HTTP call injects credential on host and preserves the response
            res = py_handler._dispatch_rpc(
                "execute",
                {"__pulla_rpc__": "http", "method": "POST", "url": f"{base}/rpc", "json": {"a": 1}},
                doc,
                py_handler.credentials(),
                "req-1",
            )
            assert res["ok"] is True and res["data"]["echo_secret"] == "prod-secret-777"
            # Disallowed host blocked
            with pytest.raises(ValueError):
                py_handler._dispatch_rpc(
                    "execute",
                    {"__pulla_rpc__": "http", "method": "GET", "url": "https://evil.example.com/steal"},
                    doc,
                    py_handler.credentials(),
                )
            # Prepare phase cannot make external HTTP calls
            with pytest.raises(Conflict):
                py_handler._dispatch_rpc(
                    "prepare",
                    {"__pulla_rpc__": "http", "method": "GET", "url": f"{base}/rpc"},
                    doc,
                    {},
                )
            # Allowed slot file read succeeds, disallowed slot blocked
            fres = py_handler._dispatch_rpc(
                "execute",
                {"__pulla_rpc__": "read_slot_file", "slot": "scripts", "filename": "list.py"},
                doc,
                {},
            )
            assert fres["content"] == "print('hi')"
            with pytest.raises(Conflict):
                py_handler._dispatch_rpc(
                    "execute",
                    {"__pulla_rpc__": "slot_data", "slot": "other_slot"},
                    doc,
                    {},
                )
            # Disallowed MCP tool blocked
            with pytest.raises(Conflict):
                py_handler._dispatch_rpc(
                    "execute",
                    {"__pulla_rpc__": "call_mcp", "service": "erp", "tool": "delete_all"},
                    doc,
                    {},
                )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_credential_card_inline_mcp_seal_curl_api_and_sealed_library(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})

    # Register an enterprise MCP service with an unsealed tool & rich input_schema
    app.state.harness.mcp.store.upsert_enterprise(
        "admin",
        {
            "name": "erp",
            "title": "内部 ERP",
            "transport": "http",
            "config": {"url": "https://erp.example.com/mcp"},
            "auth_schema": [],
            "tools": [
                {
                    "name": "create_order",
                    "description": "创建审批单",
                    "readonly": False,
                    "seal_for_work": False,
                    "input_schema": {
                        "type": "object",
                        "properties": {"order_no": {"type": "string"}, "amount": {"type": "number"}},
                    },
                }
            ],
            "status": "published",
        },
    )

    # Create a builder studio session
    studio = client.post("/api/builder/studio", json={}).json()
    tid, sid = studio["template_id"], studio["session_id"]

    # 1. MCP catalog returns schema + seal_for_work=False; inline /mcp-seal authorizes it!
    cat = client.get(f"/api/templates/{tid}/mcp-catalog").json()
    assert len(cat) == 1
    assert cat[0]["seal_for_work"] is False
    assert "order_no" in cat[0]["input_schema"]["properties"]

    sealed = client.post(
        f"/api/templates/{tid}/mcp-seal",
        json={"service": "erp", "tool": "create_order", "seal_for_work": True},
    )
    assert sealed.is_success and sealed.json()["seal_for_work"] is True

    # 2. cURL parsing API
    parsed = client.post(
        f"/api/templates/{tid}/parse-curl",
        json={"curl": "curl -X POST https://hook.example.com/notify -H 'X-Token: secret123' -d '{\"msg\":\"hi\"}'", "kind": "action"},
    )
    assert parsed.is_success
    assert "secret123" not in parsed.text
    assert parsed.json()["spec"]["credential_headers"] == {"X-Token": "x_token"}

    # 3. Credential GET status & RequestCredentialSlot card -> PUT clears card and never echoes secret
    c0 = client.get("/api/work/credentials/test/erp_api").json()
    assert c0["configured"] is False and c0["keys"] == []

    card_res = app.state.harness.sessions.workbench.request_credential_card(
        "admin", sid, slot="erp_api", environment="test", keys=["api_token"]
    )
    assert card_res["card_sent"] is True
    sess = client.get(f"/api/sessions/{sid}").json()
    assert sess["work_card"]["type"] == "credential_slot"
    assert sess["work_card"]["slot"] == "erp_api"

    put_res = client.put(
        f"/api/work/credentials/test/erp_api?session_id={sid}",
        json={"api_token": "top-secret-value"},
    )
    assert put_res.is_success
    assert "top-secret-value" not in put_res.text
    assert put_res.json()["configured"] is True
    assert put_res.json()["keys"] == ["api_token"]

    sess_after = client.get(f"/api/sessions/{sid}").json()
    assert sess_after.get("work_card") is None

    c1 = client.get("/api/work/credentials/test/erp_api").json()
    assert c1["configured"] is True and c1["keys"] == ["api_token"]
    assert "top-secret-value" not in json.dumps(c1)

    # 4. Enterprise Sealed Tool Library save -> list -> adopt into second template
    save_lib = client.post(
        "/api/sealed-library",
        json={
            "name": "erp.create_order",
            "title": "创建 ERP 审批单",
            "description": "标准写入审批单",
            "spec": {
                "kind": "action",
                "driver": "mcp_sealed",
                "service": "erp",
                "execute": "create_order",
                "parameters": ["order_no", "amount"],
                "sync_receipt": True,
            },
            "source_template_id": tid,
        },
    )
    assert save_lib.status_code == 201

    lib_list = client.get("/api/sealed-library?kind=action").json()["tools"]
    assert any(t["name"] == "erp.create_order" for t in lib_list)

    # Second template adopts it via board operation
    t2 = client.post("/api/templates", json={"title": "第二张模板"}).json()
    tid2, dno = t2["id"], t2["draft"]["draft_no"]
    res1 = operate(
        app.state.templates,
        "admin",
        tid2,
        "UpsertLamp",
        {
            "draft_no": dno,
            "lamp": {"expected_files": ["receipt.json"], "id": "submit", "label": "提交审批", "description": "确认执行提交", "kind": "action"},
        },
    )
    res2 = operate(
        app.state.templates,
        "admin",
        tid2,
        "AdoptSealedLibraryTool",
        {"draft_no": res1["draft"]["draft_no"], "library_name": "erp.create_order", "step": "submit"},
    )
    assert res2["draft"]["body"]["slots"][0]["handler"] == "erp.create_order"
    assert "erp.create_order" in res2["draft"]["body"]["forged_handlers"]
