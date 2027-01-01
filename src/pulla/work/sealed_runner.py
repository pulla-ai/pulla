"""Version-bound platform handlers. Employee sessions only receive previews and receipts."""

from __future__ import annotations

import ast
import base64
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from http.cookiejar import CookieJar
import json
import time
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from pulla.work.connector_policy import AUTH_HEADER, transport_handlers, transport_url
from pulla.work.connector_worker import LOG_LIMIT
from pulla.work.connector_slots import slot_key
from pulla.work.errors import Conflict, MissingPersonalCredentials, NotDispatched
from pulla.network import HttpReply
from pulla.work.pack import ActionResult
from pulla.work import connector_cache, connector_files, connector_requests, parameters
from pulla.work.hashing import fingerprint

SLOT_NAME = parameters.NAME
DRIVERS = {"demo_finance", "http_declarative", "mcp_sealed", "python_isolated"}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
BINDING_SOURCES = {"scope", "proposal", "slot_data", "slot_files", "const"}
MAX_RPC_CALLS = 100
MAX_RESPONSE_BYTES = connector_files.MAX_TOTAL_BYTES
MAX_SLOT_FILE_BYTES = connector_files.MAX_FILE_BYTES


class _Reply(dict):
    """The provider payload and optional wire bytes, separate from transport metadata."""

    def __init__(self, raw, *, http_status=None, body=None, mime="application/json", filename=None, binary=False, truncated=False, source=None):
        super().__init__(raw if isinstance(raw, dict) else {"result": raw})
        self.raw = raw
        self.http_status = http_status
        self.body = body
        self.mime = mime
        self.filename = filename
        self.binary = binary
        self.truncated = truncated
        self.source = source


def _open_response(opener, request, timeout):
    """urllib exposes a received non-2xx response as a readable HTTPError."""
    try:
        return opener.open(request, timeout=timeout)
    except HTTPError as response:
        return response


_INVOKED = ContextVar("pulla_invoked", default=None)


def _mark_invoked():
    if (marker := _INVOKED.get()) is not None:
        marker.set()


_OUTPUT = ContextVar("pulla_connector_output", default=None)

_BLOB_READER: ContextVar[Callable[[str], bytes] | None] = ContextVar("pulla_sealed_blob_reader", default=None)
_INLINE_SLOT_FILES: ContextVar[dict[str, dict[str, bytes]] | None] = ContextVar(
    "pulla_sealed_inline_slot_files", default=None
)
_RECONCILE_TARGET: ContextVar[dict[str, Any] | None] = ContextVar("pulla_reconcile_target", default=None)
_DISPATCH_BASE: ContextVar[tuple[object, str | None] | None] = ContextVar("pulla_dispatch_base", default=None)
_CALLBACK_CONTEXT: ContextVar[dict[str, str] | None] = ContextVar("pulla_callback_context", default=None)


def _active_callback_token() -> str:
    ctx = _CALLBACK_CONTEXT.get()
    return str(ctx.get("token") or "") if isinstance(ctx, dict) else ""


def host_python_isolated_allowed(environ=None) -> bool:
    """Return whether python_isolated is allowed to run on the host in local mode.

    Precedence: PULLA_ALLOW_HOST_PYTHON_ISOLATED env > ~/.pulla/config.json > default (True).
    """
    env = os.environ if environ is None else environ
    raw = (env.get("PULLA_ALLOW_HOST_PYTHON_ISOLATED") or "").strip().lower()
    if raw in {"0", "false", "off", "no"}:
        return False
    if raw in {"1", "true", "on", "yes"}:
        return True
    pulla_home = Path(env.get("PULLA_HOME") or (Path.home() / ".pulla")).expanduser()
    cfg_file = pulla_home / "config.json"
    if cfg_file.is_file():
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict) and isinstance(cfg.get("allow_host_python_isolated"), bool):
                return cfg["allow_host_python_isolated"]
        except (OSError, ValueError):
            pass
    return True


def _classify_transport_error(exc: Exception, credentials: dict) -> str:
    import ssl
    reason = getattr(exc, "reason", exc)
    if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
        return "请求超时，可检查目标接口是否慢响应或适当调大 timeout_seconds"
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
        return "TLS 证书校验失败（如为内网自签证书，可在系统配置中开启 skip_tls_verify）"
    if isinstance(reason, ssl.SSLError):
        return f"TLS 握手失败（{_redact(str(reason), credentials)[:200]}）"
    detail = _redact(str(reason or exc), credentials)[:240]
    return detail or "系统对接接口未返回有效回执"


def _clean_host_python_env(tmpdir: str) -> dict[str, str]:
    clean = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "TMPDIR": tmpdir,
        "TMP": tmpdir,
        "TEMP": tmpdir,
    }
    if os.name == "nt":
        clean.update(USERPROFILE=tmpdir, LOCALAPPDATA=tmpdir, APPDATA=tmpdir)
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
            val = os.environ.get(key)
            if val:
                clean[key] = val
    else:
        clean["PATH"] = "/usr/bin:/bin"
        clean["LANG"] = "C.UTF-8"
    return clean


_HOST_RLIMIT_PRELUDE = (
    "import os as _os, sys as _sys\n"
    "if _os.name != 'nt':\n"
    "    try:\n"
    "        import resource as _res\n"
    "        _res.setrlimit(_res.RLIMIT_FSIZE, (16777216, 16777216))\n"
    "        if _sys.platform.startswith('linux'):\n"
    "            _res.setrlimit(_res.RLIMIT_AS, (1073741824, 1073741824))\n"
    "    except Exception:\n"
    "        pass\n"
)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    import signal

    try:
        if os.name == "nt":
            proc.kill()  # The launcher owns a kill-on-close Windows Job.
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class _PythonExecContext:
    """Context manager yielding (base_cmd, popen_kwargs, kill_fn) for docker or host python_isolated."""

    def __init__(self, *, mode: str):
        self.mode = mode
        self._tmpdir = None
        self.docker_cmd: list[str] = []
        self.container_name: str = ""

    def __enter__(self):
        import tempfile
        import uuid
        from pulla.container.docker import DockerConfig

        if self.mode == "local":
            if not host_python_isolated_allowed():
                raise Conflict(
                    "隔离 Python 处理器（python_isolated）在本地模式已被关闭（PULLA_ALLOW_HOST_PYTHON_ISOLATED=0）；"
                    "请启用该开关、改用 HTTP/MCP 连接器，或切换到 Docker 模式"
                )
            self._tmpdir = tempfile.TemporaryDirectory(prefix="pulla-py-isolated-")
            tmpdir = self._tmpdir.name
            popen_kw: dict[str, Any] = {
                "cwd": tmpdir,
                "env": _clean_host_python_env(tmpdir),
                "encoding": "utf-8",
            }
            if os.name == "nt":
                popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            else:
                popen_kw["start_new_session"] = True
            from pulla.container.local_sandbox import sandbox_command
            cmd = sandbox_command([sys.executable, "-I"], writable=[Path(tmpdir).resolve()])
            return cmd, popen_kw, _kill_process_tree

        config = DockerConfig.from_env()
        if not config.bin:
            raise Conflict("隔离 Python 处理器需要可用的 Docker 运行时")
        self.container_name = "pulla-sealed-" + uuid.uuid4().hex
        cmd = [config.bin]
        if config.context:
            cmd.extend(["--context", config.context])
        self.docker_cmd = cmd
        base_docker = [
            *cmd,
            "run",
            "--name",
            self.container_name,
            "--rm",
            "-i",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=48",
            "--memory=384m",
            "--cpus=1",
            "--user=65534:65534",
            "--ulimit",
            "fsize=1048576:1048576",
            "--entrypoint",
            "python3",
            os.getenv("PULLA_SEALED_IMAGE") or config.image,
            "-I",
        ]

        def _kill_docker(proc: subprocess.Popen) -> None:
            try:
                proc.kill()
            except Exception:
                pass
            subprocess.run([*self.docker_cmd, "rm", "-f", self.container_name], capture_output=True, timeout=10)

        return base_docker, {"encoding": "utf-8"}, _kill_docker

    def __exit__(self, exc_type, exc, tb):
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None


_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.-]*)\}")
_TEMPLATE_TOKEN_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.-]*)\}|\{\{\s*callback_url\s*\}\}")


