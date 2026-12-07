"""Version-bound platform handlers. Employee sessions only receive previews and receipts."""

from __future__ import annotations

import ast
import base64
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
import hmac
from http.cookiejar import CookieJar
import json
import time
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Timer
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

from pulla.work.connector_slots import slot_key
from pulla.work.errors import Conflict, MissingPersonalCredentials
from pulla.work.file_contract import require_capture_data
from pulla.work.pack import ActionResult
from pulla.work import parameters

SLOT_NAME = parameters.NAME
DRIVERS = {"demo_finance", "http_declarative", "mcp_sealed", "python_isolated"}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
BINDING_SOURCES = {"scope", "proposal", "slot_data", "slot_files", "const"}
MAX_RPC_CALLS = 20
MAX_SLOT_FILE_BYTES = 2 * 1024 * 1024

_BLOB_READER: ContextVar[Callable[[str], bytes] | None] = ContextVar("pulla_sealed_blob_reader", default=None)
_INLINE_SLOT_FILES: ContextVar[dict[str, dict[str, bytes]] | None] = ContextVar(
    "pulla_sealed_inline_slot_files", default=None
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("封印请求不能跳转到其他目标")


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


def _clean_host_python_env(tmpdir: str) -> dict[str, str]:
    clean = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "TMPDIR": tmpdir,
        "TMP": tmpdir,
        "TEMP": tmpdir,
    }
    if os.name == "nt":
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
    "        _res.setrlimit(_res.RLIMIT_FSIZE, (1048576, 1048576))\n"
    "        if _sys.platform.startswith('linux'):\n"
    "            _res.setrlimit(_res.RLIMIT_AS, (1073741824, 1073741824))\n"
    "    except Exception:\n"
    "        pass\n"
)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    import signal

    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=5)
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
            return [sys.executable, "-I"], popen_kw, _kill_process_tree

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
            "--memory=128m",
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


def _interpolate_template(
    template: str,
    data: dict,
    credentials: dict,
    request_id: str | None,
    *,
    url_encode: bool = False,
    optional=frozenset(),
) -> tuple[str, set[str]]:
    """Safely interpolate `${param}`, `${request}`, and `${cred.key}` placeholders."""
    used_params: set[str] = set()

    def replace(match: re.Match) -> str:
        expr = match.group(1)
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

    return _PLACEHOLDER_RE.sub(replace, str(template)), used_params


