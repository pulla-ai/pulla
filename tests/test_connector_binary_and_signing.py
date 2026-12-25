"""Connector contracts through work orders, isolated Python, HTTP and managed stdio."""
from receipt_support import adopt
import base64
from email import policy
from email.parser import BytesParser
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import sys
from threading import Thread
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from openpyxl import Workbook
import pytest
from starlette.testclient import TestClient

from pulla.mcp.client import ConnectorHub, StaticConnection, StaticConnector
from pulla.secrets import SecretBox
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import connector_cache, connector_files
from pulla.work.connector_slots import slot_key
from pulla.work.declaration import load_pack
from pulla.work.handlers import HandlerRegistry
from pulla.work.registry import Registry
from pulla.work.sealed_runner import SealedHandler
from pulla.work.service import WorkService

PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Resources << >> >> endobj\n"
    b"xref\n0 4\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000058 00000 n \n"
    b"0000000115 00000 n \n"
    b"trailer << /Size 4 /Root 1 0 R >>\nstartxref\n203\n%%EOF\n"
)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGN4OM0YAAQGAasNyzqZAAAAAElFTkSuQmCC")
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def endpoint():
    buffer = io.BytesIO()
    book = Workbook()
    book.active["A1"] = "连接器原件"
    book.save(buffer)
    xlsx = buffer.getvalue()
    uploads = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            body, mime = (xlsx, XLSX_MIME) if self.path == "/book" else (PDF, "application/pdf")
            self.send_response(200)
            self.send_header("Content-Type", mime)
            if self.path.startswith("/invoice"):
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''invoice.pdf")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/queue":
                uploads.append("queued")
                self.send_response(202)
                self.end_headers()
                return
            message = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + raw)
            uploads.append({p.get_param("name", header="content-disposition"):
                            (p.get_filename(), p.get_payload(decode=True)) for p in message.iter_parts()})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"done"}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", xlsx, uploads
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def work_order(tmp_path, handler, outputs, *, delivery=False):
    registry = HandlerRegistry()
    kind = handler.spec["kind"]
    register = registry.register_capture if kind == "capture" else registry.register_action
    register("connector", handler)
    slots = [{"id": "deliver", "label": "发票", "kind": "delivery", "expected_files": ["invoice.pdf"]}] if delivery else []
    slots.append({"id": "download", "kind": kind, "label": "交付", "expected_files": outputs, "handler": "connector"})
    for slot in slots:
        slot["description"] = slot["label"]
    pack = load_pack({"kind": "verify", "title": "核对", "slots": slots, "goals": {"full": "完成"},
                      "routes": [{"id": "full", "label": "完成", "steps": [s["id"] for s in slots], "confirm": []}]},
                     handlers=registry)
    svc = WorkService(tmp_path / "orders", Registry([pack]))
    doc = svc.open("alice", "verify", "核对发票", {"goal": "full"}, approved_goal="full")
    return svc, ("alice", "verify", doc["order_id"])


