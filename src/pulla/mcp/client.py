"""In-process MCP connectors. No independent gateway.

A host may inject a fake connector for tests. The default factory talks to a
stdio process or a streamable HTTP endpoint registered in the enterprise pool.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit
from dataclasses import dataclass, field
from typing import Any, Protocol


from pulla.network import HttpReply

MAX_MCP_MESSAGE_BYTES = 16 * 1024 * 1024


class McpError(RuntimeError):
    pass


class McpConnection(Protocol):
    def list_tools(self) -> list[dict]: ...
    def call(self, name: str, arguments: dict | None = None) -> Any: ...
    def close(self) -> None: ...


class McpConnector(Protocol):
    def open(self, service: dict, credentials: dict) -> McpConnection: ...


@dataclass
class StaticConnection:
    """A deterministic connection used in tests and when a catalogue is enough."""

    tools: list[dict] = field(default_factory=list)
    calls: list[tuple[str, dict]] = field(default_factory=list)
    results: dict = field(default_factory=dict)
    fail: str | None = None

    def list_tools(self) -> list[dict]:
        if self.fail:
            raise McpError(self.fail)
        return list(self.tools)

    def call(self, name: str, arguments: dict | None = None) -> Any:
        if self.fail:
            raise McpError(self.fail)
        arguments = dict(arguments or {})
        self.calls.append((name, arguments))
        if name in self.results:
            result = self.results[name]
            if callable(result):
                return result(arguments)
            return result
        return {"ok": True, "name": name, "arguments": arguments}

    def close(self) -> None:
        return None


@dataclass
class StaticConnector:
    connection: StaticConnection

    def open(self, service: dict, credentials: dict) -> McpConnection:
        return self.connection


class ConnectorHub:
    """Resolves a connector per enterprise service.

    Injected connectors (by service name) win, which is how tests stay offline.
    """

    def __init__(self, injected: dict[str, McpConnector] | None = None, *, factory=None, data_dir=None, environ=None):
        self.injected = dict(injected or {})
        self.factory = factory or default_open
        self.data_dir = data_dir
        self.environ = environ

    def open_sealed_stdio(self, service: dict, credentials: dict, environment="test") -> McpConnection:
        from pulla.container.docker import runtime_mode
        from pulla.persist import require_name
        name = require_name(service["name"], label="服务名")
        if service["transport"] != "stdio" or not self.data_dir:
            raise McpError("stdio 缺少连接器运行目录")
        local = runtime_mode(self.environ) == "local"
        if not local and service.get("auth_schema"):
            raise McpError("Docker stdio 专用源不支持凭证映射")
        root = Path(self.data_dir) / "sealed-mcp"
        service = {**service, "_data_dir": root, "_actor": name + "-" + environment,
                   "_local_sealed_dir": root / name / environment if local else None}
        if name in self.injected:
            return self.injected[name].open(service, credentials)
        return self.factory(service, credentials)

    def open(self, service: dict, credentials: dict) -> McpConnection:
        name = service["name"]
        if name in self.injected:
            return self.injected[name].open(service, credentials)
        if self.data_dir is not None:
            service = {**service, "_data_dir": self.data_dir}
        return self.factory(service, credentials)


def default_open(service: dict, credentials: dict, *, timeout: float | None = None) -> McpConnection:
    transport = service.get("transport")
    if transport == "stdio":
        if not service.get("_data_dir") or not service.get("_actor"):
            raise McpError("stdio MCP 缺少账号容器绑定，拒绝在宿主启动")
        return StdioConnection.open(service, credentials, timeout=timeout)
    if transport == "sse":
        return SseConnection.open(service, credentials, timeout=timeout)
    if transport == "http":
        return HttpConnection.open(service, credentials, timeout=timeout)
    raise McpError(f"不支持的传输方式：{transport}")


def _env_from_schema(service: dict, credentials: dict) -> dict[str, str]:
    # Minimal process plumbing. Never inherit host/provider credentials.
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TMPDIR") if key in os.environ}
    env.update({str(k): str(v) for k, v in (service.get("config", {}).get("env") or {}).items()})
    for item in service.get("auth_schema") or []:
        key = item.get("key")
        env_name = item.get("env") or key
        if key and env_name and key in credentials and credentials[key] not in (None, ""):
            env[str(env_name)] = str(credentials[key])
    return env


def _docker_stdio_env(env):
    # docker exec -e NAME reads the value from its own environment. Only the
    # registered service variables go on that list, never the host's socket.
    host_keys = {
        "PATH", "TMPDIR", "SYSTEMROOT", "HOME", "USERPROFILE", "SSH_AUTH_SOCK",
        "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH",
        "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_API_VERSION",
    }
    forwarded = {k: v for k, v in env.items() if k.upper() not in host_keys}
    host = {k: os.environ[k] for k in host_keys if k in os.environ}
    return {**host, **forwarded}, forwarded


def _apply_header_prefix(value: str, prefix: str = "") -> str:
    val = str(value).strip()
    pre = str(prefix or "")
    if not pre:
        return val
    if val.lower().startswith(pre.lower()):
        return val
    if pre.endswith(" ") and val.lower().startswith(pre.strip().lower() + " "):
        return val
    return pre + val


def _headers_from_schema(service: dict, credentials: dict) -> dict[str, str]:
    headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    headers.update({k.lower(): v for k, v in service.get("config", {}).get("headers", {}).items()})
    for item in service.get("auth_schema") or []:
        key = item.get("key")
        header = item.get("header")
        prefix = item.get("prefix") or ""
        if key and header and key in credentials and credentials[key] not in (None, ""):
            headers[str(header).lower()] = _apply_header_prefix(str(credentials[key]), prefix)
        elif key == "token" and "authorization" not in {k.lower() for k in headers} and credentials.get(key):
            headers["authorization"] = _apply_header_prefix(str(credentials[key]), prefix or "Bearer ")
    return headers


class StdioConnection:
    """MCP over stdio.

    The MCP spec frames stdio messages as newline-delimited JSON; some older
    servers use ``Content-Length`` headers. We send newline JSON by default
    (``config.framing = "content-length"`` switches) and accept both when
    reading. Reads go through a background thread so a silent server times out
    instead of hanging the API process.
    """

    def __init__(self, process: subprocess.Popen, *, framing: str = "line", timeout: float = 90, stderr=None, secrets=(), lease=None, local_group=False):
        self.process = process
        self.lease = lease
        self._local_group = local_group
        self._close_lock = threading.Lock()
        self._request_lock = threading.Lock()
        self.framing = framing
        self.timeout = float(timeout or 90)
        self._stderr = stderr
        self._secrets = [str(v) for v in secrets if v]
        self._id = 0
        self._inbox: queue.Queue = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        try:
            self._initialize()
        except Exception:
            self.close()
            raise

    @classmethod
    def open(cls, service: dict, credentials: dict, *, timeout: float | None = None) -> "StdioConnection":
        config = service.get("config") or {}
        command = config.get("command")
        if not command:
            raise McpError("企业登记里缺少启动命令")
        if isinstance(command, str):
            argv = [command, *list(config.get("args") or [])]
        else:
            argv = list(command) + list(config.get("args") or [])
        lease = None
        local_dir = service.get("_local_sealed_dir")
        options = {}
        limit = min(120, max(1, float(timeout or config.get("timeout") or 90)))
        if local_dir:
            local_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            from pulla.container.local_sandbox import sandbox_command, tool_env
            env = tool_env(local_dir)
            env.pop("HOME", None)
            argv = sandbox_command(argv, writable=[local_dir], network=True, loopback=True)
            for field in service.get("auth_schema") or []:
                key = field["key"]
                if key in credentials:
                    env[field.get("env") or key] = str(credentials[key])
            options["cwd"] = local_dir
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options["start_new_session"] = True
        else:
            env = _env_from_schema(service, credentials)
        if not local_dir and service.get("_data_dir"):
            from pulla.container.docker import manager_for
            env, forwarded = _docker_stdio_env(env)
            argv, lease = manager_for(service["_data_dir"]).managed_command(service["_actor"], argv, forwarded)
        err = tempfile.TemporaryFile()
        try:
            process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=err,
                env=env, **options,
            )
        except OSError as exc:
            if lease: lease.close()
            err.close()
            raise McpError(f"无法启动 MCP 服务：{exc.strerror or exc.__class__.__name__}") from None
        return cls(
            process,
            framing=str(config.get("framing") or "line"),
            timeout=limit, local_group=bool(local_dir),
            stderr=err,
            lease=lease,
            secrets=list((credentials or {}).values()),
        )

    def _initialize(self):
        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pulla", "version": "0.1.0"},
            },
        )
        self.notify("notifications/initialized")

    def list_tools(self) -> list[dict]:
        return _list_all_tools(self.request)

    def call(self, name: str, arguments: dict | None = None) -> Any:
        return self.request("tools/call", {"name": name, "arguments": dict(arguments or {})})

    def close(self) -> None:
        with self._close_lock:
            self._shutdown()

    def _shutdown(self):
        if self._local_group:
            from pulla.work.sealed_runner import _kill_process_tree
            _kill_process_tree(self.process)
            self._local_group = False
            self.process.wait(timeout=5)
            if self.process.stdin:
                self.process.stdin.close()
        if self.lease:
            self.lease.close()
            self.lease = None
        if self.process.poll() is None:
            try:
                if self.process.stdin:
                    self.process.stdin.close()
            except Exception:
                pass
            try:
                self.process.terminate()
                self.process.wait(timeout=2)
            except Exception:
                self.process.kill()
        if self._stderr is not None:
            try:
                self._stderr.close()
            except Exception:
                pass
            self._stderr = None

    def notify(self, method: str, params: dict | None = None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict | None = None) -> dict:
        from pulla.execution import check_active, register_abort
        check_active()
        register_abort(self.close)
        with self._request_lock:
            check_active()
            if not self._local_group:
                return self._request(method, params)
            # Bound writes too when a child stops consuming stdin.
            timer = threading.Timer(self.timeout, self.close)
            timer.daemon = True
            timer.start()
            try:
                return self._request(method, params)
            finally:
                timer.cancel()

    def _request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        message_id = self._id
        self._send({"jsonrpc": "2.0", "id": message_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpError(f"MCP 服务 {int(self.timeout)} 秒内没有响应 {method}")
            try:
                message = self._inbox.get(timeout=remaining)
            except queue.Empty:
                raise McpError(f"MCP 服务 {int(self.timeout)} 秒内没有响应 {method}") from None
            if message is _EOF:
                self._inbox.put(_EOF)
                raise McpError(self._exit_reason())
            if isinstance(message, McpError):
                raise message
            if isinstance(message, Exception):
                raise McpError(f"MCP 输出无法解析：{message.__class__.__name__}")
            if "method" in message and "id" in message and message.get("id") != message_id:
                # Server-initiated request (ping, roots/list ...). Answer minimally.
                reply = {"jsonrpc": "2.0", "id": message["id"]}
                if message.get("method") == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "not supported"}
                try:
                    self._send(reply)
                except McpError:
                    pass
                continue
            if message.get("id") == message_id:
                return _rpc_result(method, message, self._secrets)

    def _exit_reason(self) -> str:
        code = self.process.poll()
        tail = ""
        if self._stderr is not None:
            try:
                self._stderr.flush()
                length = self._stderr.seek(0, os.SEEK_END)
                self._stderr.seek(max(0, length - 2000))
                raw = self._stderr.read(2000).decode("utf-8", errors="replace").strip()
                lines = [line for line in raw.splitlines() if line.strip()]
                tail = lines[-1][:300] if lines else ""
            except Exception:
                tail = ""
        reason = "MCP 进程已结束" + (f"（退出码 {code}）" if code is not None else "")
        if tail:
            reason += f"：{_redact(tail, self._secrets)}"
        return reason

    def _send(self, payload: dict):
        if not self.process.stdin:
            raise McpError("MCP 进程没有标准输入")
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.framing == "content-length":
            data = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
        else:
            data = raw + b"\n"
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise McpError(self._exit_reason() if self.process.poll() is not None else "无法写入 MCP 进程") from None

    def _read_loop(self):
        stream = self.process.stdout
        if not stream:
            self._inbox.put(_EOF)
            return
        try:
            while True:
                line = stream.readline(MAX_MCP_MESSAGE_BYTES + 2)
                if not line:
                    break
                if len(line.rstrip(b"\r\n")) > MAX_MCP_MESSAGE_BYTES:
                    raise McpError("MCP 回执超过 16 MiB")
                text = line.strip()
                if not text:
                    continue
                if text.lower().startswith(b"content-length:"):
                    length = int(text.split(b":", 1)[1].strip())
                    if not 0 <= length <= MAX_MCP_MESSAGE_BYTES:
                        raise McpError("MCP 回执超过 16 MiB 或长度无效")
                    header_bytes = len(line)
                    while True:  # skip remaining headers up to the blank line
                        extra = stream.readline(65537)
                        header_bytes += len(extra)
                        if header_bytes > 65536:
                            raise McpError("MCP 消息头过长")
                        if not extra or not extra.strip():
                            break
                    body = stream.read(length)
                    try:
                        self._inbox.put(json.loads(body.decode("utf-8")))
                    except ValueError as exc:
                        self._inbox.put(exc)
                    continue
                if not text.startswith(b"{"):
                    continue  # stray log line on stdout
                try:
                    self._inbox.put(json.loads(text.decode("utf-8")))
                except ValueError as exc:
                    self._inbox.put(exc)
        except McpError as exc:
            self._inbox.put(exc)
        except (OSError, ValueError) as exc:
            self._inbox.put(exc)
        self._inbox.put(_EOF)


def _rpc_result(method, message, secrets):
    if isinstance(message, HttpReply):
        return message
    if "error" in message:
        if method == "tools/call":
            return message
        raise McpError(_redact(_error_text(message["error"]), secrets))
    return message.get("result", message if method == "tools/call" else {})


class HttpConnection:
    def __init__(self, url: str, headers: dict[str, str], timeout: float = 90, secrets=(), *, handlers=None):
        self._request_lock = threading.Lock()
        self.url = url
        self.handlers = handlers
        self.headers = dict(headers)
        self.timeout = timeout
        self._secrets = [str(v) for v in secrets if v]
        self._id = 0
        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pulla", "version": "0.1.0"},
            },
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    @classmethod
    def open(cls, service: dict, credentials: dict, *, timeout: float | None = None) -> "HttpConnection":
        config = service.get("config") or {}
        url = config.get("url")
        if not url:
            raise McpError("企业登记里缺少 HTTP 地址")
        from pulla.work.connector_policy import transport_handlers, transport_url
        handlers = None
        if config.get("connector_transport") or service.get("connector_only"):
            transport_url(url, [urlsplit(url).hostname], "MCP", allow_http=config.get("allow_insecure_http"))
            handlers = transport_handlers(config.get("skip_tls_verify"))
        return cls(
            url,
            _headers_from_schema(service, credentials),
            handlers=handlers,
            timeout=timeout or float(config.get("timeout") or 90),
            secrets=list((credentials or {}).values()),
        )

    def list_tools(self) -> list[dict]:
        return _list_all_tools(self.request)

    def call(self, name: str, arguments: dict | None = None) -> Any:
        return self.request("tools/call", {"name": name, "arguments": dict(arguments or {})})

    def close(self) -> None:
        return None

    def request(self, method: str, params: dict | None = None) -> dict:
        from pulla.execution import check_active, register_abort
        check_active()
        register_abort(self.close)
        with self._request_lock:
            check_active()
            return self._request(method, params)

    def _request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        message = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        return _rpc_result(method, message, self._secrets)

    def _post(self, payload: dict) -> dict:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=self.headers,
        )
        try:
            from pulla.work.connector_policy import transport_handlers
            opener = urllib.request.build_opener(*(self.handlers or transport_handlers(False)))
            with opener.open(request, timeout=self.timeout) as response:
                ctype = response.headers.get("content-type", "")
                session_id = response.headers.get("mcp-session-id")
                if session_id:
                    self.headers["mcp-session-id"] = session_id
                if "text/event-stream" in ctype:
                    return _sse_result(response, payload.get("id"))
                if payload["method"] == "tools/call":
                    reply = HttpReply(response, MAX_MCP_MESSAGE_BYTES)
                    envelope = reply.raw
                    if (isinstance(envelope, dict) and envelope.get("jsonrpc") == "2.0"
                            and envelope.get("id") == payload["id"] and "result" in envelope and "error" not in envelope):
                        # Expose the protocol result to callers, retaining the actual
                        # response bytes and HTTP status for the work-order artifact.
                        reply.raw = envelope["result"]
                        reply.rpc_result = True
                    return reply
                raw_bytes = response.read(MAX_MCP_MESSAGE_BYTES + 1)
                if len(raw_bytes) > MAX_MCP_MESSAGE_BYTES:
                    raise McpError("MCP 响应超过 16 MiB")
                raw = raw_bytes.decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                if payload["method"] == "tools/call":
                    return HttpReply(exc, MAX_MCP_MESSAGE_BYTES)
            raise McpError(f"MCP 接口返回 HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            detail = reason.__class__.__name__ if isinstance(reason, Exception) else str(reason or "")
            raise McpError(f"无法连接 MCP 服务（{_redact(detail, self._secrets)}）") from None
        except (TimeoutError, OSError) as exc:
            raise McpError(f"MCP 服务 {int(self.timeout)} 秒内没有响应（{exc.__class__.__name__}）") from None
        return json.loads(raw) if raw.strip() else {}


def _sse_events(stream):
    data, kind, size = [], "message", 0
    while line := stream.readline(MAX_MCP_MESSAGE_BYTES + 1):
        size += len(line)
        if size > MAX_MCP_MESSAGE_BYTES:
            raise McpError("MCP SSE 事件超过 16 MiB")
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield kind, "\n".join(data)
            kind, data, size = "message", [], 0
        elif line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


def _sse_result(stream, request_id):
    if request_id is None:
        return {}
    for kind, data in _sse_events(stream):
        if kind == "message":
            message = json.loads(data)
            if message.get("id") == request_id and ("result" in message or "error" in message):
                return message
    raise McpError("MCP SSE 连接在返回结果前关闭")


class SseConnection(HttpConnection):
    """Legacy MCP SSE uses a persistent GET and a separate same-origin POST endpoint."""

    def __init__(self, url, headers, timeout=90, secrets=(), *, handlers=None):
        from pulla.execution import register_abort
        from pulla.work.connector_policy import transport_handlers
        self.opener = urllib.request.build_opener(*(handlers or transport_handlers(False)))
        self.stream = self.opener.open(urllib.request.Request(url, headers={**headers, "accept": "text/event-stream"}), timeout=timeout)
        register_abort(self.close)
        try:
            for kind, path in _sse_events(self.stream):
                if kind == "endpoint":
                    target = urlsplit(urljoin(url, path))
                    origin = urlsplit(url)
                    if ((target.scheme, target.netloc) != (origin.scheme, origin.netloc) or target.fragment
                            or target.username is not None):
                        raise McpError("MCP SSE 返回了不同来源的提交地址")
                    self.endpoint = target.geturl()
                    break
            else:
                raise McpError("MCP SSE 未返回提交地址")
            super().__init__(url, headers, timeout, secrets, handlers=handlers)
        except BaseException:
            self.close()
            raise

    def _post(self, payload):
        req = urllib.request.Request(self.endpoint, data=json.dumps(payload).encode(), headers=self.headers)
        try:
            with self.opener.open(req, timeout=self.timeout):
                pass
        except urllib.error.HTTPError as exc:
            with exc:
                if payload["method"] == "tools/call":
                    return HttpReply(exc, MAX_MCP_MESSAGE_BYTES)
            raise McpError(f"MCP 接口返回 HTTP {exc.code}") from None
        return _sse_result(self.stream, payload.get("id"))

    def close(self):
        self.stream.close()


def _from_sse(raw: str) -> dict:
    # Each SSE event carries one JSON-RPC message; keep the last response.
    found: dict = {}
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        data_lines = [line[5:].lstrip() for line in block.splitlines() if line.startswith("data:")]
        if not data_lines:
            continue
        try:
            message = json.loads("\n".join(data_lines))
        except ValueError:
            continue
        if isinstance(message, dict) and ("result" in message or "error" in message):
            found = message
    return found


_EOF = object()
PROTOCOL_VERSION = "2024-11-05"


def _list_all_tools(request) -> list[dict]:
    tools: list[dict] = []
    cursor = None
    for _ in range(50):  # follow pagination, bounded
        result = request("tools/list", {"cursor": cursor} if cursor else {})
        tools.extend(item for item in (result.get("tools") or []) if isinstance(item, dict))
        cursor = result.get("nextCursor")
        if not cursor:
            break
    return tools


def _error_text(error) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "MCP 返回错误")
    return str(error)


def _redact(text: str, secrets) -> str:
    text = str(text or "")
    for value in secrets or []:
        value = str(value)
        if len(value) >= 4:
            text = text.replace(value, "***")
    return text


def probe(open_connection, service: dict, credentials: dict) -> dict:
    """Open a connection, list tools, close. Never raises; returns a health record."""
    started = time.monotonic()
    connection = None
    try:
        connection = open_connection(service, credentials)
        tools = connection.list_tools()
        return {
            "ok": True,
            "status": "ok",
            "tools": tools,
            "tool_count": len(tools),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "error": "",
        }
    except McpError as exc:
        error = _redact(str(exc), list((credentials or {}).values()))
    except Exception as exc:  # noqa: BLE001 — a probe must never crash the API
        error = f"连接失败（{exc.__class__.__name__}）"
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return {
        "ok": False,
        "status": "down",
        "tools": [],
        "tool_count": 0,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "error": error,
    }
