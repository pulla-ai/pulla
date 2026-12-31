"""Driver integration checks using local fixtures and disposable platform containers."""

import json
import os
import shutil
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from receipt_support import adopt_web

from pulla.secrets import SecretBox
from pulla.work.sealed_runner import SealedHandler


@pytest.mark.skipif(not shutil.which("openssl"), reason="本地 TLS 测试需要 openssl")
def test_https_preview_and_idempotent_receipt_use_environment_slots(tmp_path, monkeypatch):
    pem, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "rsa:2048",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(pem),
        ],
        check=True,
        capture_output=True,
    )
    calls = []

    class Receiver(BaseHTTPRequestHandler):
        def receive(self):
            calls.append(
                (self.command, self.path, self.headers.get("Idempotency-Key"), self.headers["X-Token"])
            )
            if self.command == "POST":
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert body["request"] == self.headers["Idempotency-Key"]
            response = json.dumps(
                {
                    "status": "done",
                    "request": self.headers["Idempotency-Key"],
                    "note": self.headers["X-Token"],
                }
            ).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(response)

        do_POST = receive
        do_GET = receive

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
        base = f"https://localhost:{server.server_port}"
        spec = {
            "kind": "action",
            "driver": "http_declarative",
            "parameters": ["comment"],
            "allowed_hosts": ["localhost"],
            "credential_slot": "source",
            "credential_headers": {"X-Token": "token"},
            "preview_template": "提交 {comment}",
        }
        for env in ["test", "prod"]:
            spec[env] = {k: f"{base}/{env}/{k}" for k in ["execute", "reconcile"]}
            secrets.put_json("work-" + env + "-source", {"token": "fixture-" + env})
        for env in ["test", "prod"]:
            handler = SealedHandler(spec, environment=env, secrets=secrets, mcp=None)
            doc = {"scope": {}, "slots": {}}
            preview = handler.prepare(doc, {"comment": "样例"})
            assert preview["summary"] == "提交 样例"
            assert handler.execute(doc, preview, "local-request").data["note"] == "fixture-" + env
            assert handler.reconcile(doc, "local-request").status == "received"
        assert [(method, request, token) for method, _, request, token in calls] == [
            (method, "local-request", "fixture-" + env)
            for env in ["test", "prod"]
            for method in ["POST", "GET"]
        ]
        assert calls[-1][1].startswith("/prod/reconcile?")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.skipif(os.getenv("PULLA_RUN_SEALED_TEST") != "1", reason="显式启用本机 Docker 隔离联调")
def test_isolated_python_contract_and_credential_environments(tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "docker")
    from pulla.server.app import create_app
    from pulla.templates.access import Access
    from starlette.testclient import TestClient

    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    source = "import os\ndef capture(payload):\n    return {'sample': payload['sample'], 'uid': os.getuid(), 'host_credential_absent': 'SOURCE_TOKEN' not in os.environ}"
    spec = {
        "kind": "capture",
        "driver": "python_isolated",
        "parameters": ["sample"],
        "source": source,
        "credential_slot": "source",
        "contract_cases": [
            {"phase": "capture", "input": {"sample": "test"}, "expect": {"uid": 65534, "host_credential_absent": True}}
        ],
    }
    body = {
        "title": "隔离验证",
        "kind": "isolated_check",
        "opening_fields": [{"name": "sample", "label": "测试环境", "type": "text"}],
        "slots": [
            {"expected_files": ["receipt.json"],
                "id": "proof",
                "label": "回执",
                "description": "读取样本",
                "kind": "capture",
                "handler": "isolated.read",
            }
        ],
        "routes": [{"id": "full", "label": "完整", "steps": ["proof"]}],
        "goals": {"full": "完成"},
        "forged_handlers": {"isolated.read": spec},
    }
    for env in ["test", "prod"]:
        result = client.put(
            "/api/work/credentials/" + env + "/source", json={"SOURCE_TOKEN": "fixture-" + env}
        )
        assert result.is_success and "fixture-" not in result.text
    base = "/api/templates/" + client.post("/api/templates", json={}).json()["id"]
    assert not client.put(base + "/draft", json={"draft": body}).json()["ready"]
    test = client.post(base + "/handlers/isolated.read/test", json={"scope": {"sample": "test"}})
    assert test.is_success, test.text
    assert test.json()["result"] == {
        "sample": "test",
        "uid": 65534,
        "host_credential_absent": True,
    }
    audit = client.post(base + "/verify", json={}).json()
    assert audit["ok"] and len(audit["handlers"]["isolated.read"]["source_sha256"]) == 64
    assert client.post(base + "/publish", json={"confirmed": True}).is_success
    sid = client.post("/api/sessions", json={}).json()["id"]
    card = client.post(
        "/api/work/open/preview",
        json={"session_id": sid, "kind": "isolated_check", "intent": "核验", "scope": {"sample": "prod"}},
    ).json()
    view = client.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}).json()
    assert not view["goal_met"]
    assert view["steps"][0]["receipts"][0]["raw_body"] == {
        "sample": "prod", "uid": 65534, "host_credential_absent": True,
    }
    view = adopt_web(client, view)
    assert view["goal_met"] and view["steps"][0]["evidence"]["host_credential_absent"]
    assert "fixture-prod" not in str(view)