def _interpolate_template(
    template: str,
    data: dict,
    credentials: dict,
    request_id: str | None,
    *,
    url_encode: bool = False,
    optional=frozenset(),
    callback_url: str | None = None,
) -> tuple[str, set[str]]:
    """Safely interpolate `${param}`, `${request}`, `${cred.key}`, and async `{{callback_url}}` placeholders."""
    used_params: set[str] = set()

    def replace(match: re.Match) -> str:
        expr = match.group(1)
        if expr is None:
            if callback_url is None:
                return match.group(0)
            return quote(callback_url, safe="") if url_encode else callback_url
        if expr == "callback_url" and callback_url is not None:
            return quote(callback_url, safe="") if url_encode else callback_url
        if expr.startswith("cred."):
            ckey = expr[5:]
            if ckey not in credentials:
                raise ValueError(f"命名凭证槽缺少所需字段：{ckey}")
            val = str(credentials[ckey])
            return quote(val, safe="") if url_encode else val
        if expr == "request":
            if not request_id:
                raise ValueError("缺少幂等请求标识 request")
            used_params.add("request")
            val = str(request_id)
            return quote(val, safe="") if url_encode else val
        if expr in data and data[expr] is not None:
            used_params.add(expr)
            value = data[expr]
            val = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            return quote(val, safe="") if url_encode else val
        if expr in optional:
            return ""
        raise ValueError(f"封印接口模板缺少参数：{expr}")

    return _TEMPLATE_TOKEN_RE.sub(replace, str(template)), used_params


