"""Parse pasted cURL commands into declarative sealed HTTP handler specs safely (never keeping raw secrets)."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from pulla.work.sealed_runner import HTTP_METHODS

SECRET_KEY = re.compile(r"^(authorization|proxy-authorization|cookie|set-cookie|.*(?:token|secret|password|api[-_]?key))$", re.I)
_SECRET_HEADER_RE = re.compile(
    r"(auth|token|key|secret|cookie|session|sign|credential|pass)", re.IGNORECASE
)


def _safe_identifier(raw: str, fallback: str = "param") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", (raw or "").strip()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"{fallback}_{cleaned}" if cleaned else fallback
    return cleaned[:60]


def parse_curl_command(raw_curl: str, *, kind: str = "action") -> dict[str, Any]:
    """Parse a cURL snippet into a ready-to-use http_declarative spec + sample + detected credential headers."""
    text = (raw_curl or "").strip()
    if not text:
        raise ValueError("请粘贴一条 cURL 命令")
    # Support line continuations (`\\\n`) copied from terminal or Postman.
    normalized = re.sub(r"\\\r?\n", " ", text)
    try:
        tokens = shlex.split(normalized)
    except ValueError as exc:
        raise ValueError(f"无法解析 cURL 语法：{exc}") from exc
    if not tokens:
        raise ValueError("请粘贴一条 cURL 命令")
    if tokens[0].lower() == "curl":
        tokens = tokens[1:]

    method: str | None = None
    url: str | None = None
    headers: dict[str, str] = {}
    data_chunks: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in {"-X", "--request"} and i + 1 < len(tokens):
            method = tokens[i + 1].upper()
            i += 2
            continue
        if tok in {"-H", "--header"} and i + 1 < len(tokens):
            hdr = tokens[i + 1]
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                headers[k.strip()] = v.strip()
            i += 2
            continue
        if tok in {"-d", "--data", "--json", "--data-raw", "--data-binary", "--data-urlencode"} and i + 1 < len(tokens):
            data_chunks.append(tokens[i + 1])
            i += 2
            continue
        if tok in {"-G", "--get"}:
            method = "GET"
            i += 1
            continue
        if tok in {"-u", "--user"} and i + 1 < len(tokens):
            headers["Authorization"] = "Basic [REDACTED]"
            i += 2
            continue
        if tok.startswith("--url="):
            url = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--url" and i + 1 < len(tokens):
            url = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("-"):
            # Skip known value-taking flags cleanly.
            if tok in {"-o", "--output", "-A", "--user-agent", "-e", "--referer", "--connect-timeout", "-m", "--max-time"} and i + 1 < len(tokens):
                i += 2
            else:
                i += 1
            continue
        if url is None and (tok.startswith("http://") or tok.startswith("https://")):
            url = tok
        i += 1

    if not url:
        raise ValueError("未在 cURL 中识别到合法的 URL（需以 https:// 开头）")
    parsed = urlsplit(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("请把 URL 中的登录信息移到系统凭证")
    warnings: list[str] = []
    if parsed.scheme != "https":
        warnings.append("封印 HTTP 要求使用 HTTPS 地址，已自动将协议建议改为 https://，请确认目标服务支持 HTTPS。")
        url_base = urlunsplit(("https", parsed.netloc, parsed.path, "", ""))
    else:
        url_base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL 缺少有效主机名")

    resolved_method = method or ("POST" if data_chunks else "GET")
    if resolved_method not in HTTP_METHODS:
        warnings.append(f"HTTP 方法 {resolved_method} 已调整为 POST。")
        resolved_method = "POST"

    static_headers: dict[str, str] = {}
    credential_headers: dict[str, str] = {}
    detected_secret_keys: list[str] = []
    for hkey, hval in headers.items():
        if hkey.lower() == "content-type":
            continue
        if _SECRET_HEADER_RE.search(hkey):
            secret_key = _safe_identifier(hkey.lower(), "token")
            credential_headers[hkey] = secret_key
            if secret_key not in detected_secret_keys:
                detected_secret_keys.append(secret_key)
        else:
            static_headers[hkey] = hval

    sample_values: dict[str, Any] = {}

    def reference(key, value):
        name = _safe_identifier(key)
        if SECRET_KEY.fullmatch(key):
            if name not in detected_secret_keys:
                detected_secret_keys.append(name)
            return "${cred." + name + "}"
        if name == "request":
            name = "request_value"
        unique = name
        suffix = 1
        while unique in sample_values:
            suffix += 1
            unique = f"{name}_{suffix}"
        sample_values[unique] = value
        return "${" + unique + "}"

    def json_template(value, key):
        if SECRET_KEY.fullmatch(key):
            return reference(key, value)
        if isinstance(value, dict):
            return {k: json_template(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [json_template(v, key) for v in value]
        return reference(key, value)

    query = list(parse_qsl(parsed.query, keep_blank_values=True))
    body_template = None
    if data_chunks:
        raw_body = "&".join(data_chunks)
        try:
            body_template = json_template(json.loads(raw_body), "value")
        except json.JSONDecodeError:
            fields = parse_qsl(raw_body, keep_blank_values=True)
            if resolved_method == "GET":
                query.extend(fields)
            else:
                warnings.append("此请求使用表单编码，已列出对应字段。请确认接口也接受 JSON 请求体。")
                body_template = {k: reference(k, v) for k, v in fields}
    if query:
        url_base += "?" + "&".join(quote(k, safe="") + "=" + reference(k, v) for k, v in query)

    parameters = list(sample_values.keys())
    phase = "capture" if kind == "capture" else "execute"
    suggested_slot = _safe_identifier(host.split(".")[0] + "_api", "api") if detected_secret_keys else ""
    spec: dict[str, Any] = {
        "kind": "capture" if kind == "capture" else "action",
        "driver": "http_declarative",
        "method": resolved_method,
        "allowed_hosts": [host],
        "parameters": parameters,
        "test": {phase: url_base},
        "prod": {phase: url_base},
        "sync_receipt": kind != "capture",
    }
    if static_headers:
        spec["headers"] = static_headers
    if body_template is not None:
        spec["body_template"] = body_template
    if suggested_slot:
        spec["credential_slot"] = suggested_slot
    if credential_headers:
        spec["credential_headers"] = credential_headers
    if kind != "capture":
        spec["preview_template"] = (
            " · ".join(f"{p}: {{{p}}}" for p in parameters[:5]) if parameters else f"调用 {host}{parsed.path}"
        )
        spec["input_bindings"] = {p: {"from": "proposal", "key": p} for p in parameters}
    else:
        spec["input_bindings"] = {p: {"from": "scope", "key": p} for p in parameters}

    return {
        "spec": spec,
        "sample": {"scope": sample_values} if kind == "capture" else {"proposal": sample_values},
        "detected_secret_keys": detected_secret_keys,
        "warnings": warnings,
    }
