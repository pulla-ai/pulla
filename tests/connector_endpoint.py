"""Local TLS business system used by Web and MCP connector acceptance tests."""
import hmac
import json
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture
def external(tmp_path, monkeypatch):
    pem, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost", "-days", "1", "-keyout", str(key), "-out", str(pem)],
                   check=True, capture_output=True)
    calls = []
    claims = {}

    class API(BaseHTTPRequestHandler):
        def receive(self):
            raw = self.rfile.read(int(self.headers.get("content-length", "0")))
            data = json.loads(raw) if raw else {}
            token = self.headers.get("X-Token", "")
            calls.append((self.path, data, token))
            if self.path == "/source":
                if self.headers.get("X-Application") != "registered-app":
                    self.send_error(401)
                    return
                method = data["method"]
                if method == "tools/list":
                    reply = {"tools": [{"name": "inspect", "inputSchema": {"type": "object"},
                                        "annotations": {"readOnlyHint": True}}]}
                elif method == "tools/call":
                    reply = {"structuredContent": {"doc": "ok", "auth": token, "arguments": data["params"]["arguments"]}}
                else:
                    reply = {}
                result = {"jsonrpc": "2.0", "id": data.get("id"), "result": reply}
            elif self.path.endswith("/exchange"):
                result = {"access_token": "short-lived-fixture-credential"}
            elif self.path.endswith("/account"):
                result = {"authenticated": self.headers.get("Authorization") == "Bearer short-lived-fixture-credential"}
            elif self.path == "/mcp" and data.get("params", {}).get("name") == "lookup_receipt" and "request" not in data["params"]["arguments"]:
                result = {"jsonrpc": "2.0", "id": data.get("id"), "error": {"code": -32602, "message": "request is required"}}
            elif self.path == "/mcp" and data.get("params", {}).get("name") == "trial":
                args = data["params"]["arguments"]
                if args["sample"] == "html":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<html>Login</html>")
                    return
                result = {"jsonrpc": "2.0", "id": data["id"]}
                if args["sample"] == "wrong-id":
                    result["id"] = "another-request"
                if args["sample"] == "rpc":
                    result["error"] = {"code": -32602, "message": "bad arguments"}
                else:
                    result["result"] = {"isError": args["sample"] == "unavailable",
                                        "content": [{"type": "text", "text": "original"}],
                                        "structuredContent": {"ok": False, "isError": True, "status": "failed"}}
            elif self.path == "/mcp":
                result = {"jsonrpc": "2.0", "id": data.get("id"), "result": {"structuredContent": {"echo": data["params"], "auth": token}}}
            else:
                result = {"echo": data, "auth": token, "endpoint": self.path}
            if "?" in self.path and self.path.split("?", 1)[0].endswith(("/lookup", "/summary")):
                result["has_session"] = self.headers.get("Cookie") == "session=transient-session"
            if self.path.endswith("/lookup"):
                result["signed"] = self.headers.get("X-Signature") == hmac.digest(token.encode(), b"lookup", "sha256").hex()
                result["session"] = self.headers.get("Cookie", "")
            if self.path.endswith("/plain"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"not json")
                return
            if self.path.endswith("/queue"):
                result = {"status": "pending"}
            if self.path.startswith("/test/poll"):
                result = {"status": "done", "received": {"amount": 23}}
            if self.path.startswith("/test/v1/"):
                if self.headers.get("X-Lab-App") != "demo-app" or self.headers.get("X-Lab-Staff") != "demo-staff":
                    self.send_error(403)
                    return
                if self.path == "/test/v1/statements/ST-1127" and self.command == "GET":
                    result = {"statement_id": "ST-1127", "version": 7}
                elif self.path == "/test/v1/claims" and self.command == "POST" and self.headers.get("Idempotency-Key"):
                    request = self.headers["Idempotency-Key"]
                    claims.setdefault(request, data)
                    result = {"status": "pending", "request": request}
                elif self.path.startswith("/test/v1/receipts/") and self.command == "GET":
                    request = self.path.rsplit("/", 1)[1]
                    if request not in claims:
                        self.send_error(404)
                        return
                    result = {"status": "done", "request": request, "received": claims[request]}
                else:
                    self.send_error(404)
                    return
            if self.path.endswith(("/forbidden", "/unavailable")):
                self.send_error(403 if self.path.endswith("/forbidden") else 503)
                return
            if self.path.endswith("/truncated"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b'{"partial":')
                return
            if self.path.endswith("/blank"):
                self.send_response(200)
                self.end_headers()
                return
            if self.path.endswith("/zero"):
                result = []
            if self.path.endswith("/holds"):
                result = {"holds": []}
            if self.path.endswith("/business-fields"):
                result = {"ok": False, "code": 503, "status": "failed", "isError": True, "error": "original"}
            self.send_response(202 if isinstance(result, dict) and result.get("status") == "pending" else 200)
            if self.path.endswith("/login"):
                self.send_header("Set-Cookie", "session=transient-session; Path=/; Secure; HttpOnly")
                result["already_logged_in"] = bool(self.headers.get("Cookie"))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

        do_POST = do_GET = receive

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), API)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    try:
        yield f"https://localhost:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