def _render_json(value, data, credentials, request_id, optional=frozenset(), *, callback_url: str | None = None):
    """An exact placeholder retains its JSON type, including inside nested structures."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            ref = _PLACEHOLDER_RE.fullmatch(item) if isinstance(item, str) else None
            if ref and ref[1] in optional and ref[1] not in data:
                continue
            result[key] = _render_json(item, data, credentials, request_id, optional, callback_url=callback_url)
        return result
    if isinstance(value, list):
        return [_render_json(v, data, credentials, request_id, optional, callback_url=callback_url) for v in value]
    if isinstance(value, str):
        match = _PLACEHOLDER_RE.fullmatch(value)
        if match and match[1] in data:
            return data[match[1]]
        if match and match[1] in optional:
            return None
        return _interpolate_template(value, data, credentials, request_id, optional=optional, callback_url=callback_url)[0]
    return value


def _fn_arg_count(source: str, phase: str) -> int:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == phase:
            return len(node.args.args)
    return 0


def validate(spec, *, pending_base=False):
    if not isinstance(spec, dict):
        raise ValueError(
            'spec 必须是 JSON 对象（不能是字符串），例如 {"driver":"http_declarative","kind":"action","allowed_hosts":["api.example.com"],"test":{"execute":"https://api.example.com/..."}}'
        )
    if spec.get("driver") not in DRIVERS:
        raise ValueError(f"请选择有效的封印驱动 driver（支持：{' / '.join(sorted(DRIVERS))}）")
    if spec.get("kind") not in {"capture", "action"}:
        raise ValueError("封印类型 kind 应为 capture 或 action")
    if spec.get("credential_slot") is not None:
        if not isinstance(spec["credential_slot"], str) or (
            spec["credential_slot"] and (not SLOT_NAME.fullmatch(spec["credential_slot"]) or "--actor--" in spec["credential_slot"])
        ):
            raise ValueError("credential_slot 应为有效的凭证槽名称字符串")
    spec = dict(spec)
    timeout = spec.get("timeout_seconds", 25)
    if type(timeout) is not int or not 5 <= timeout <= 120:
        raise ValueError("timeout_seconds 应为 5 到 120 的整数秒")
    if any(type(spec.get(flag, False)) is not bool for flag in ("allow_insecure_http", "skip_tls_verify")):
        raise ValueError("网络开关应为布尔值")
    if "param_schema" in spec:
        spec["param_schema"] = parameters.schema(spec["param_schema"])
        spec["parameters"] = [field["name"] for field in spec["param_schema"]]
    params = spec.get("parameters", [])
    if not isinstance(params, list) or not all(
        isinstance(p, str) and SLOT_NAME.fullmatch(p) and p != "request" for p in params
    ):
        raise ValueError("parameters 应为允许传出的参数名字符串数组（不能包含保留字段 request）")
    reads_slots = spec.get("reads_slots", [])
    if not isinstance(reads_slots, list) or not all(
        isinstance(s, str) and SLOT_NAME.fullmatch(s) for s in reads_slots
    ):
        raise ValueError("reads_slots 应为有效的前序步骤标识字符串列表")
    bindings = spec.get("input_bindings", {})
    if not isinstance(bindings, dict):
        raise ValueError('input_bindings 应为参数映射对象，例如 {"param":{"from":"scope","key":"id"}}')
    for param_name, rule in bindings.items():
        if not isinstance(param_name, str) or not SLOT_NAME.fullmatch(param_name) or param_name == "request":
            raise ValueError(f"input_bindings 参数名无效：{param_name}")
        if not isinstance(rule, dict) or not isinstance(rule.get("from"), str) or rule["from"] not in BINDING_SOURCES:
            allowed = BINDING_SOURCES
            raise ValueError(f"参数 {param_name} 的来源类型无效（支持：{', '.join(sorted(allowed))}）")
        if "locked" in rule and type(rule["locked"]) is not bool:
            raise ValueError(f"参数 {param_name} 的 locked 开关应为布尔值")
        if rule["from"] in {"scope", "proposal"} and "key" in rule and not isinstance(rule["key"], str):
            raise ValueError(f"参数 {param_name} 的来源字段 key 应为字符串")
        if rule["from"] in {"slot_data", "slot_files"}:
            if "handler" in rule and (not isinstance(rule["handler"], str) or not rule["handler"].strip()):
                raise ValueError(f"参数 {param_name} 的来源能力 handler 应为非空字符串")
            slot_id = str(rule.get("slot") or "").strip()
            if not SLOT_NAME.fullmatch(slot_id):
                raise ValueError(f"参数 {param_name} 需要有效的前序步骤标识 slot")
    if "param_schema" in spec:
        fields = {f["name"]: f for f in spec["param_schema"]}
        bindings = {k: dict(rule) for k, rule in bindings.items()}
        spec["input_bindings"] = bindings
        for name, rule in bindings.items():
            if name not in fields:
                raise ValueError(f"请为已声明的参数选择入参来源：{name}")
            if rule["from"] == "slot_data" and fields[name]["type"] == "file":
                raise ValueError(f"文件参数 {name} 不支持 slot_data，请绑定 slot_files")
            if rule["from"] == "slot_files" and fields[name]["type"] not in {"file", "string"}:
                raise ValueError(f"{name} 只有文件或文本入参可以绑定前序文件")
            if rule["from"] == "const":
                typed = parameters.normalize([fields[name]], {name: rule.get("value")})
                rule["value"] = typed.get(name)
    headers = spec.get("headers")
    if headers is not None:
        if not isinstance(headers, dict) or not all(
            isinstance(k, str) and k.strip() and isinstance(v, str) for k, v in headers.items()
        ):
            raise ValueError("headers 应为字符串键值对")
    if spec.get("method") is not None and str(spec["method"]).upper() not in HTTP_METHODS:
        raise ValueError("HTTP 方法仅支持 GET/POST/PUT/PATCH/DELETE")
    if spec.get("methods") is not None:
        if not isinstance(spec["methods"], dict) or not all(
            str(v).upper() in HTTP_METHODS for v in spec["methods"].values()
        ):
            raise ValueError("methods 应指定合法的 HTTP 方法")
        if str(spec["methods"].get("reconcile", "GET")).upper() not in {"GET", "POST"}:
            raise ValueError("只读对账应使用 GET 或查询用 POST")
    allowed_mcp = spec.get("allowed_mcp_tools")
    if allowed_mcp is not None:
        if not isinstance(allowed_mcp, list) or not all(
            isinstance(item, str) and "." in item and all(item.split(".", 1)) for item in allowed_mcp
        ):
            raise ValueError("allowed_mcp_tools 应为 service.tool 列表")

    if (spec["driver"] == "http_declarative" or spec.get("connector_tool")) and spec["kind"] == "action":
        spec.setdefault("sync_receipt", True)
    driver = spec["driver"]
    sync_receipt = bool(spec.get("sync_receipt"))
    phases = (
        ["capture"]
        if spec["kind"] == "capture"
        else (["execute"] if sync_receipt else ["execute", "reconcile"])
    )
    if driver == "python_isolated":
        source = spec.get("source", "")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("python_isolated 驱动必须提供 Python 源码字符串 source")
        try:
            tree = ast.parse(source, "source")
            if spec.get("common_source"):
                ast.parse(spec["common_source"], "common_source")
        except SyntaxError as exc:
            raise ValueError(f"Python SyntaxError ({exc.filename or 'source'}, 第 {exc.lineno} 行)：{exc.msg}") from None
        cases = spec.get("contract_cases", [])
        if not isinstance(cases, list):
            raise ValueError("contract_cases 应为契约样例数组")
        for case in cases:
            if (
                not isinstance(case, dict)
                or case.get("phase") not in phases + ["prepare", "reconcile"]
                or not isinstance(case.get("input"), dict)
                or not isinstance(case.get("expect"), dict)
                or not case["expect"]
            ):
                raise ValueError("契约样例须指定 phase、input 和期望字段 expect")
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        if not set(phases + (["prepare"] if spec["kind"] == "action" and "param_schema" not in spec else [])) <= names:
            raise ValueError("Python 包缺少对应的契约函数")
        if spec.get("allowed_hosts") is not None:
            hosts = spec.get("allowed_hosts")
            if not isinstance(hosts, list) or not all(isinstance(h, str) and h.strip() for h in hosts):
                raise ValueError("allowed_hosts 应为允许访问的主机名列表")
    if driver == "http_declarative" or spec.get("transport"):
        transport = spec.get("transport") if "transport" in spec and spec.get("transport") is not None else spec
        if not isinstance(transport, dict):
            raise ValueError('transport 应为对象（含 allowed_hosts、test、prod），不能是字符串')
        hosts = transport.get("allowed_hosts")
        if (
            not isinstance(hosts, list)
            or (not hosts and not pending_base)
            or not all(isinstance(host, str) and host for host in hosts)
        ):
            raise ValueError("请明确列出允许访问的主机名 allowed_hosts（非空字符串数组）")
        test_cfg = transport.get("test")
        if test_cfg is not None and not isinstance(test_cfg, dict):
            raise ValueError('test 应为阶段 URL 映射对象，例如 {"capture":"https://..."} 或 {"execute":"https://..."}')
        prod_cfg = transport.get("prod")
        if prod_cfg is not None and not isinstance(prod_cfg, dict):
            raise ValueError('prod 应为阶段 URL 映射对象，例如 {"execute":"https://..."}')
        for phase in phases:
            test_url = (test_cfg or {}).get(phase)
            if test_url or not pending_base:
                transport_url(test_url, hosts, f"test.{phase}", allow_http=spec.get("allow_insecure_http"))
            prod_url = (prod_cfg or {}).get(phase)
            if prod_url:
                transport_url(prod_url, hosts, f"prod.{phase}", allow_http=spec.get("allow_insecure_http"))
        # Validate optional reconcile URL if provided even when sync_receipt=True.
        for env, cfg in (("test", test_cfg), ("prod", prod_cfg)):
            extra_rec = (cfg or {}).get("reconcile")
            if extra_rec:
                transport_url(extra_rec, hosts, f"{env}.reconcile", allow_http=spec.get("allow_insecure_http"))
    if driver == "mcp_sealed":
        if "mcp_arg_map" in spec and not isinstance(spec["mcp_arg_map"], dict):
            raise ValueError("MCP 原生参数映射应为对象")
        required = phases if spec.get("connector_tool") or "sync_receipt" in spec else (["capture"] if spec["kind"] == "capture" else ["execute"])
        if not isinstance(spec.get("service"), str) or not spec.get("service") or not all(
            isinstance(spec.get(phase), str) and spec.get(phase) for phase in required
        ):
            raise ValueError("mcp_sealed 需指定企业服务名 service 及对应的工具名字符串")
    return spec


def _request_credentials(credentials, headers):
    """Only explicit authentication headers supply extra credentials for request logs."""
    hidden = dict(credentials)
    for key, value in headers.items():
        if AUTH_HEADER.fullmatch(key):
            hidden[("header", key)] = value
            scheme, _, token = str(value).partition(" ")
            if scheme.lower() in {"bearer", "basic"} and token:
                hidden[("scheme", key)] = token
    return hidden


def _redact(value, credentials):
    secrets = {str(v) for v in credentials.values() if v}
    cb_token = _active_callback_token()
    if cb_token:
        secrets.add(cb_token)
    if not secrets:
        return value
    for secret in tuple(secrets):
        secrets.update((quote(secret, safe=""), quote_plus(secret), json.dumps(secret, ensure_ascii=False)[1:-1]))
    ordered = sorted(secrets, key=len, reverse=True)

    def clean(item):
        if isinstance(item, dict):
            return {clean(key): clean(v) for key, v in item.items()}
        if isinstance(item, list):
            return [clean(v) for v in item]
        if isinstance(item, str):
            for secret in ordered:
                item = item.replace(secret, "[已隐藏]")
        return item
    return clean(value)


class SealedHandler:
    def __init__(self, spec, *, environment, secrets, mcp, service_snapshot=None, local_call=None):
        self.local_call = local_call
        self.spec = validate(spec)
        self.environment = environment
        self.secrets = secrets
        self.mcp = mcp
        self.service_snapshot = service_snapshot
        self.production_base = None
        self.request_log = None
        self.diagnostics = None
        self._trial_signatures = []

    def _record_request(self, method, url, payload, credentials):
        if self.request_log is None:
            return
        hidden = {**credentials, **dict(enumerate(self._trial_signatures))}
        parts = urlsplit(url)
        params = parse_qsl(parts.query, keep_blank_values=True)
        target = parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query=urlencode(params), fragment="").geturl()
        entry = {"method": method, "url": target}
        if params:
            entry["params"] = dict(params)
        if payload is not None:
            entry["payload"] = payload
        entry = _redact(entry, hidden)
        entry.update(status_code=None, latency_ms=None)
        self.request_log.append(entry)
        return entry

    @staticmethod
    @contextmanager
    def blob_context(
        blob_reader: Callable[[str], bytes] | None = None,
        inline_slot_files: dict[str, dict[str, bytes]] | None = None, *, output=None,
    ):
        t1 = _BLOB_READER.set(blob_reader)
        t2 = _INLINE_SLOT_FILES.set(inline_slot_files)
        t3 = _OUTPUT.set(output)
        try:
            yield
        finally:
            _BLOB_READER.reset(t1)
            _INLINE_SLOT_FILES.reset(t2)
            _OUTPUT.reset(t3)

    @staticmethod
    @contextmanager
    def callback_context(url: str = "", token: str = ""):
        tok = _CALLBACK_CONTEXT.set({"url": str(url or ""), "token": str(token or "")})
        try:
            yield
        finally:
            _CALLBACK_CONTEXT.reset(tok)

    def _async_callback_info(self, phase: str) -> tuple[str | None, str]:
        if phase != "execute" or self.spec.get("kind") != "action" or self.spec.get("sync_receipt") is not False:
            return None, ""
        ctx = _CALLBACK_CONTEXT.get() or {}
        return str(ctx.get("url") or ""), str(ctx.get("token") or "")

    def _output(self):
        expected = self.spec.get("output_files") or ([self.spec["output_file"]] if self.spec.get("output_file") else [])
        step, files = _OUTPUT.get() or ("output", expected)
        if len(files) > 1 and self.spec.get("output_file") in files:
            files = [self.spec["output_file"]]
        return step, files

    def check_environment(self, *, actor=None):
        values = self.shared_credentials() if actor is None else self.credentials(actor=actor)
        if self.spec["driver"] == "http_declarative" or self.spec.get("transport"):
            config = self.spec.get("transport") or self.spec
            self._http_url(config, "execute" if self.spec["kind"] == "action" else "capture")
            if self.spec["kind"] == "action" and not self.spec.get("sync_receipt"):
                self._http_url(config, "reconcile")
        return values

    @contextmanager
    def pin_dispatch(self):
        # Handlers are shared between orders. Resolve the live base once per dispatch,
        # before fingerprint validation, without changing another request's handler.
        spec = self.spec
        relative = spec.get("relative_endpoint") or spec.get("relative_reconcile_endpoint")
        if not self.production_base or not (relative or spec["driver"] == "python_isolated"):
            yield
            return
        base = self.production_base(spec["connector_tool"])
        token = _DISPATCH_BASE.set((self, base))
        try:
            yield
        finally:
            _DISPATCH_BASE.reset(token)

    def _production_base(self):
        pinned = _DISPATCH_BASE.get()
        if pinned is not None and pinned[0] is self:
            return pinned[1]
        return self.production_base(self.spec["connector_tool"])

    def bind_execute(self, doc):
        # Confirm and dispatch with the same in-memory credentials, even during rotation.
        return partial(self.execute, credentials=self.check_environment(actor=doc["owner"]))

    def shared_credentials(self):
        slot = self.spec.get("credential_slot")
        if not slot:
            return {}
        values = self.secrets.get_json(slot_key(self.environment, slot))
        if "credential_fields" in self.spec:
            missing = [key for key in self.spec["credential_fields"] if not values.get(key)]
            if missing:
                raise Conflict("请配置对应环境的凭证字段：" + "、".join(missing))
            # Older templates may reference extra keys populated through the shared slot editor.
            personal = self.spec.get("personal_credential_fields", [])
            return {key: value for key, value in values.items() if key not in personal}
        if not values:
            raise Conflict("尚未配置对应环境的命名凭证槽")
        return values

    def credentials(self, *, actor=""):
        shared = self.shared_credentials()
        fields = self.spec.get("personal_credential_fields") or []
        if not fields:
            return shared
        personal = self.secrets.get_json(slot_key(self.environment, self.spec["credential_slot"], actor=actor)) if actor else {}
        missing = [key for key in fields if not personal.get(key)]
        if missing:
            raise MissingPersonalCredentials("当前账号尚未配置此系统的个人凭证字段（" + "、".join(missing) + "），请前往「我的设置 → 系统凭证」填写后再试")
        return {**shared, **{key: personal[key] for key in fields}}

    def _allowed_hosts(self) -> list[str]:
        transport = self.spec.get("transport") or {}
        hosts = transport.get("allowed_hosts") or self.spec.get("allowed_hosts") or []
        return [str(h).strip() for h in hosts if str(h).strip()]

    def _allowed_slot_set(self) -> set[str]:
        allowed = set(self.spec.get("reads_slots") or [])
        for rule in (self.spec.get("input_bindings") or {}).values():
            if isinstance(rule, dict) and rule.get("from") in {"slot_data", "slot_files"} and rule.get("slot"):
                allowed.add(str(rule["slot"]))
        return allowed

    def _read_slot_data(self, doc: dict, slot_id: str, handler=None, receipt_id=None) -> Any:
        allowed = self._allowed_slot_set()
        if allowed and slot_id not in allowed:
            raise Conflict(f"未授权读取前序步骤「{slot_id}」的数据")
        return parameters.slot_data(doc, slot_id, handler, receipt_id)

    def _list_slot_file_names(self, doc: dict, slot_id: str) -> list[str]:
        allowed = self._allowed_slot_set()
        if allowed and slot_id not in allowed:
            raise Conflict(f"未授权读取前序步骤「{slot_id}」的文件")
        names: list[str] = []
        inline = (_INLINE_SLOT_FILES.get() or {}).get(slot_id) or {}
        names.extend(inline.keys())
        slot = (doc.get("slots") or {}).get(slot_id)
        if isinstance(slot, dict):
            for f in slot.get("files") or ():
                fn = str(f.get("filename") or "").strip()
                if fn and fn not in names:
                    names.append(fn)
        return names

    def _read_slot_file_bytes(self, doc: dict, slot_id: str, filename: str) -> bytes:
        allowed = self._allowed_slot_set()
        if allowed and slot_id not in allowed:
            raise Conflict(f"未授权读取前序步骤「{slot_id}」的文件")
        inline = (_INLINE_SLOT_FILES.get() or {}).get(slot_id) or {}
        if filename in inline:
            raw = inline[filename]
            if len(raw) > MAX_SLOT_FILE_BYTES:
                raise ValueError("前序步骤文件超过 16 MiB 读取限制")
            return raw
        slot = (doc.get("slots") or {}).get(slot_id)
        if not isinstance(slot, dict):
            raise Conflict(f"前序步骤「{slot_id}」尚未提交")
        entry = next((f for f in slot.get("files") or () if f.get("filename") == filename), None)
        if not entry or not entry.get("sha256"):
            raise Conflict(f"前序步骤「{slot_id}」中找不到文件「{filename}」")
        reader = _BLOB_READER.get()
        if reader is None:
            raise Conflict("当前运行上下文未挂载留档文件读取器")
        raw = reader(entry["sha256"])
        if len(raw) > MAX_SLOT_FILE_BYTES:
            raise ValueError("前序步骤文件超过 16 MiB 读取限制")
        return raw

    def _read_slot_file_text(self, doc: dict, slot_id: str, filename: str) -> dict[str, Any]:
        raw = self._read_slot_file_bytes(doc, slot_id, filename)
        try:
            return {"filename": filename, "encoding": "utf-8", "content": raw.decode("utf-8")}
        except UnicodeDecodeError:
            return {
                "filename": filename,
                "encoding": "base64",
                "content": base64.b64encode(raw).decode("ascii"),
            }

    def _call_mcp_tool(self, service_name: str, tool_name: str, payload: dict, *, phase: str, credentials: dict, for_script=False):
        if self.mcp is None:
            raise Conflict("当前环境未挂载企业 MCP 服务")
        service = self.mcp.store.get_enterprise(service_name, include_connector_sources=True)
        meta = next((t for t in service.get("tools") or [] if t.get("name") == tool_name), {})
        if self.diagnostics is not None:
            schema = meta.get("input_schema") or {}
            self.diagnostics.update(expected_schema_keys=sorted(schema.get("properties") or {}),
                                    actual_sent_keys=sorted(payload), phase=phase)
        selected = self.spec.get("connector_tool") and self.spec["driver"] == "mcp_sealed" and self.spec.get(phase) == tool_name
        if service.get("status") != "published" or not meta or not (meta.get("seal_for_work") or selected):
            raise Conflict("企业工具未启用工单封印")
        if phase != "execute" and not meta.get("readonly"):
            raise Conflict("读回与对账只能使用只读工具")
        from pulla.mcp.client import McpError
        connection = self.service_snapshot or service
        source_config = connection.get("config", {})
        if self.spec.get("connector_tool") or "timeout_seconds" in self.spec:
            connection = {**connection, "config": {**source_config, "timeout": self.spec.get("timeout_seconds", 25)}}
        source_slug = source_config.get("connector_slug")
        if source_slug and source_slug != self.spec.get("connector_tool", "").partition(".")[0]:
            raise Conflict("此专用源已关联其他系统的凭证")
        if connection.get("transport") != "stdio" and service.get("connector_only") and connection.get("auth_schema") and self.spec.get("connector_tool"):
            transport_url(source_config.get("url"), self._allowed_hosts(), "专用源", allow_http=self.spec.get("allow_insecure_http"))
        source_ref = source_config.get("source_credential_ref")
        if source_ref:
            credentials = {**self.secrets.get_json(source_ref), **credentials}
        try:
            if connection.get("transport") == "stdio" and self.spec.get("connector_tool"):
                if "${cred." in str(self.spec.get("mcp_arg_map") or {}):
                    raise Conflict("stdio 凭证仅可通过专用源声明的环境变量传入")
                conn = self.mcp.hub.open_sealed_stdio(connection, credentials, self.environment)
            else:
                conn = self.mcp.hub.open(connection, credentials)
            try:
                entry = self._record_request("MCP", f"mcp://{service_name}/{tool_name}", payload, credentials)
                started = time.monotonic()
                try:
                    _mark_invoked()
                    result = conn.call(tool_name, payload)
                finally:
                    if entry is not None:
                        entry["latency_ms"] = round((time.monotonic() - started) * 1000)
            finally:
                # A transport cleanup error cannot undo an already received reply.
                try:
                    conn.close()
                except (OSError, McpError):
                    pass
        except McpError as exc:
            raise Conflict(_redact(str(exc), credentials)) from None
        if isinstance(result, HttpReply):
            if getattr(result, "rpc_result", False):
                if for_script:
                    return result.raw
                reply = self._http_reply(result)
                reply.source = "mcp_sealed"
                return reply
            return result.as_dict() if for_script else self._http_reply(result)
        return result

    def _host_http(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        body: str | None = None,
        files=None, data=None, raw=False, doc=None,
        credentials: dict[str, Any],
        use_credentials: bool = True,
        request_id: str | None = None,
        cookies: CookieJar | None = None,
        diagnostic_secrets=None,
    ) -> dict[str, Any]:
        if (files is not None or data is not None) and (files is None or json_body is not None or body is not None):
            raise ValueError("files 可配合 data，不能与 json 或 body 同用")
        allowed_hosts = self._allowed_hosts()
        if not allowed_hosts:
            raise Conflict("未声明 allowed_hosts 白名单，禁止发起外部 HTTP 请求")
        base = (self.spec.get("base_urls") or {}).get(self.environment)
        pinned_target = _RECONCILE_TARGET.get()
        if pinned_target and "base_url" in pinned_target and not urlsplit(url).scheme:
            base = pinned_target["base_url"]
        elif self.production_base and not urlsplit(url).scheme:
            base = self._production_base() or base
        if base:
            url = urljoin(base.rstrip("/") + "/", url.lstrip("/")) if not urlsplit(url).scheme else url
        url = _interpolate_template(url, {}, credentials if use_credentials else {}, request_id, url_encode=True)[0]
        transport_url(url, allowed_hosts, "ctx.http", allow_http=self.spec.get("allow_insecure_http"))
        verb = str(method or "GET").upper()
        if verb not in HTTP_METHODS:
            raise ValueError(f"不支持的 HTTP 方法：{verb}")
        req_headers: dict[str, str] = {}
        for k, v in (self.spec.get("headers") or {}).items():
            req_headers[k] = str(v)
        for k, v in (headers or {}).items():
            req_headers[str(k)] = str(v)
        if use_credentials:
            req_headers = _render_json(req_headers, {}, credentials, request_id)
            params = _render_json(params, {}, credentials, request_id)
            json_body = _render_json(json_body, {}, credentials, request_id)
            body = _render_json(body, {}, credentials, request_id)
            data = _render_json(data, {}, credentials, request_id)
            cred_headers = (self.spec.get("transport") or self.spec).get("credential_headers") or {}
            from pulla.mcp.client import _apply_header_prefix
            for header, rule in cred_headers.items():
                key = rule.get("field") if isinstance(rule, dict) else rule
                prefix = rule.get("prefix", "") if isinstance(rule, dict) else ""
                if key not in credentials:
                    raise ValueError("命名凭证槽缺少所需字段")
                req_headers[header] = _apply_header_prefix(str(credentials[key]), prefix)
        if request_id:
            req_headers.setdefault("Idempotency-Key", str(request_id))
        target_url = url
        if params:
            target_url += ("&" if "?" in target_url else "?") + urlencode(params)
        raw_body: bytes | None = None
        multipart_preview = None
        if files is not None:
            def read(slot, name):
                if not isinstance(slot, str) or slot not in self._allowed_slot_set():
                    raise Conflict("上传文件需要声明可读取的前序步骤")
                return self._read_slot_file_bytes(doc or {}, slot, name)
            raw_body, mime, multipart_preview = connector_requests.multipart(files, {} if data is None else data, read)
            req_headers = {k: v for k, v in req_headers.items() if k.lower() not in {"content-type", "content-length"}}
            req_headers["Content-Type"] = mime
        elif json_body is not None:
            req_headers.setdefault("Content-Type", "application/json")
            raw_body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        elif body is not None:
            raw_body = body.encode("utf-8")
        request = Request(target_url, data=raw_body, headers=req_headers, method=verb)
        credentials = _request_credentials(credentials, req_headers)
        if diagnostic_secrets is not None:
            diagnostic_secrets.update(str(v) for v in credentials.values() if v)
        jar = cookies if use_credentials and cookies is not None else CookieJar()
        entry = None
        if self.request_log is not None:
            preview = multipart_preview if files is not None else json_body
            if json_body is None and body is not None:
                content_type = request.get_header("Content-type", "").lower()
                if "application/x-www-form-urlencoded" in content_type:
                    preview = dict(parse_qsl(body, keep_blank_values=True))
                else:
                    try:
                        decoded = json.loads(body)
                    except ValueError:
                        decoded = None
                    preview = decoded if isinstance(decoded, (list, dict)) else "[文本请求体已隐藏]"
            entry = self._record_request(verb, target_url, preview,
                                 {**credentials, **{("cached", s): s for s in diagnostic_secrets or ()},
                                  **{("cookie", c.name, c.path): c.value for c in jar}})
        opener = build_opener(*transport_handlers(self.spec.get("skip_tls_verify")), HTTPCookieProcessor(jar))
        started = time.monotonic()
        try:
            _mark_invoked()
            with _open_response(opener, request, self.spec.get("timeout_seconds", 25)) as stream:
                status_code = getattr(stream, "status", 200)
                if entry is not None:
                    entry["status_code"] = status_code
                reply = HttpReply(stream, MAX_RESPONSE_BYTES)
        except (URLError, TimeoutError) as exc:
            raise Conflict(_classify_transport_error(exc, credentials)) from exc
        finally:
            if entry is not None:
                entry["latency_ms"] = round((time.monotonic() - started) * 1000)
        # Existing connector scripts use ok for the HTTP status range only.
        # It never controls whether the response is returned, recorded or adopted.
        meta = {"status": reply.status, "headers": reply.headers, "ok": 200 <= reply.status < 300}
        if reply.truncated:
            meta.update(truncated=True, stored_bytes=len(reply.body))
        if raw or reply.binary:
            return {**meta, "data": None, "text": "", "content_base64": base64.b64encode(reply.body).decode("ascii")}
        return {**meta, "data": reply.raw, "text": reply.body.decode("utf-8")}

    def _cache_scope(self, doc, credentials):
        slot = self.spec.get("credential_slot") or self.spec.get("connector_tool", "").partition(".")[0] or fingerprint(self.spec)
        actor = doc.get("owner") if self.spec.get("personal_credential_fields") else None
        return connector_cache.namespace(getattr(self.secrets, "root", None), slot, self.environment, actor, fingerprint(credentials))

    def _dispatch_rpc(self, phase: str, req: dict, doc: dict, credentials: dict, request_id: str | None = None, *, cookies=None, diagnostic_secrets=None, cache_scope=None):
        op = req.get("__pulla_rpc__")
        if op == "http":
            if phase == "prepare":
                raise Conflict("预览阶段禁止发起外部 HTTP 请求")
            return self._host_http(
                method=req.get("method", "GET"),
                url=req.get("url", ""),
                headers=req.get("headers"),
                params=req.get("params"),
                json_body=req.get("json"),
                body=req.get("body"), files=req.get("files"), data=req.get("data"), raw=req.get("raw", False), doc=doc,
                credentials=credentials,
                use_credentials=req.get("use_credentials", True) is not False,
                request_id=request_id,
                cookies=cookies,
                diagnostic_secrets=diagnostic_secrets,
            )
        if op in {"cache_get", "cache_set", "cache_delete"}:
            if phase == "prepare":
                raise Conflict("预览阶段禁止访问连接器会话缓存")
            scope = cache_scope or self._cache_scope(doc, credentials)
            value = connector_cache.access(scope, op, req.get("key"), req.get("value"), req.get("ttl", 600))
            if diagnostic_secrets is not None:
                cached = req.get("value") if op == "cache_set" else value
                # Session cache values are private, regardless of field names.
                def protect(item):
                    if isinstance(item, dict):
                        for child in item.values():
                            protect(child)
                    elif isinstance(item, list):
                        for child in item:
                            protect(child)
                    elif isinstance(item, str) and item:
                        diagnostic_secrets.add(item)
                protect(cached)
            return value
        if op in {"sign", "hmac_sha256"}:
            signature = connector_requests.sign(credentials.get(req.get("field")), req.get("message", ""),
                                                req.get("algo", "hmac-sha256"), req.get("encoding", "hex"))
            if self.request_log is not None:
                self._trial_signatures.append(signature)
            return signature
        if op == "call_mcp":
            if phase == "prepare":
                raise Conflict("预览阶段禁止调用外部 MCP 工具")
            svc = str(req.get("service") or "").strip()
            tool = str(req.get("tool") or "").strip()
            allowed_mcp = set(self.spec.get("allowed_mcp_tools") or [])
            if f"{svc}.{tool}" not in allowed_mcp:
                raise Conflict(f"未在白名单 allowed_mcp_tools 中声明 {svc}.{tool}")
            return self._call_mcp_tool(svc, tool, req.get("arguments") or {}, phase=phase, credentials=credentials, for_script=True)
        if op == "slot_data":
            return self._read_slot_data(doc, str(req.get("slot") or ""), req.get("handler"), req.get("receipt_id"))
        if op == "slot_files":
            return {"files": self._list_slot_file_names(doc, str(req.get("slot") or ""))}
        if op == "read_slot_file":
            slot_id = str(req.get("slot") or "")
            entry, = parameters.slot_files(doc, slot_id, req.get("filename"), req.get("handler"),
                                           receipt_id=req.get("receipt_id"), inline=(_INLINE_SLOT_FILES.get() or {}).get(slot_id))
            return self._read_slot_file_text(doc, slot_id, entry["filename"])
        raise ValueError(f"未知的受控代理操作：{op}")

    def invoke(self, phase, payload, *, doc: dict | None = None, credentials=None):
        spec = self.spec
        if spec["driver"] == "demo_finance":
            if not self.local_call or phase not in {"capture", "execute", "reconcile"}:
                raise ValueError("本地连接器没有可用的实现")
            _mark_invoked()
            return self.local_call(phase, self.environment + "/" + str((doc or {}).get("order_id", "sample")), payload.get("request"))
        if credentials is None:
            credentials = {} if phase == "prepare" else self.credentials(actor=(doc or {}).get("owner", ""))
        driver = spec["driver"]
        if driver == "python_isolated":
            result = self.python(phase, payload, credentials, doc=doc or {"scope": {}, "slots": {}})
            if spec.get("transport") and phase != "prepare":
                result = self.http(phase, result, credentials, spec["transport"], payload.get("request"))
        elif driver == "http_declarative":
            result = self.http(phase, payload, credentials, spec, payload.get("request"))
        else:
            service_name = (
                spec.get("test_service", spec["service"]) if self.environment == "test" else spec["service"]
            )
            if self.diagnostics is not None:
                self.diagnostics["mapping_input"] = _redact(payload, credentials)
            if phase != "reconcile" and "mcp_arg_map" in spec:
                optional = {f["name"] for f in spec.get("param_schema", []) if not f["required"]}
                cb_url, _ = self._async_callback_info(phase)
                payload = _render_json(spec["mcp_arg_map"], payload, credentials, payload.get("request"), optional, callback_url=cb_url)
            result = self._call_mcp_tool(
                service_name,
                spec[phase],
                payload,
                phase=phase,
                credentials=credentials,
            )
        if phase == "prepare":
            if not isinstance(result, dict):
                raise ValueError("预览必须是 JSON 对象")
            return result
        return result if isinstance(result, _Reply) else _Reply(result, source=driver,
                                                              mime="text/plain" if isinstance(result, str) else "application/json")

    def _http_url(self, config: dict, phase: str) -> str:
        if phase == "reconcile":
            pinned = _RECONCILE_TARGET.get()
            if pinned and pinned.get("url"):
                return str(pinned["url"])
        env_block = config.get(self.environment) or {}
        url = env_block.get(phase)
        main = "capture" if self.spec["kind"] == "capture" else "execute"
        relative = self.spec.get("relative_reconcile_endpoint") if phase == "reconcile" else self.spec.get("relative_endpoint") if phase == main else None
        if self.production_base and relative:
            base = self._production_base()
            if base:
                url = urljoin(base.rstrip("/") + "/", relative.lstrip("/"))
        if not url:
            raise Conflict(f"缺少 {self.environment}.{phase} 接口地址")
        return url

    def dispatch_target_summary(self, *, phase: str = "execute") -> dict[str, Any]:
        """Credential-free summary of the target endpoint/config for preview binding and reconcile pinning."""
        spec = self.spec
        driver = spec["driver"]
        summary: dict[str, Any] = {
            "driver": driver,
            "environment": self.environment,
            "connector_tool": spec.get("connector_tool") or "",
            "timeout_seconds": spec.get("timeout_seconds", 25),
            "allow_insecure_http": bool(spec.get("allow_insecure_http")),
            "skip_tls_verify": bool(spec.get("skip_tls_verify")),
        }
        if driver == "http_declarative" or spec.get("transport"):
            config = spec.get("transport") or spec
            try:
                url = self._http_url(config, phase)
            except Conflict:
                url = (config.get(self.environment) or {}).get(phase) or ""
            summary["url"] = url
            summary["method"] = self.http_method(config, phase)
        if driver == "python_isolated":
            base = (spec.get("base_urls") or {}).get(self.environment) or ""
            if self.production_base and spec.get("connector_tool"):
                base = self._production_base() or base
            summary["base_url"] = base
            summary["allowed_hosts"] = self._allowed_hosts()
        elif driver == "mcp_sealed":
            summary["service"] = spec.get("service") or ""
            summary["tool"] = spec.get(phase) or ""
            if self.service_snapshot:
                cfg = self.service_snapshot.get("config") or {}
                summary["transport"] = self.service_snapshot.get("transport") or ""
                if cfg.get("url"):
                    summary["url"] = cfg["url"]
        return summary

    def dispatch_fingerprint(self, doc=None, prepared=None) -> str:
        return fingerprint(self.dispatch_target_summary(phase="execute"))

    @staticmethod
    def http_method(config: dict, phase: str) -> str:
        methods = config.get("methods") or {}
        if isinstance(methods, dict) and methods.get(phase):
            return str(methods[phase]).upper()
        if phase == "reconcile":
            return "GET"
        if config.get("method"):
            return str(config["method"]).upper()
        return "POST" if phase == "execute" else "GET"

    def http(self, phase, data, credentials, config, request_id):
        raw_url = self._http_url(config, phase)
        payload_data = dict(data or {})
        optional = {f["name"] for f in self.spec.get("param_schema", []) if not f["required"]}
        cb_url, _ = self._async_callback_info(phase)
        url, used_params = _interpolate_template(
            raw_url, payload_data, credentials, request_id, url_encode=True, optional=optional, callback_url=cb_url
        )
        # Re-validate interpolated URL against allowed_hosts to prevent host confusion / traversal.
        allowed_hosts = list(config.get("allowed_hosts") or self._allowed_hosts())
        transport_url(url, allowed_hosts, f"{self.environment}.{phase}", allow_http=self.spec.get("allow_insecure_http"))

        headers = {"Content-Type": "application/json"}
        explicit_header_names: set[str] = set()
        for k, v in (config.get("headers") or {}).items():
            interpolated_header, header_params = _interpolate_template(
                str(v), payload_data, credentials, request_id, optional=optional, callback_url=cb_url
            )
            used_params.update(header_params)
            headers[k] = interpolated_header
            explicit_header_names.add(str(k).lower())
        from pulla.mcp.client import _apply_header_prefix
        for header, rule in (config.get("credential_headers") or {}).items():
            # Never silently clobber an explicit header (e.g. Authorization: Bearer ${cred.token}).
            if str(header).lower() in explicit_header_names:
                continue
            key = rule.get("field") if isinstance(rule, dict) else rule
            prefix = rule.get("prefix", "") if isinstance(rule, dict) else ""
            if key not in credentials:
                raise ValueError("命名凭证槽缺少所需字段")
            headers[header] = _apply_header_prefix(str(credentials[key]), prefix)
        if request_id:
            headers["Idempotency-Key"] = str(request_id)
        method = self.http_method(config, phase)
        if "body_template" in config and phase != "reconcile":
            body = _render_json(config["body_template"], payload_data, credentials, request_id, optional, callback_url=cb_url)
        elif self.spec.get("connector_tool") and phase != "reconcile":
            body = {k: v for k, v in payload_data.items() if k != "request"}
        else:
            body = payload_data
        if method == "GET" and payload_data:
            remaining = {k: v for k, v in payload_data.items() if k not in used_params and (k != "request" or phase == "reconcile" or not self.spec.get("connector_tool")) and v is not None}
            if remaining:
                query = {k: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                         for k, v in remaining.items()}
                url += ("&" if "?" in url else "?") + urlencode(query)
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8") if method != "GET" else None,
            headers=headers,
            method=method,
        )
        credentials = _request_credentials(credentials, headers)
        entry = self._record_request(method, url, body if method != "GET" else None, credentials)
        if self.diagnostics is not None:
            sent = {key for key, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)}
            if method != "GET" and isinstance(body, dict):
                sent.update(body)
            expected = ["request"] if phase == "reconcile" else sorted(f["name"] for f in self.spec.get("param_schema", []))
            self.diagnostics.update(expected_schema_keys=expected, actual_sent_keys=sorted(sent), phase=phase,
                                    mapping_input=_redact(payload_data, credentials))
        req_tag = f"，request_id={request_id}" if request_id else ""
        started = time.monotonic()
        try:
            opener = build_opener(*transport_handlers(self.spec.get("skip_tls_verify")))
            _mark_invoked()
            with _open_response(opener, request, self.spec.get("timeout_seconds", 25)) as stream:
                status_code = getattr(stream, "status", 200)
                if entry is not None:
                    entry["status_code"] = status_code
                reply = HttpReply(stream, MAX_RESPONSE_BYTES)
        except (URLError, TimeoutError) as exc:
            detail = _classify_transport_error(exc, credentials)
            raise Conflict(f"系统对接接口连接失败或超时（{phase}{req_tag}）：{detail}") from exc
        finally:
            if entry is not None:
                entry["latency_ms"] = round((time.monotonic() - started) * 1000)
        return self._http_reply(reply)

    def _http_reply(self, reply):
        from email.message import Message

        step, expected = self._output()
        disposition = Message()
        disposition["Content-Disposition"] = reply.headers.get("content-disposition", "")
        mime = reply.mime or ("application/octet-stream" if reply.binary else
                              "text/plain" if isinstance(reply.raw, str) else "application/json")
        name = connector_files.resolve_download_name(disposition.get_filename(), expected, step, mime)
        return _Reply(reply.raw, mime=mime, filename=name, binary=reply.binary, body=reply.body,
                      http_status=reply.status, truncated=reply.truncated)

    def python(self, phase, payload, credentials, *, doc=None):
        from pulla.container.docker import runtime_mode
        from pulla.execution import run_blocking

        mode = runtime_mode()
        with _PythonExecContext(mode=mode) as (cmd, options, kill):
            worker = Path(__file__).with_name("connector_worker.py").read_text(encoding="utf-8")
            program = (_HOST_RLIMIT_PRELUDE if mode == "local" else "") + worker
            proc = subprocess.Popen([*cmd, "-c", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, errors="replace", **options)
            try:
                return run_blocking(lambda: self._python_rpc(proc, phase, payload, credentials, doc or {}, kill),
                                    timeout=self.spec.get("timeout_seconds", 25))
            except TimeoutError:
                raise Conflict("隔离处理器超时") from None
            finally:
                if proc.poll() is None:
                    kill(proc)
                proc.wait()

    def _python_rpc(self, proc, phase, payload, credentials, doc, kill):
        from pulla.execution import check_active, register_abort
        from pulla.work.connector_worker import LogBuffer

        register_abort(lambda: kill(proc) if proc.poll() is None else None)
        check_active()
        stderr = LogBuffer(LOG_LIMIT)

        def drain():
            with proc.stderr as stream:
                while chunk := stream.read(4096):
                    stderr.write(chunk)

        reader = Thread(target=drain, daemon=True)
        reader.start()
        cookies = CookieJar()
        hidden = dict(credentials)
        transient = set()
        cb_url, cb_token = self._async_callback_info(phase)
        if cb_token:
            transient.add(cb_token)
        cache_scope = self._cache_scope(doc, credentials)
        init = {"source": self.spec["source"], "common_source": self.spec.get("common_source", ""),
                "phase": phase, "payload": payload, "uses_ctx": _fn_arg_count(self.spec["source"], phase) >= 2,
                "callback_url": cb_url or ""}
        # JSON framing can expand control characters sixfold; bound the decoded business receipt separately.
        wire_limit = 4 * ((connector_files.MAX_TOTAL_BYTES + 2) // 3) + 6 * MAX_RESPONSE_BYTES + 2 * LOG_LIMIT + 1024
        with proc.stdin as stdin, proc.stdout as stdout:
            stdin.write(json.dumps(init, ensure_ascii=False) + "\n")
            stdin.flush()
            calls = 0
            while line := stdout.readline(wire_limit + 1):
                if len(line) > wire_limit:
                    raise Conflict("隔离处理器回执过大（结构化数据上限 16 MiB）")
                msg = json.loads(line)
                if "__pulla_rpc__" not in msg:
                    break
                calls += 1
                if calls > MAX_RPC_CALLS:
                    raise Conflict("超过单次最大受控外调次数限制")
                try:
                    check_active()
                    data = self._dispatch_rpc(phase, msg, doc, credentials, payload.get("request"), cookies=cookies,
                                              diagnostic_secrets=transient, cache_scope=cache_scope)
                    reply = {"ok": True, "data": data}
                except (Conflict, ValueError, OSError) as exc:
                    reply = {"ok": False, "error": str(exc)}
                hidden.update({("cookie", c.name, c.path, c.value): c.value for c in cookies})
                stdin.write(json.dumps(reply, ensure_ascii=False) + "\n")
                stdin.flush()
            else:
                msg = {}
        proc.wait()
        reader.join()
        hidden.update({("signature", i): v for i, v in enumerate(self._trial_signatures)})
        hidden.update({("response", v): v for v in transient})
        if self.request_log is not None:
            self.request_log[:] = _redact(self.request_log, hidden)
        def bounded(text):
            return _redact(text, hidden).encode("utf-8")[:LOG_LIMIT].decode("utf-8", "ignore")
        logs = bounded(msg.get("debug_logs", "") + stderr.text())
        trace = bounded(msg.get("traceback", ""))
        if self.diagnostics is not None:
            self.diagnostics.update(debug_logs=bounded(self.diagnostics.get("debug_logs", "") + logs), traceback=trace)
        if proc.returncode or "__pulla_result__" not in msg:
            import logging
            logging.getLogger(__name__).warning(
                "python_isolated failed (rc=%s): trace=%s logs=%s",
                proc.returncode,
                trace[-800:],
                logs[-800:],
            )
            raise Conflict(trace if self.diagnostics is not None and trace else "隔离 Python 处理器执行失败")
        return msg["__pulla_result__"]

    def _allowed_proposal_keys(self, doc) -> set[str]:
        bindings = self.spec.get("input_bindings") or {}
        choices = {field["name"] for field in parameters.source_choices(doc, self.spec)}
        if "param_schema" in self.spec:
            keys = choices
            for field in parameters.proposal_fields(self.spec):
                name = field["name"]
                keys.add(name)
                rule = bindings.get(name)
                if isinstance(rule, dict) and rule.get("from") in {"proposal", "scope"}:
                    keys.add(str(rule.get("key") or name))
            return keys
        keys = choices | set(self.spec.get("parameters", []))
        for param_name, rule in bindings.items():
            if not isinstance(rule, dict):
                continue
            if parameters.is_locked_binding(rule):
                keys.discard(param_name)
                continue
            keys.add(param_name)
            if rule.get("from") in {"proposal", "scope"}:
                keys.add(str(rule.get("key") or param_name))
        return keys

    def args(self, value):
        return {key: value[key] for key in self.spec.get("parameters", []) if key in value}

    @staticmethod
    def _has_explicit_value(mapping: dict, key: str) -> bool:
        if key not in mapping:
            return False
        val = mapping[key]
        if val is None:
            return False
        if isinstance(val, str) and not val.strip():
            return False
        return True

    def resolve_inputs(self, doc: dict, proposal: dict | None = None, *, sources_out: dict[str, dict[str, Any]] | None = None) -> dict:
        scope = doc.get("scope") or {}
        prop = proposal or {}
        fields = {f["name"]: f for f in self.spec.get("param_schema", [])}
        rules = self.spec.get("input_bindings") or {}
        raw_sources: dict[str, dict[str, Any]] = {}
        if "param_schema" in self.spec:
            allowed = self._allowed_proposal_keys(doc)
            extra = set(prop) - allowed
            if extra:
                raise ValueError(f"以下参数未声明或已锁定不可修改：{', '.join(sorted(extra))}")
            resolved = {k: v for k, v in prop.items() if k in fields and k not in rules}
            for k in resolved:
                raw_sources[k] = {"origin": "proposal"}
        else:
            locked_overrides = {
                p for p, r in rules.items()
                if p in prop and isinstance(r, dict) and parameters.is_locked_binding(r)
            }
            if locked_overrides:
                raise ValueError(f"以下参数未声明或已锁定不可修改：{', '.join(sorted(locked_overrides))}")
            resolved = self.args({**scope, **prop})
            for k in resolved:
                if k in prop:
                    raw_sources[k] = {"origin": "proposal"}
                elif k in scope:
                    raw_sources[k] = {"origin": "scope", "key": k}
                else:
                    raw_sources[k] = {"origin": "unknown"}
        for param_name, rule in rules.items():
            if not isinstance(rule, dict):
                continue
            src = rule.get("from")
            if src == "scope":
                key = str(rule.get("key") or param_name)
                scope_val = scope.get(key)
                if not parameters.is_locked_binding(rule):
                    override_key = (
                        param_name
                        if self._has_explicit_value(prop, param_name)
                        else (key if self._has_explicit_value(prop, key) else None)
                    )
                    if override_key is not None:
                        override_val = prop[override_key]
                        resolved[param_name] = override_val
                        meta: dict[str, Any] = {"origin": "proposal"}
                        if scope_val not in (None, "") and str(scope_val) != str(override_val):
                            meta["overrode_scope"] = scope_val
                            meta["scope_key"] = key
                        raw_sources[param_name] = meta
                        continue
                if key in scope and (scope_val not in (None, "") or "param_schema" not in self.spec):
                    resolved[param_name] = scope_val
                    raw_sources[param_name] = {"origin": "scope", "key": key}
            elif src == "proposal":
                key = str(rule.get("key") or param_name)
                if key in prop:
                    resolved[param_name] = prop[key]
                    raw_sources[param_name] = {"origin": "proposal"}
                elif param_name in fields and param_name in prop:
                    resolved[param_name] = prop[param_name]
                    raw_sources[param_name] = {"origin": "proposal"}
            elif src == "slot_data":
                if not parameters.is_locked_binding(rule) and self._has_explicit_value(prop, param_name):
                    resolved[param_name] = prop[param_name]
                    raw_sources[param_name] = {"origin": "proposal"}
                    continue
                slot_id = str(rule.get("slot") or "")
                receipt_id = prop.get(f"{param_name}.receipt_id")
                sdata = self._read_slot_data(doc, slot_id, rule.get("handler"), receipt_id)
                key = rule.get("key") or rule.get("path")
                if key:
                    cur: Any = sdata
                    for part in str(key).split("."):
                        if isinstance(cur, dict) and part in cur:
                            cur = cur[part]
                        else:
                            cur = None
                            break
                    resolved[param_name] = cur
                else:
                    resolved[param_name] = sdata
                field_ref = str(rule.get("field") or key or "")
                raw_sources[param_name] = {"origin": "slot_data", "step": slot_id, "field": field_ref}
                if receipt_id:
                    raw_sources[param_name]["receipt_id"] = receipt_id
            elif src == "slot_files":
                if not parameters.is_locked_binding(rule) and self._has_explicit_value(prop, param_name):
                    resolved[param_name] = prop[param_name]
                    raw_sources[param_name] = {"origin": "proposal"}
                    continue
                slot_id = str(rule.get("slot") or "")
                filename = rule.get("filename")
                receipt_id = prop.get(f"{param_name}.receipt_id")
                entries = parameters.slot_files(doc, slot_id, filename, rule.get("handler"), receipt_id=receipt_id,
                                                inline=(_INLINE_SLOT_FILES.get() or {}).get(slot_id))
                if filename or rule.get("handler") or receipt_id is not None:
                    filename = entries[0]["filename"]
                resolved_filename = str(filename or "")
                if param_name in fields:
                    if not filename:
                        names = self._list_slot_file_names(doc, slot_id)
                        if not names:
                            continue
                        if len(names) != 1:
                            raise ValueError(f"请为参数 {param_name} 指定前序节点中的文件名")
                        filename = names[0]
                        resolved_filename = str(filename)
                    file = self._read_slot_file_text(doc, slot_id, filename)
                    file["filename"] = entries[0].get("original_filename", filename)
                    if fields[param_name]["type"] == "file":
                        resolved[param_name] = file
                    elif file["encoding"] == "utf-8":
                        resolved[param_name] = file["content"]
                    else:
                        raise ValueError(f"{param_name} 需要文本文件")
                elif filename:
                    resolved[param_name] = self._read_slot_file_text(doc, slot_id, str(filename))["content"]
                else:
                    names = self._list_slot_file_names(doc, slot_id)
                    resolved_filename = names[0] if len(names) == 1 else "、".join(names)
                    resolved[param_name] = {
                        fn: self._read_slot_file_text(doc, slot_id, fn)["content"] for fn in names
                    }
                raw_sources[param_name] = {
                    "origin": "slot_files",
                    "step": slot_id,
                    "filename": resolved_filename,
                    **({"receipt_id": receipt_id} if receipt_id else {}),
                }
            elif src == "const":
                resolved[param_name] = rule.get("value")
                raw_sources[param_name] = {"origin": "const"}
            if rule.get("handler") and src in {"slot_files", "slot_data"} and param_name in raw_sources:
                raw_sources[param_name]["handler"] = rule["handler"]
        defaulted: set[str] = set()
        final = (
            parameters.normalize(self.spec["param_schema"], resolved, defaulted=defaulted)
            if "param_schema" in self.spec
            else resolved
        )
        if sources_out is not None:
            for param_name in final:
                if param_name in defaulted:
                    sources_out[param_name] = {"origin": "default"}
                elif param_name in raw_sources:
                    sources_out[param_name] = raw_sources[param_name]
                else:
                    sources_out[param_name] = {"origin": "unknown"}
        return final

    def capture(self, doc, proposal=None):
        sources = {}
        inputs = self.resolve_inputs(doc, proposal, sources_out=sources)
        reply = self.invoke("capture", inputs, doc=doc)
        if isinstance(reply, _Reply):
            # Describe the effective filter before credential injection. Do not copy file bodies.
            file_fields = {f["name"] for f in self.spec.get("param_schema", ()) if f["type"] == "file"}
            reply.effective_inputs = {
                k: ({"filename": v["filename"]} if k in file_fields else
                    {"filename": sources[k]["filename"]} if sources[k]["origin"] == "slot_files" else v)
                for k, v in inputs.items()
            }
            reply.field_sources = sources
        return reply

    def prepare(self, doc, proposal):
        extra = set(proposal) - self._allowed_proposal_keys(doc)
        if extra:
            raise ValueError(f"以下参数未声明或已锁定不可修改：{', '.join(sorted(extra))}")
        field_sources: dict[str, dict[str, Any]] = {}
        data = self.resolve_inputs(doc, proposal, sources_out=field_sources)
        if "param_schema" in self.spec:
            choices = parameters.source_choices(doc, self.spec)
            editable = [f["name"] for f in parameters.proposal_fields(self.spec) + choices]
            selected = {f["name"]: proposal[f["name"]] for f in choices if f["name"] in proposal}
            return {"summary": self.spec.get("connector_tool") or self.spec.get("service") or "确认执行",
                    "target": self.spec.get("connector_tool") or self.spec.get("service"),
                    "after": data, "parameters": self.spec["param_schema"] + choices,
                    **({"proposal": {**{k: v for k, v in data.items() if k in editable}, **selected}} if selected else {}),
                    "field_sources": field_sources,
                    "editable": editable}
        if self.spec["driver"] == "python_isolated":
            return self.invoke("prepare", data, doc=doc)
        tpl = self.spec.get("preview_template", "")
        if tpl:
            summary = re.sub(
                r"\{([A-Za-z][A-Za-z0-9_]*)\}",
                lambda match: str(data.get(match[1], "")),
                tpl,
            )
        else:
            summary = " · ".join(f"{k}: {str(v)[:80]}" for k, v in data.items())
        return {
            "summary": summary,
            "target": self.spec.get("service")
            or (self.spec.get(self.environment) or {}).get("execute"),
            "after": data,
            # Legacy JSON editors need the submitted fields, not locked inputs.
            "proposal": dict(proposal),
            "field_sources": field_sources,
        }

    def execute(self, doc, prepared, request, *, credentials=None):
        invoked = Event()  # RPC worker threads share this per-invocation marker.
        marker = _INVOKED.set(invoked)
        try:
            after = prepared.get("after") if isinstance(prepared, dict) else None
            base_payload = dict(after) if isinstance(after, dict) else self.resolve_inputs(doc, prepared)
            result = self.invoke("execute", {**base_payload, "request": request}, doc=doc, credentials=credentials)
        except Exception as exc:
            if not invoked.is_set():
                raise NotDispatched(str(exc)) from exc
            raise
        finally:
            _INVOKED.reset(marker)
        return ActionResult("received", request, result)

    def action_identity(self, doc, prepared):
        after = prepared.get("after") if isinstance(prepared, dict) else None
        payload = dict(after) if isinstance(after, dict) else self.resolve_inputs(doc, prepared)
        payload.pop("request", None)  # execute always replaces it with the dispatch ID.
        return {"handler": self.spec, "environment": self.environment, "payload": payload}

    @staticmethod
    @contextmanager
    def reconcile_target_context(target: dict[str, Any] | None):
        tok = _RECONCILE_TARGET.set(target if isinstance(target, dict) else None)
        try:
            yield
        finally:
            _RECONCILE_TARGET.reset(tok)

    def reconcile(self, doc, request):
        if self.spec["driver"] == "demo_finance":
            return ActionResult("received", request, self.invoke("reconcile", {"request": request}, doc=doc))
        if self.spec.get("sync_receipt"):
            has_reconcile = (
                bool(self.spec.get("reconcile"))
                if self.spec["driver"] == "mcp_sealed"
                else bool((self.spec.get(self.environment) or {}).get("reconcile"))
                if self.spec["driver"] == "http_declarative"
                else _fn_arg_count(self.spec.get("source", ""), "reconcile") > 0
            )
            if not has_reconcile:
                return ActionResult("pending", request)
        if self.spec["driver"] == "mcp_sealed" and not self.spec.get("reconcile"):
            return ActionResult("pending", request)
        return ActionResult("received", request, self.invoke("reconcile", {"request": request}, doc=doc))