def _render_json(value, data, credentials, request_id, optional=frozenset()):
    """An exact placeholder retains its JSON type, including inside nested structures."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            ref = _PLACEHOLDER_RE.fullmatch(item) if isinstance(item, str) else None
            if ref and ref[1] in optional and ref[1] not in data:
                continue
            result[key] = _render_json(item, data, credentials, request_id, optional)
        return result
    if isinstance(value, list):
        return [_render_json(v, data, credentials, request_id, optional) for v in value]
    if isinstance(value, str):
        match = _PLACEHOLDER_RE.fullmatch(value)
        if match and match[1] in data:
            return data[match[1]]
        if match and match[1] in optional:
            return None
        return _interpolate_template(value, data, credentials, request_id, optional=optional)[0]
    return value


def _validate_https_url(url: str | None, allowed_hosts: list[str], label: str) -> None:
    parsed = urlsplit(url or "")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in allowed_hosts
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ValueError(f"{label} 应使用白名单内的 HTTPS 地址")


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
        if not isinstance(rule, dict) or rule.get("from") not in BINDING_SOURCES:
            raise ValueError(f"参数 {param_name} 的来源类型无效（支持：{', '.join(sorted(BINDING_SOURCES))}）")
        if rule["from"] in {"slot_data", "slot_files"}:
            slot_id = str(rule.get("slot") or "").strip()
            if not SLOT_NAME.fullmatch(slot_id):
                raise ValueError(f"参数 {param_name} 需要有效的前序步骤标识 slot")
    if "param_schema" in spec:
        fields = {f["name"]: f for f in spec["param_schema"]}
        bindings = {k: dict(rule) for k, rule in bindings.items()}
        spec["input_bindings"] = bindings
        for name, rule in bindings.items():
            if name not in fields or rule["from"] == "slot_data":
                raise ValueError(f"请为已声明的参数选择入参来源：{name}")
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
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise ValueError(f"Python 源码存在语法错误（第 {exc.lineno} 行）：{exc.msg}") from None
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
                _validate_https_url(test_url, hosts, f"test.{phase}")
            prod_url = (prod_cfg or {}).get(phase)
            if prod_url:
                _validate_https_url(prod_url, hosts, f"prod.{phase}")
        # Validate optional reconcile URL if provided even when sync_receipt=True.
        for env, cfg in (("test", test_cfg), ("prod", prod_cfg)):
            extra_rec = (cfg or {}).get("reconcile")
            if extra_rec:
                _validate_https_url(extra_rec, hosts, f"{env}.reconcile")
    if driver == "mcp_sealed":
        if "mcp_arg_map" in spec and not isinstance(spec["mcp_arg_map"], dict):
            raise ValueError("MCP 原生参数映射应为对象")
        required = ["capture"] if spec["kind"] == "capture" else ["execute"]
        if not isinstance(spec.get("service"), str) or not spec.get("service") or not all(
            isinstance(spec.get(phase), str) and spec.get(phase) for phase in required
        ):
            raise ValueError("mcp_sealed 需指定企业服务名 service 及对应的工具名字符串")
    return spec


SENSITIVE_KEY = re.compile(r"auth|cookie|token|secret|passw|passwd|api.?key|signature|^sign$|credential", re.I)


def _redactions(credentials, *parts):
    """Include literal sensitive request fields when an external system echoes them."""
    hidden = dict(credentials)
    def collect(value):
        if isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, str) and item and SENSITIVE_KEY.search(str(key)):
                    hidden[len(hidden)] = item
                    scheme, _, token = item.partition(" ")
                    if scheme.lower() in {"bearer", "basic"} and token:
                        hidden[len(hidden)] = token
                else:
                    collect(item)
    for part in parts:
        collect(part)
    return hidden


def _redact(value, credentials):
    if isinstance(value, dict):
        return {_redact(key, credentials): _redact(item, credentials) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(v, credentials) for v in value]
    if isinstance(value, str):
        secrets = {str(v) for v in credentials.values() if v}
        secrets.update(quote(s, safe="") for s in tuple(secrets))
        for secret in sorted(secrets, key=len, reverse=True):
            value = value.replace(secret, "[已隐藏]")
    return value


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
        self._trial_signatures = []

    def _record_request(self, method, url, payload, credentials):
        if self.request_log is None:
            return
        hidden = {**credentials, **dict(enumerate(self._trial_signatures))}
        def clean(value):
            if isinstance(value, dict):
                return {k: "[已隐藏]" if SENSITIVE_KEY.search(str(k)) else clean(v) for k, v in value.items()}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return _redact(value, hidden)
        parts = urlsplit(url)
        params = [(k, "[已隐藏]" if SENSITIVE_KEY.search(k) else clean(v)) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        target = parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query=urlencode(params), fragment="").geturl()
        entry = {"method": method, "url": clean(target)}
        if params:
            entry["params"] = dict(params)
        if payload is not None:
            entry["payload"] = clean(payload)
        entry = _redact(entry, hidden)
        entry.update(status_code=None, latency_ms=None)
        self.request_log.append(entry)
        return entry

    @staticmethod
    @contextmanager
    def blob_context(
        blob_reader: Callable[[str], bytes] | None = None,
        inline_slot_files: dict[str, dict[str, bytes]] | None = None,
    ):
        t1 = _BLOB_READER.set(blob_reader)
        t2 = _INLINE_SLOT_FILES.set(inline_slot_files)
        try:
            yield
        finally:
            _BLOB_READER.reset(t1)
            _INLINE_SLOT_FILES.reset(t2)

    def check_environment(self, *, actor=None):
        values = self.shared_credentials() if actor is None else self.credentials(actor=actor)
        if self.spec["driver"] == "http_declarative" or self.spec.get("transport"):
            config = self.spec.get("transport") or self.spec
            self._http_url(config, "execute" if self.spec["kind"] == "action" else "capture")
            if self.spec["kind"] == "action" and not self.spec.get("sync_receipt"):
                self._http_url(config, "reconcile")
        return values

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

    def _read_slot_data(self, doc: dict, slot_id: str) -> dict:
        allowed = self._allowed_slot_set()
        if allowed and slot_id not in allowed:
            raise Conflict(f"未授权读取前序步骤「{slot_id}」的数据")
        slot = (doc.get("slots") or {}).get(slot_id)
        if not isinstance(slot, dict):
            return {}
        data = slot.get("data")
        return dict(data) if isinstance(data, dict) else {}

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
                raise ValueError("前序步骤文件超过 2 MiB 读取限制")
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
            raise ValueError("前序步骤文件超过 2 MiB 读取限制")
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

    def _call_mcp_tool(self, service_name: str, tool_name: str, payload: dict, *, phase: str, credentials: dict):
        if self.mcp is None:
            raise Conflict("当前环境未挂载企业 MCP 服务")
        service = self.mcp.store.get_enterprise(service_name, include_connector_sources=True)
        meta = next((t for t in service.get("tools") or [] if t.get("name") == tool_name), {})
        selected = self.spec.get("connector_tool") and self.spec["driver"] == "mcp_sealed" and self.spec.get(phase) == tool_name
        if service.get("status") != "published" or not meta or not (meta.get("seal_for_work") or selected):
            raise Conflict("企业工具未启用工单封印")
        if phase != "execute" and not meta.get("readonly"):
            raise Conflict("读回与对账只能使用只读工具")
        from pulla.mcp.client import McpError
        connection = self.service_snapshot or service
        source_ref = connection.get("config", {}).get("source_credential_ref")
        if source_ref:
            credentials = {**self.secrets.get_json(source_ref), **credentials}
        try:
            if connection.get("transport") == "stdio" and self.spec.get("connector_tool"):
                if connection.get("auth_schema") or any("${cred." in str(v) for v in (self.spec.get("mcp_arg_map") or {}).values()):
                    raise Conflict("该 stdio 工具需要在进程中读取凭证。请登记支持宿主机鉴权的 HTTP MCP 服务")
                # Give sealed stdio its own filesystem, separate from employee account containers.
                from pulla.mcp.client import default_open
                from pathlib import Path
                connection = {**connection, "_data_dir": Path(self.mcp.hub.data_dir) / "sealed-mcp",
                              "_actor": service_name + "-" + self.environment}
                conn = default_open(connection, {})
            else:
                conn = self.mcp.hub.open(connection, credentials)
            try:
                credentials = _redactions(credentials, payload)
                self._record_request("MCP", f"mcp://{service_name}/{tool_name}", payload, credentials)
                result = conn.call(tool_name, payload)
                if isinstance(result, dict) and result.get("isError"):
                    raise Conflict("企业连接器能力返回执行错误")
                if isinstance(result, dict) and "structuredContent" in result:
                    result = result["structuredContent"]
                elif isinstance(result, dict) and "content" in result:
                    parts = result["content"]
                    if phase == "capture" and not parts:
                        require_capture_data(None)
                    if isinstance(parts, list) and len(parts) == 1 and parts[0].get("type") == "text":
                        try:
                            result = json.loads(parts[0]["text"])
                        except ValueError:
                            if not self.spec.get("connector_tool"):
                                raise
                            result = {"text": parts[0]["text"]}
                    elif not self.spec.get("connector_tool"):
                        raise Conflict("企业连接器能力应返回结构化 JSON 回执")
            finally:
                conn.close()
        except McpError as exc:
            raise Conflict(_redact(str(exc), credentials)) from None
        return _redact(result, credentials)

    def _host_http(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        body: str | None = None,
        credentials: dict[str, Any],
        use_credentials: bool = True,
        request_id: str | None = None,
        cookies: CookieJar | None = None,
    ) -> dict[str, Any]:
        allowed_hosts = self._allowed_hosts()
        if not allowed_hosts:
            raise Conflict("未声明 allowed_hosts 白名单，禁止发起外部 HTTP 请求")
        base = (self.spec.get("base_urls") or {}).get(self.environment)
        if self.production_base and not urlsplit(url).scheme:
            base = self.production_base(self.spec["connector_tool"]) or base
        if base:
            url = urljoin(base.rstrip("/") + "/", url.lstrip("/")) if not urlsplit(url).scheme else url
        url = _interpolate_template(url, {}, credentials if use_credentials else {}, request_id, url_encode=True)[0]
        _validate_https_url(url, allowed_hosts, "ctx.http")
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
            cred_headers = (self.spec.get("transport") or self.spec).get("credential_headers") or {}
            for header, key in cred_headers.items():
                if key not in credentials:
                    raise ValueError("命名凭证槽缺少所需字段")
                req_headers[header] = str(credentials[key])
        if request_id:
            req_headers.setdefault("Idempotency-Key", str(request_id))
        target_url = url
        if params:
            target_url += ("&" if "?" in target_url else "?") + urlencode(params)
        raw_body: bytes | None = None
        if json_body is not None:
            req_headers.setdefault("Content-Type", "application/json")
            raw_body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        elif body is not None:
            raw_body = body.encode("utf-8")
        request = Request(target_url, data=raw_body, headers=req_headers, method=verb)
        credentials = _redactions(credentials, req_headers, dict(parse_qsl(urlsplit(target_url).query)), json_body)
        jar = cookies if use_credentials and cookies is not None else CookieJar()
        entry = None
        if self.request_log is not None:
            preview = json_body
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
                                 {**credentials, **{("cookie", c.name, c.path): c.value for c in jar}})
        opener = build_opener(NoRedirect(), HTTPCookieProcessor(jar))
        started = time.monotonic()
        try:
            with opener.open(request, timeout=15) as stream:
                status_code = getattr(stream, "status", 200)
                if entry is not None:
                    entry["status_code"] = status_code
                raw = stream.read(1024 * 1024 + 1)
        except HTTPError as exc:
            if entry is not None:
                entry["status_code"] = exc.code
            err_raw = exc.read(65536) if hasattr(exc, "read") else b""
            hidden = {**credentials, **{("cookie", c.name, c.path): c.value for c in jar}}
            err_text = _redact(err_raw.decode("utf-8", errors="replace"), hidden)
            return {"status": exc.code, "ok": False, "text": err_text, "data": None}
        except (URLError, TimeoutError) as exc:
            raise Conflict("系统对接接口未返回有效回执") from exc
        finally:
            if entry is not None:
                entry["latency_ms"] = round((time.monotonic() - started) * 1000)
        if len(raw) > 1024 * 1024:
            raise ValueError("回执超过 1 MiB")
        text = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        return _redact(
            {"status": status_code, "ok": 200 <= int(status_code) < 300, "data": parsed, "text": text},
            {**credentials, **{("cookie", c.name, c.path): c.value for c in jar}},
        )

    def _dispatch_rpc(self, phase: str, req: dict, doc: dict, credentials: dict, request_id: str | None = None, *, cookies=None):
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
                body=req.get("body"),
                credentials=credentials,
                use_credentials=req.get("use_credentials", True) is not False,
                request_id=request_id,
                cookies=cookies,
            )
        if op == "hmac_sha256":
            key = credentials.get(req.get("field"))
            if not key:
                raise ValueError("凭证槽缺少签名字段")
            signature = hmac.digest(str(key).encode(), str(req.get("message", "")).encode(), "sha256").hex()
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
            return self._call_mcp_tool(svc, tool, req.get("arguments") or {}, phase=phase, credentials=credentials)
        if op == "slot_data":
            return self._read_slot_data(doc, str(req.get("slot") or ""))
        if op == "slot_files":
            return {"files": self._list_slot_file_names(doc, str(req.get("slot") or ""))}
        if op == "read_slot_file":
            return self._read_slot_file_text(doc, str(req.get("slot") or ""), str(req.get("filename") or ""))
        raise ValueError(f"未知的受控代理操作：{op}")

    def invoke(self, phase, payload, *, doc: dict | None = None, credentials=None):
        spec = self.spec
        if spec["driver"] == "demo_finance":
            if not self.local_call or phase not in {"capture", "execute", "reconcile"}:
                raise ValueError("本地连接器没有可用的实现")
            return self.local_call(phase, self.environment + "/" + str((doc or {}).get("order_id", "sample")), payload.get("request"))
        if credentials is None:
            credentials = {} if phase == "prepare" else self.credentials(actor=(doc or {}).get("owner", ""))
        driver = spec["driver"]
        if driver == "python_isolated":
            if self.request_log is not None and phase != "prepare":
                self._record_request("PYTHON", "isolated://local/" + phase, payload, credentials)
            result = self.python(phase, payload, credentials, doc=doc or {"scope": {}, "slots": {}})
            if spec.get("transport") and phase != "prepare":
                result = self.http(phase, result, credentials, spec["transport"], payload.get("request"))
        elif driver == "http_declarative":
            result = self.http(phase, payload, credentials, spec, payload.get("request"))
        else:
            service_name = (
                spec.get("test_service", spec["service"]) if self.environment == "test" else spec["service"]
            )
            if phase != "reconcile" and "mcp_arg_map" in spec:
                optional = {f["name"] for f in spec.get("param_schema", []) if not f["required"]}
                payload = _render_json(spec["mcp_arg_map"], payload, credentials, payload.get("request"), optional)
            result = self._call_mcp_tool(
                service_name,
                spec[phase],
                payload,
                phase=phase,
                credentials=credentials,
            )
        if phase == "capture":
            require_capture_data(result)
        if not isinstance(result, dict):
            if self.spec.get("connector_tool") and result is not None:
                result = {"result": result}
            else:
                raise ValueError("封印回执必须是 JSON 对象")
        return _redact(result, credentials)

    def _http_url(self, config: dict, phase: str) -> str:
        env_block = config.get(self.environment) or {}
        url = env_block.get(phase)
        main = "capture" if self.spec["kind"] == "capture" else "execute"
        if self.production_base and self.spec.get("relative_endpoint") and phase == main:
            base = self.production_base(self.spec["connector_tool"])
            if base:
                url = urljoin(base.rstrip("/") + "/", self.spec["relative_endpoint"].lstrip("/"))
        if not url:
            raise Conflict(f"缺少 {self.environment}.{phase} 接口地址")
        return url

    def _http_method(self, config: dict, phase: str) -> str:
        methods = config.get("methods") or {}
        if isinstance(methods, dict) and methods.get(phase):
            return str(methods[phase]).upper()
        if config.get("method"):
            return str(config["method"]).upper()
        return "POST" if phase == "execute" else "GET"

    def http(self, phase, data, credentials, config, request_id):
        raw_url = self._http_url(config, phase)
        payload_data = dict(data or {})
        optional = {f["name"] for f in self.spec.get("param_schema", []) if not f["required"]}
        url, used_params = _interpolate_template(
            raw_url, payload_data, credentials, request_id, url_encode=True, optional=optional
        )
        # Re-validate interpolated URL against allowed_hosts to prevent host confusion / traversal.
        allowed_hosts = list(config.get("allowed_hosts") or self._allowed_hosts())
        _validate_https_url(url, allowed_hosts, f"{self.environment}.{phase}")

        headers = {"Content-Type": "application/json"}
        explicit_header_names: set[str] = set()
        for k, v in (config.get("headers") or {}).items():
            interpolated_header, header_params = _interpolate_template(
                str(v), payload_data, credentials, request_id, optional=optional
            )
            used_params.update(header_params)
            headers[k] = interpolated_header
            explicit_header_names.add(str(k).lower())
        for header, key in (config.get("credential_headers") or {}).items():
            # Never silently clobber an explicit header (e.g. Authorization: Bearer ${cred.token}).
            if str(header).lower() in explicit_header_names:
                continue
            if key not in credentials:
                raise ValueError("命名凭证槽缺少所需字段")
            headers[header] = str(credentials[key])
        if request_id:
            headers["Idempotency-Key"] = str(request_id)
        method = self._http_method(config, phase)
        if "body_template" in config and phase != "reconcile":
            body = _render_json(config["body_template"], payload_data, credentials, request_id, optional)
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
        credentials = _redactions(credentials, headers, dict(parse_qsl(urlsplit(url).query)), body)
        entry = self._record_request(method, url, body if method != "GET" else None, credentials)
        req_tag = f"，request_id={request_id}" if request_id else ""
        started = time.monotonic()
        try:
            with build_opener(NoRedirect()).open(request, timeout=15) as stream:
                status_code = getattr(stream, "status", 200)
                if entry is not None:
                    entry["status_code"] = status_code
                raw = stream.read(1024 * 1024 + 1)
        except HTTPError as exc:
            if entry is not None:
                entry["status_code"] = exc.code
            err_body = ""
            try:
                err_body = exc.read(4096).decode("utf-8", "replace").strip()
            except Exception:
                err_body = ""
            safe_detail = _redact(err_body[:400], credentials) if err_body else (exc.reason or "")
            raise Conflict(
                f"系统对接接口返回错误（HTTP {exc.code}{req_tag}）"
                + (f"：{safe_detail}" if safe_detail else "")
            ) from exc
        except (URLError, TimeoutError) as exc:
            raise Conflict(f"系统对接接口连接失败或超时（{phase}{req_tag}）") from exc
        finally:
            if entry is not None:
                entry["latency_ms"] = round((time.monotonic() - started) * 1000)
        if len(raw) > 1024 * 1024:
            raise ValueError("回执超过 1 MiB")
        if phase == "capture" and not raw.strip():
            require_capture_data(None)
        if self.spec.get("connector_tool"):
            try:
                result = json.loads(raw) if raw or self.spec.get("output_file", "").lower().endswith(".json") else {"http_status": status_code}
            except (ValueError, UnicodeError):
                if self.spec.get("output_file", "").lower().endswith(".json"):
                    raise ValueError("节点声明输出 JSON，但外部接口未返回有效 JSON") from None
                result = {"text": raw.decode("utf-8", errors="replace"), "http_status": status_code}
            result = _redact(result, credentials)
            if status_code == 202 and phase == "execute":
                return {"status": "pending", "response": result}
            return result
        try:
            return json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError("外部接口未返回有效 JSON，请检查接口地址和响应格式") from None

    def python(self, phase, payload, credentials, *, doc: dict | None = None):
        from pulla.container.docker import runtime_mode

        mode = runtime_mode()
        use_ctx = _fn_arg_count(self.spec["source"], phase) >= 2
        with _PythonExecContext(mode=mode) as (base_cmd, popen_kw, kill_fn):
            prelude = _HOST_RLIMIT_PRELUDE if mode == "local" else ""
            if not use_ctx:
                wrapper = (
                    prelude
                    + "import json,sys; p=json.load(sys.stdin); "
                    "ns={}; exec(compile(p['source'],'handler.py','exec'),ns); "
                    "print(json.dumps(ns[p['phase']](p['payload']),ensure_ascii=False))"
                )
                proc = subprocess.Popen(
                    [*base_cmd, "-c", wrapper],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    **popen_kw,
                )
                try:
                    stdout, _ = proc.communicate(
                        json.dumps(dict(source=self.spec["source"], phase=phase, payload=payload), ensure_ascii=False),
                        timeout=25,
                    )
                except subprocess.TimeoutExpired:
                    kill_fn(proc)
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    raise Conflict("隔离处理器超时")
                if proc.returncode or len(stdout) > 1024 * 1024:
                    raise Conflict("隔离处理器执行失败，请检查代码、依赖和契约")
                return json.loads(stdout)

            # Host-mediated RPC proxy mode: credentials stay in the host RPC bridge (not injected into payload/env).
            proxy_wrapper = (
                prelude
                + "import json,sys\n"
                "def _rpc(msg):\n"
                "    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + '\\n')\n"
                "    sys.stdout.flush()\n"
                "    line = sys.stdin.readline()\n"
                "    if not line:\n"
                "        raise RuntimeError('host closed rpc pipe')\n"
                "    resp = json.loads(line)\n"
                "    if not resp.get('ok'):\n"
                "        raise RuntimeError(resp.get('error') or 'rpc failed')\n"
                "    return resp['data']\n"
                "class Ctx:\n"
                "    def hmac_sha256(self, field, message):\n"
                "        return _rpc({'__pulla_rpc__': 'hmac_sha256', 'field': field, 'message': message})\n"
                "    def http(self, method, url, *, headers=None, params=None, json=None, body=None, use_credentials=True):\n"
                "        return _rpc({'__pulla_rpc__': 'http', 'method': method, 'url': url, 'headers': headers, 'params': params, 'json': json, 'body': body, 'use_credentials': use_credentials})\n"
                "    def call_mcp(self, service, tool, arguments=None):\n"
                "        return _rpc({'__pulla_rpc__': 'call_mcp', 'service': service, 'tool': tool, 'arguments': arguments or {}})\n"
                "    def slot_data(self, slot):\n"
                "        return _rpc({'__pulla_rpc__': 'slot_data', 'slot': slot})\n"
                "    def slot_files(self, slot):\n"
                "        return _rpc({'__pulla_rpc__': 'slot_files', 'slot': slot}).get('files', [])\n"
                "    def read_slot_file(self, slot, filename):\n"
                "        return _rpc({'__pulla_rpc__': 'read_slot_file', 'slot': slot, 'filename': filename})\n"
                "init = json.loads(sys.stdin.readline())\n"
                "ns = {}\n"
                "exec(compile(init['source'], 'handler.py', 'exec'), ns)\n"
                "res = ns[init['phase']](init['payload'], Ctx())\n"
                "sys.stdout.write(json.dumps({'__pulla_result__': res}, ensure_ascii=False) + '\\n')\n"
                "sys.stdout.flush()\n"
            )
            proc = subprocess.Popen(
                [*base_cmd, "-c", proxy_wrapper],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                **popen_kw,
            )
            timed_out = [False]

            def _kill_on_timeout():
                timed_out[0] = True
                kill_fn(proc)

            from pulla.execution import register_abort, check_active
            register_abort(_kill_on_timeout)
            check_active()
            timer = Timer(25.0, _kill_on_timeout)
            timer.start()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(
                    json.dumps({"source": self.spec["source"], "phase": phase, "payload": payload}, ensure_ascii=False)
                    + "\n"
                )
                proc.stdin.flush()
                rpc_count = 0
                cookies = CookieJar()
                final_result = None
                for raw_line in proc.stdout:
                    if len(raw_line) > 1024 * 1024:
                        raise Conflict("隔离处理器输出超过 1 MiB")
                    line = raw_line.strip()
                    if not line:
                        continue
                    msg = json.loads(line)
                    if "__pulla_rpc__" in msg:
                        rpc_count += 1
                        if rpc_count > MAX_RPC_CALLS:
                            proc.stdin.write(json.dumps({"ok": False, "error": "超过单次最大受控外调次数限制"}) + "\n")
                            proc.stdin.flush()
                            continue
                        try:
                            check_active()
                            data = self._dispatch_rpc(
                                phase, msg, doc or {"scope": {}, "slots": {}}, credentials, payload.get("request"), cookies=cookies
                            )
                            proc.stdin.write(json.dumps({"ok": True, "data": data}, ensure_ascii=False) + "\n")
                        except Exception as exc:
                            proc.stdin.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
                        proc.stdin.flush()
                    elif "__pulla_result__" in msg:
                        final_result = msg["__pulla_result__"]
                        break
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    kill_fn(proc)
                    raise Conflict("隔离处理器退出超时") from None
                if timed_out[0]:
                    raise Conflict("隔离处理器超时")
                if proc.returncode or final_result is None:
                    raise Conflict("隔离处理器执行失败，请检查代码、白名单与契约")
                return final_result
            finally:
                timer.cancel()
                try:
                    if proc.poll() is None:
                        kill_fn(proc)
                except Exception:
                    pass


    def _allowed_proposal_keys(self) -> set[str]:
        keys = set(self.spec.get("parameters", []))
        for param_name, rule in (self.spec.get("input_bindings") or {}).items():
            if isinstance(rule, dict) and rule.get("from") == "proposal":
                keys.add(str(rule.get("key") or param_name))
        return keys

    def args(self, value):
        return {key: value[key] for key in self.spec.get("parameters", []) if key in value}

    def resolve_inputs(self, doc: dict, proposal: dict | None = None) -> dict:
        scope = doc.get("scope") or {}
        prop = proposal or {}
        fields = {f["name"]: f for f in self.spec.get("param_schema", [])}
        if "param_schema" in self.spec:
            rules = self.spec.get("input_bindings") or {}
            requested = {f["name"] for f in parameters.proposal_fields(self.spec)}
            allowed = requested | {rules.get(name, {}).get("key") or name for name in requested}
            if set(prop) - allowed:
                raise ValueError("提案含未声明或已自动绑定的参数")
            resolved = {k: v for k, v in prop.items() if k in fields and k not in rules}
        else:
            resolved = self.args({**scope, **prop})
        for param_name, rule in (self.spec.get("input_bindings") or {}).items():
            if not isinstance(rule, dict):
                continue
            src = rule.get("from")
            if src == "scope":
                key = str(rule.get("key") or param_name)
                if key in scope:
                    resolved[param_name] = scope[key]
            elif src == "proposal":
                key = str(rule.get("key") or param_name)
                if key in prop:
                    resolved[param_name] = prop[key]
                elif param_name in fields and param_name in prop:
                    resolved[param_name] = prop[param_name]
            elif src == "slot_data":
                slot_id = str(rule.get("slot") or "")
                sdata = self._read_slot_data(doc, slot_id)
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
            elif src == "slot_files":
                slot_id = str(rule.get("slot") or "")
                filename = rule.get("filename")
                if param_name in fields:
                    if not filename:
                        names = self._list_slot_file_names(doc, slot_id)
                        if not names:
                            continue
                        if len(names) != 1:
                            raise ValueError(f"请为参数 {param_name} 指定前序节点中的文件名")
                        filename = names[0]
                    file = self._read_slot_file_text(doc, slot_id, filename)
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
                    resolved[param_name] = {
                        fn: self._read_slot_file_text(doc, slot_id, fn)["content"] for fn in names
                    }
            elif src == "const":
                resolved[param_name] = rule.get("value")
        return parameters.normalize(self.spec["param_schema"], resolved) if "param_schema" in self.spec else resolved

    def capture(self, doc, proposal=None):
        return self.invoke("capture", self.resolve_inputs(doc, proposal), doc=doc)

    def prepare(self, doc, proposal):
        if set(proposal) - self._allowed_proposal_keys():
            raise ValueError("提案含未声明的参数")
        data = self.resolve_inputs(doc, proposal)
        if "param_schema" in self.spec:
            return {"summary": self.spec.get("connector_tool") or self.spec.get("service") or "确认执行",
                    "target": self.spec.get("connector_tool") or self.spec.get("service"),
                    "after": data, "parameters": self.spec["param_schema"],
                    "editable": [f["name"] for f in parameters.proposal_fields(self.spec)]}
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
        }

    def execute(self, doc, prepared, request, *, credentials=None):
        after = prepared.get("after") if isinstance(prepared, dict) else None
        base_payload = dict(after) if isinstance(after, dict) else self.resolve_inputs(doc, prepared)
        result = self.invoke("execute", {**base_payload, "request": request}, doc=doc, credentials=credentials)
        if self.spec.get("connector_tool") and self.spec.get("sync_receipt") and "status" in result and result["status"] not in ("done", "pending", "absent", "failed"):
            result = {"response": result}
        if self.spec.get("sync_receipt") and "status" not in result:
            result = {**result, "status": "done", "request": request}
        return self.outcome(result, request)

    def action_identity(self, doc, prepared):
        after = prepared.get("after") if isinstance(prepared, dict) else None
        payload = dict(after) if isinstance(after, dict) else self.resolve_inputs(doc, prepared)
        payload.pop("request", None)  # execute always replaces it with the dispatch ID.
        return {"handler": self.spec, "environment": self.environment, "payload": payload}

    def reconcile(self, doc, request):
        if self.spec["driver"] == "demo_finance":
            return self.outcome(self.invoke("reconcile", {"request": request}, doc=doc), request)
        if self.spec.get("sync_receipt"):
            has_reconcile = (
                bool(self.spec.get("reconcile"))
                if self.spec["driver"] == "mcp_sealed"
                else bool((self.spec.get(self.environment) or {}).get("reconcile"))
                if self.spec["driver"] == "http_declarative"
                else _fn_arg_count(self.spec.get("source", ""), "reconcile") > 0
            )
            if not has_reconcile:
                return ActionResult("pending", request, {"note": "未配置只读对账，外部结果仍待核实"})
        if self.spec["driver"] == "mcp_sealed" and not self.spec.get("reconcile"):
            return ActionResult("pending", request, {"note": "未配置只读对账，外部结果仍待核实"})
        return self.outcome(self.invoke("reconcile", {"request": request}, doc=doc), request)

    @staticmethod
    def outcome(result, request):
        if result.get("request", request) != request:
            raise Conflict(f"回执与当前请求不匹配（request_id={request}）")
        status = result.get("status")
        if status not in {"done", "pending", "absent", "failed"}:
            raise ValueError(
                f"回执状态无效（收到 status={status!r}，契约要求为 done / pending / absent / failed；"
                f"若同步接口不返回 status 字段，可开启 sync_receipt=true；request_id={request}）"
            )
        return ActionResult(status, request, result)
