"""Short-lived HTTP(S) outlet for local tools.

macOS permits only this listener. Linux gets a private network namespace with
a loopback forwarder to a single, read-only bind-mounted Unix socket.
On Windows the desktop browser uses the listener via Chromium proxy settings.
"""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit


def _connect(host, port):
    # The Linux namespace forwarder runs this file with isolated stdlib only.
    from pulla.network import web_connection
    return web_connection((host, port), allow_lan=True)


def _relay(a, b):
    a.settimeout(30)
    b.settimeout(30)
    while ready := select.select([a, b], [], [], 90)[0]:
        for src in ready:
            chunk = src.recv(65536)
            if not chunk:
                return
            (b if src is a else a).sendall(chunk)


class _Proxy(BaseHTTPRequestHandler):
    rbufsize = 0  # Leave any tunnel data on the socket.
    timeout = 10

    def log_message(self, *args):
        pass  # Request URLs can contain credentials.

    def handle(self):
        try:
            self.raw_requestline = self.rfile.readline(8193)
            if len(self.raw_requestline) > 8192 or not self.parse_request():
                return
            tunnel = self.command == "CONNECT"
            url = urlsplit(("//" if tunnel else "") + self.path)
            if (not tunnel and url.scheme != "http") or url.username is not None or not url.hostname:
                raise ValueError
            upstream = _connect(url.hostname, url.port or (443 if tunnel else 80))
        except (ValueError, PermissionError):
            self.send_error(403, "Local host or reserved destination blocked")
            return
        except OSError:
            self.send_error(502)
            return
        with upstream:
            if tunnel:
                self.connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                target = (url.path or "/") + ("?" + url.query if url.query else "")
                # One origin per connection. Strip hop-by-hop proxy credentials.
                headers = [f"{k}: {v}" for k, v in self.headers.items()
                           if k.lower() != "connection" and not k.lower().startswith("proxy-")]
                lines = [f"{self.command} {target} HTTP/1.1", *headers, "Connection: close", "", ""]
                upstream.sendall("\r\n".join(lines).encode("latin-1"))
            _relay(self.connection, upstream)


class _Forward(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.connect(self.server.gateway)
            _relay(self.request, upstream)


@contextmanager
def _listen(address, handler):
    base = socketserver.ThreadingTCPServer if isinstance(address, tuple) else socketserver.ThreadingUnixStreamServer

    class Server(base):
        daemon_threads = True

        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], OSError):
                super().handle_error(request, client_address)

    with Server(address, handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def _set_proxy(env, port):
    address = f"http://127.0.0.1:{port}"
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env[key] = address
    env["PULLA_ACCOUNT_PROXY"] = address
    env["NODE_USE_ENV_PROXY"] = "1"


@contextmanager
def outlet(env, *, browser=False):
    # Windows AppContainer tools have their own network capabilities and cannot
    # reach a listener on host loopback. Only the desktop browser needs this proxy.
    if sys.platform == "darwin" or (sys.platform == "win32" and browser):
        with _listen(("127.0.0.1", 0), _Proxy) as server:
            port = server.server_address[1]
            _set_proxy(env, port)
            yield port
    elif sys.platform == "linux":
        with tempfile.TemporaryDirectory(prefix="pulla-net-") as temp:
            path = str(Path(temp).resolve() / "proxy.sock")
            with _listen(path, _Proxy):
                yield path
    else:
        yield None


if __name__ == "__main__":
    # Only invoked inside a fresh bubblewrap network namespace.
    with _listen(("127.0.0.1", 0), _Forward) as server:
        server.gateway = sys.argv[1]
        _set_proxy(os.environ, server.server_address[1])
        sys.exit(subprocess.call(sys.argv[2:]))