@pytest.mark.parametrize("driver", ["http_declarative", "python_isolated", "mcp_sealed"])
def test_originals_and_slim_evidence(tmp_path, endpoint, driver, backend, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("PULLA_RUNTIME", "local")
    base, xlsx, _ = endpoint
    spec = {"kind": "capture", "driver": driver, "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True}
    originals = {"invoice.pdf": PDF}
    mcp = None
    if driver == "http_declarative":
        spec["test"] = {"capture": base + "/invoice"}
    elif driver == "python_isolated":
        spec["base_urls"] = {"test": base}
        spec["source"] = """def capture(payload, ctx):
    pdf = ctx.http('GET', '/invoice', raw=True)
    book = ctx.http('GET', '/book')
    assert pdf['ok'] and pdf['status'] == 200 and 'content-disposition' in pdf['headers']
    return {'summary':'ok', 'receipt':{'response':pdf}, '_files':[{'filename':'invoice.pdf', 'content_base64':pdf['content_base64']},
            {'filename':'book.xlsx','content_base64':book['content_base64'],'content_type':book['headers']['content-type']}]}
"""
        originals["book.xlsx"] = xlsx
    else:
        spec.update(service="accounting", capture="download")
        record = {"name": "accounting", "status": "published", "transport": "http", "config": {},
                  "tools": [{"name": "download", "readonly": True, "seal_for_work": True}]}
        result = {"structuredContent": {"summary": "OK"}, "content": [
            {"type": "text", "text": "归档附言"},
            {"type": "resource", "resource": {"uri": "file:///invoice.pdf", "mimeType": "application/pdf",
                                              "blob": base64.b64encode(PDF).decode()}},
            {"type": "resource", "resource": {"uri": "file:///note.txt", "mimeType": "text/plain", "text": "说明"}},
            {"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()}]}
        conn = StaticConnection(tools=[], results={"download": result})
        mcp = SimpleNamespace(store=SimpleNamespace(get_enterprise=lambda *a, **kw: record),
                              hub=ConnectorHub({"accounting": StaticConnector(conn)}))
        originals.update({"note.txt": "说明".encode(), "photo.png": PNG})
    handler = SealedHandler(spec, environment="test", secrets=SecretBox(tmp_path / "secrets"), mcp=mcp)
    svc, args = work_order(tmp_path, handler, list(originals) if driver == "http_declarative" else [*originals, "snapshot.json"])
    doc = adopt(svc, args[0], svc.capture(*args, "download"))
    assert doc["goal_met"]
    step = doc["steps"][0]
    files = {f["filename"]: f for f in step["files"]}
    assert files.keys() == originals.keys() | (set() if driver == "http_declarative" else {"snapshot.json"})
    for name, body in originals.items():
        assert files[name]["sha256"] == hashlib.sha256(body).hexdigest()
        assert svc.get_artifact(*args, files[name]["sha256"]) == body
    assert files["invoice.pdf"]["type"] == "application/pdf"
    if driver == "http_declarative":
        assert step["receipts"][0]["raw_body"] == base64.b64encode(PDF).decode()
    else:
        snapshot = json.loads(svc.get_artifact(*args, files["snapshot.json"]["sha256"]))
        assert snapshot == step["receipts"][0]["raw_body"]
        if driver == "mcp_sealed":
            assert snapshot == result
        else:
            assert snapshot["_files"][0]["content_base64"] == base64.b64encode(PDF).decode()
    assert "content_base64" not in json.dumps(svc.history(*args))


def test_multipart_slot_and_action_reconciliation(tmp_path, endpoint, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    base, _, uploads = endpoint
    secrets = SecretBox(tmp_path / "secrets")
    secrets.put_json("work-test-invoice", {"account": "fixture-account-77"})
    handler = SealedHandler({"kind": "action", "driver": "python_isolated", "param_schema": [], "reads_slots": ["deliver"],
                             "allow_insecure_http": True, "allowed_hosts": ["127.0.0.1"], "base_urls": {"test": base},
                             "credential_slot": "invoice", "sync_receipt": False, "source": """def execute(payload, ctx):
    r = ctx.http('POST', '/upload', data={'office':'${cred.account}'}, files={
        'document':{'slot':'deliver', 'filename':'invoice.pdf'}, 'memo':{'filename':'memo.txt','content_text':'hello'}})
    assert r['ok']
    return {'status':'pending'}

def reconcile(payload, ctx):
    response = ctx.http('GET', '/invoice', raw=True)
    return {'status':'done', 'request':payload['request'], '_files':[{'filename':'invoice.pdf',
            'content_base64':response['content_base64']}]}
"""}, environment="test", secrets=secrets, mcp=None)
    handler.request_log = []
    svc, args = work_order(tmp_path, handler, ["invoice.pdf", "receipt.json"], delivery=True)
    svc.put(*args, "deliver", uploads={"invoice.pdf": PDF})
    preview = svc.prepare_action(*args, "download", {})
    pending = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)
    assert not pending["goal_met"] and len(uploads) == 1
    assert uploads[0] == {"office": (None, b"fixture-account-77"), "document": ("invoice.pdf", PDF), "memo": ("memo.txt", b"hello")}
    assert handler.request_log[0]["payload"] == {"fields": ["office"], "files": [
        {"field": "document", "filename": "invoice.pdf", "size": len(PDF)}, {"field": "memo", "filename": "memo.txt", "size": 5}]}
    assert "fixture-account-77" not in json.dumps(handler.request_log)
    doc = adopt(svc, args[0], svc.reconcile(*args, "download"))
    assert doc["goal_met"] and len(uploads) == 1
    evidence = doc["steps"][-1]["evidence"]
    assert base64.b64decode(evidence["_files"][0]["content_base64"]) == PDF
    assert json.loads(svc.get_artifact(*args, doc["steps"][-1]["receipts"][-1]["sha256"]))["_files"] == evidence["_files"]
    assert "content_base64" not in json.dumps(svc.history(*args))


def test_declarative_async_download_reconciles_without_resubmitting(tmp_path, endpoint):
    base, _, requests = endpoint
    handler = SealedHandler({"kind": "action", "driver": "http_declarative", "sync_receipt": False,
                             "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                             "test": {"execute": base + "/queue", "reconcile": base + "/invoice"}},
                            environment="test", secrets=None, mcp=None)
    svc, args = work_order(tmp_path, handler, ["invoice", "receipt.json"])
    preview = svc.prepare_action(*args, "download", {})
    pending = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)
    assert not pending["goal_met"]
    checked = svc.reconcile(*args, "download")
    with pytest.raises(ValueError, match="receipt.json"):
        adopt(svc, args[0], checked)
    final = svc.complete_step(*args, "download", receipt_ids=[checked["receipt"]["receipt_id"]],
                              uploads={"receipt.json": json.dumps({"request": pending["receipt"]["request_id"]}).encode()})
    files = {f["filename"]: f for f in final["steps"][0]["files"]}
    assert final["goal_met"] and requests == ["queued"]
    assert svc.get_artifact(*args, files["invoice.pdf"]["sha256"]) == PDF
    assert pending["receipt"]["http_status"] == 202 and pending["receipt"]["raw_body"] == ""
    assert final["steps"][0]["receipts"][-1]["sha256"] == files["invoice.pdf"]["sha256"]


def test_download_names_and_opaque_resource_uris():
    assert connector_files.download_name(["invoice", "receipt.json"], "step", "application/pdf") == "invoice.pdf"
    assert connector_files.mime("text/csv; charset=gb18030", "export.csv") == "text/csv; charset=gb18030"
    with pytest.raises(ValueError, match="MIME"):
        connector_files.mime("text/csv; charset=utf-8\r\nX-Other: value", "export.csv")
    result = {"content": [{"type": "resource", "resource": {"uri": "https://example.test/items/531",
              "mimeType": "application/pdf", "blob": base64.b64encode(PDF).decode()}}]}
    files = connector_files.mcp_files(result, ["invoice.pdf"], "step")
    assert files[0]["filename"] == "531"
    assert connector_files.download_name(["invoice.pdf", "other.xlsx"], "step", "application/json") == "step.json"
    assert connector_files.download_name(["invoice.pdf", "summary.json"], "step", "application/json") == "summary.json"


def test_host_signatures_and_trial_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    secret, message = "credential-for-test", "hello 方法"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    secrets = SecretBox(tmp_path / "keys")
    secrets.put_json("work-test-signing", {"s": secret, "rsa": pem})
    handler = SealedHandler({"kind": "capture", "driver": "python_isolated", "credential_slot": "signing", "source": """
def capture(payload, ctx):
    answers = {}
    for algo in ('hmac-sha1','hmac-sha256','hmac-sha512','md5-prefix','md5-suffix','sha256-prefix','sha256-suffix','rsa-sha256'):
        for encoding in ('hex','HEX','base64','base64url'):
            answers[algo + '/' + encoding] = ctx.sign('rsa' if algo.startswith('rsa') else 's', 'hello 方法', algo=algo, encoding=encoding)
    answers['legacy'] = ctx.hmac_sha256('s', 'hello 方法')
    print(answers['legacy'])
    return answers
"""}, environment="test", mcp=None, secrets=secrets)
    result = handler.capture({})
    for algorithm in ("sha1", "sha256", "sha512"):
        digest = hmac.digest(secret.encode(), message.encode(), algorithm)
        for name, value in (("hex", digest.hex()), ("HEX", digest.hex().upper()), ("base64", base64.b64encode(digest).decode()),
                            ("base64url", base64.urlsafe_b64encode(digest).decode())):
            assert result["hmac-" + algorithm + "/" + name] == value
    assert result["legacy"] == result["hmac-sha256/hex"]
    for alg in ("md5", "sha256"):
        for where, text in (("prefix", secret + message), ("suffix", message + secret)):
            assert result[f"{alg}-{where}/HEX"] == hashlib.new(alg, text.encode()).hexdigest().upper()
    key.public_key().verify(base64.b64decode(result["rsa-sha256/base64"]), message.encode(), padding.PKCS1v15(), hashes.SHA256())
    handler.request_log, handler.diagnostics = [], {}
    trial = handler.capture({})
    assert trial == result
    assert handler.diagnostics["debug_logs"].strip() == "[已隐藏]"
    for invalid in ({"algo": "rsa-sha256"}, {"algo": "unknown"}, {"encoding": "bad"}):
        with pytest.raises(ValueError) as exc:
            handler._dispatch_rpc("capture", {"__pulla_rpc__": "sign", "field": "s", **invalid}, {}, {"s": secret})
        assert secret not in str(exc.value) and pem not in str(exc.value)


def test_cache_lifetime_and_compartments(tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    clock = [100.]
    from types import SimpleNamespace
    monkeypatch.setattr(connector_cache, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    secrets = SecretBox(tmp_path / "keys")
    for env in ("test", "prod"):
        secrets.put_json(slot_key(env, "erp"), {"key": "shared-credential"})
        for actor in ("alice", "bob"):
            secrets.put_json(slot_key(env, "erp", actor=actor), {"uid": actor + "-secret"})
    base = {"kind": "capture", "driver": "python_isolated", "credential_slot": "erp",
            "credential_fields": ["key"], "personal_credential_fields": ["uid"]}
    def invoke(source, env="test", actor="alice"):
        h = SealedHandler({**base, "source": source}, secrets=secrets, environment=env, mcp=None)
        h.diagnostics = {}
        answer = h.capture({"owner": actor})
        assert "cached-personal-token" not in str(h.diagnostics)
        return answer
    writer = """def capture(p, ctx):
    ctx.cache_set('login', {'token':'cached-personal-token', 'state':'ready'}, ttl=10)
    return {'ok':True}
"""
    reader = """def capture(p, ctx):
    value = ctx.cache_get('login')
    print(value)
    return {'hit':bool(value), 'echo':value}
"""
    invoke(writer)
    assert invoke(reader) == {"hit": True, "echo": {"token": "cached-personal-token", "state": "ready"}}
    assert not invoke(reader, actor="bob")["hit"] and not invoke(reader, env="prod")["hit"]
    clock[0] += 10
    assert not invoke(reader)["hit"]
    invoke(writer)
    invoke("def capture(p, ctx):\n    ctx.cache_delete('login')\n    return {'ok':True}")
    assert not invoke(reader)["hit"]
    invoke(writer)
    secrets.put_json(slot_key("prod", "erp"), {"key": "new"})
    assert not invoke(reader)["hit"]


@pytest.mark.parametrize("bad", [[], [{"filename": "../invoice.pdf", "content_base64": "MQ=="}],
    [{"filename": "sub\\dir.pdf", "content_base64": "MQ=="}], [{"filename":"a", "content_base64":""}],
    [{"filename":"a", "content_base64":"!!"}], [{"filename":"a", "content_base64":"MQ=="}] * 21])
def test_invalid_originals(bad):
    if bad:
        with pytest.raises(ValueError):
            connector_files.collect_files({"_files": bad})
    else:
        assert connector_files.collect_files({"_files": []}) == []


def test_local_stdio_source_and_orphan_credentials(tmp_path, monkeypatch):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={"PULLA_RUNTIME": "local"})
    c = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    monkeypatch.setenv("PULLA_FIXTURE_UNDECLARED", "should stay in parent")
    def post(path, data):
        r = c.post("/api/connectors" + path, json=data)
        assert r.is_success, r.text
        return r.json()

    system = {"slug": "ledger", "name": "Ledger", "credential_slot": "accounting",
              "credential_fields": ["passcode"], "personal_credential_fields": ["userid"]}
    first = post("", {**system, "credentials": {"test": {"passcode": "test-value"}, "prod": {"passcode": "prod-value"}}})
    second = post("", {**system, "slug": "reports"})
    secrets = app.state.harness.secrets
    for name in ("admin", "other"):
        for env in ("test", "prod"):
            secrets.put_json(slot_key(env, "accounting", actor=name), {"userid": "sample"})
    secrets.put_json(slot_key("test", "accounting-next"), {"key": "preserve"})

    program = """import json, os, sys
for line in sys.stdin:
    q = json.loads(line)
    if 'id' not in q:
        continue
    result = {}
    if q['method'] == 'tools/list':
        result = {'tools':[{'name':'lookup','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}}]}
    elif q['method'] == 'tools/call':
        result = {'structuredContent':{'cwd':os.getcwd(), 'mapped':os.getenv('LEDGER_USER') == 'sample',
            'clean':not os.getenv('PULLA_FIXTURE_UNDECLARED') and not os.getenv('HOME') and not os.getenv('passcode')}}
    print(json.dumps({'jsonrpc':'2.0','id':q['id'],'result':result}), flush=True)
"""
    src = post("/sources", {"name": "ledger-cli", "transport": "stdio", "command": sys.executable, "args": ["-u", "-c", program],
                           "connector_slug": "ledger", "auth_schema": [{"key": "userid", "env": "LEDGER_USER"}]})
    assert src["tools"][0]["readonly"]
    route = "/" + first["id"] + "/capabilities"
    post(route, {"name": "read", "kind": "capture", "driver": "mcp_sealed", "default_output_file": "data.json",
                 "spec": {"service": "ledger-cli", "capture": "lookup"}})
    trial = post(route + "/read/test", {})
    assert trial["result"]["structuredContent"] == {"cwd": str(tmp_path / "sealed-mcp" / "ledger-cli" / "test"), "mapped": True, "clean": True}
    assert not app.state.harness.mcp.store.list_enterprise()

    assert c.delete("/api/connectors/" + first["id"]).status_code == 204
    assert secrets.get_json("work-test-accounting") and secrets.get_json(slot_key("prod", "accounting", actor="other"))
    assert c.delete("/api/connectors/" + second["id"]).status_code == 204
    assert not list(secrets.root.glob("work-*-accounting.json"))
    assert not list(secrets.root.glob("work-*-accounting--actor--*.json"))
    assert secrets.get_json("work-test-accounting-next") == {"key": "preserve"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group observation")
def test_stdio_timeout_releases_descendants(tmp_path):
    import socket
    from pulla.mcp.client import McpError

    child = ("import socket,time,pathlib; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); "
             "pathlib.Path('listener').write_text(str(s.getsockname()[1])); time.sleep(60)")
    program = """import json, subprocess, sys, time
for line in sys.stdin:
    q = json.loads(line)
    if 'id' not in q: continue
    if q['method'] == 'tools/call':
        subprocess.Popen([sys.executable,'-c',sys.argv[1]])
        time.sleep(60)
    print(json.dumps({'jsonrpc':'2.0','id':q['id'],'result':{}}), flush=True)
"""
    hub = ConnectorHub(data_dir=tmp_path, environ={"PULLA_RUNTIME": "local"})
    conn = hub.open_sealed_stdio({"name":"timer","transport":"stdio",
                                  "config":{"command":sys.executable,"args":["-u","-c",program,child],"timeout":1}}, {})
    with pytest.raises(McpError):
        conn.call("blocked")
    conn.close()
    port = int((tmp_path / "sealed-mcp/timer/test/listener").read_text(encoding="utf-8"))
    for _ in range(40):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                break
        time.sleep(0.05)
    else:
        raise AssertionError(f"listener on port {port} stayed reachable after conn.close()")
    assert conn.process.poll() is not None


def test_local_disk_and_file_manager_context(tmp_path):
    from pulla.accounts.paths import account_shared_dir
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={"PULLA_RUNTIME":"local"})
    c = TestClient(app, headers={"X-Pulla-Actor":"admin"})
    assert c.get("/api/filesystem/context").json()["mode"] == "local"
    path = account_shared_dir(tmp_path, "admin")
    path.mkdir(parents=True, exist_ok=True)
    (path / "sample.txt").write_bytes(b"workspace")
    disk = c.get("/api/runtime/container").json()["local"]["disk"]
    assert disk["shared"]["bytes"] >= len(b"workspace") and disk["total"]["files"] >= 1


def test_import_previews_environment_targets_and_permissions(tmp_path):
    from pulla.templates.connectors import zip_pack
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={"PULLA_RUNTIME": "local"})
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    system = {"name": "ERP", "slug": "erp", "base_url_test": "https://erp.test/test", "base_url_prod": "https://erp.test/prod",
              "allowed_hosts": ["erp.test"], "allow_insecure_http": True, "skip_tls_verify": True,
              "common_source": "def common(): return 7"}
    action = {"name": "issue", "title": "Issue", "kind": "action", "driver": "http_declarative", "default_output_file": "invoice.pdf",
              "spec": {"endpoint": "issue", "sync_receipt": False, "methods": {"reconcile": "POST"},
                       "test": {"reconcile": "query"}, "prod": {"reconcile": "lookup"}}}
    read = {"name": "read", "title": "Read", "kind": "capture", "driver": "mcp_sealed", "default_output_file": "invoice.pdf",
            "spec": {"test_service": "stage", "service": "live", "capture": "download"}}
    pack = {"format": "pulla-connector/v1", "connector": system, "capabilities": [action, read]}
    previews = [client.post("/api/connectors/import", json=pack),
                client.post("/api/connectors/import", files={"file": ("erp.zip", zip_pack(pack), "application/zip")})]
    for response in previews:
        assert response.is_success, response.text
        preview = response.json()
        assert all(preview["connector"][k] == v for k, v in system.items())
        targets = {c["name"]: [t["target"] for t in c["targets"]] for c in preview["capabilities"]}
        assert targets == {"erp.issue": ["POST https://erp.test/test/issue", "POST https://erp.test/test/query",
                                         "POST https://erp.test/prod/issue", "POST https://erp.test/prod/lookup"],
                           "erp.read": ["stage.download", "live.download"]}


def test_encoded_limit_and_cache_limits():
    payload = b"x" * connector_files.MAX_FILE_BYTES
    assert connector_files.decode(base64.b64encode(payload).decode()) == payload
    with pytest.raises(ValueError, match="16 MiB"):
        connector_files.decode(base64.b64encode(payload + b"x").decode())
    namespace = connector_cache.namespace("root", "slot", "test", None, "digest")
    for key, value, ttl in [("", 1, 10), ("k", "ok", 9), ("k", "ok", 3601), ("k", "x"*32768, 10)]:
        with pytest.raises(ValueError):
            connector_cache.access(namespace, "cache_set", key, value, ttl)

    connector_cache.invalidate("root", "slot")
    connector_cache.access(namespace, "cache_set", "old", "stale", 10)
    rotated = connector_cache.namespace("root", "slot", "test", None, "digest")
    assert connector_cache.access(rotated, "cache_get", "old") is None


def test_short_credentials_do_not_break_binary_download_and_header_names_stay_safe(tmp_path, endpoint, monkeypatch):
    assert connector_files.resolve_download_name("exports/2026/invoice.pdf", ["*.pdf"], "step", "application/pdf") == "invoice.pdf"
    assert connector_files.resolve_download_name("../evil.pdf", ["invoice.pdf", "snapshot.json"], "step", "application/pdf") == "evil.pdf"
    assert connector_files.resolve_download_name("export_20261209.pdf", ["invoice.pdf", "snapshot.json"], "step", "application/pdf") == "export_20261209.pdf"
    assert connector_files.resolve_download_name("export_20261209.pdf", ["*.pdf"], "step", "application/pdf") == "export_20261209.pdf"

    # End-to-end python_isolated binary download with short credential fields alongside a real token.
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    base, _, _ = endpoint
    secrets = SecretBox(tmp_path / "secrets")
    secrets.put_json("work-test-erp", {"corp_id": "1", "db": "0", "api_token": "super-secret-token-999"})
    handler = SealedHandler(
        {"kind": "capture", "driver": "python_isolated", "credential_slot": "erp",
         "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True, "base_urls": {"test": base},
         "source": "def capture(payload, ctx):\n    r = ctx.http('GET', '/invoice', raw=True)\n    return {'_files': [{'filename': 'invoice.pdf', 'content_base64': r['content_base64']}]}\n"},
        environment="test", secrets=secrets, mcp=None,
    )
    svc, args = work_order(tmp_path, handler, ["invoice.pdf"])
    doc = adopt(svc, args[0], svc.capture(*args, "download"))
    assert doc["goal_met"]
    assert svc.get_artifact(*args, doc["steps"][0]["files"][0]["sha256"]) == PDF
