"""Transport and portable-definition rules for administrator-owned connectors."""

import re
from urllib.parse import parse_qsl, urlsplit
from urllib.request import HTTPRedirectHandler

from pulla.network import cancellation_handlers

AUTH_FIELD = re.compile(r"(?:password|passwd|token|secret|api[_-]?(?:key|secret)|private[_-]?key|access_token)", re.I)
AUTH_HEADER = re.compile(r"(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth-token|x-access-token|x-token|token)", re.I)
REFERENCE = re.compile(r"\$\{cred\.[A-Za-z_][\w.-]*\}")
TOKEN = re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9_+/=-]{6,}|\b(?:sk-(?:proj-)?|gh[pousr]_|pulla_pat_)[A-Za-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not follow. urllib exposes this response as a readable HTTPError.
        return None


def redact_material(text):
    """Mask common credential forms before appending an uploaded excerpt to the user message."""
    text = TOKEN.sub("[已隐藏]", text)
    return re.sub(
        rf"""(?i)(?<![\w.-])(["']?(?:{AUTH_FIELD.pattern}|{AUTH_HEADER.pattern})["']?\s*[:=]\s*)"""
        r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|[^\s&,;}]+)""",
        lambda m: m[1] + '"[已隐藏]"', text)


def transport_url(url, hosts, label, *, allow_http=False):
    parts = urlsplit(url or "")
    if (parts.scheme not in ({"https", "http"} if allow_http else {"https"})
            or not parts.hostname or parts.hostname not in hosts or parts.username is not None
            or parts.password is not None or parts.fragment):
        raise ValueError(f"{label} 应使用白名单内的 HTTPS 地址；内网 HTTP 需显式启用")
    return parts


def transport_handlers(skip_verify=False):
    import ssl
    return (NoRedirect(), *cancellation_handlers(ssl._create_unverified_context() if skip_verify else None))


def reject_literals(value, *, known=(), fields=(), in_headers=False):
    """Reject unambiguous credential literals without false positives on normal Python code.

    Three strict checks only:
    1. Exact/substring match against stored secrets in encrypted credential slots (`known`);
    2. Obvious secret formats (Bearer/Basic tokens, API key prefixes, PEM keys, URL user:pass@);
    3. Hardcoded sensitive header values (e.g. Authorization / Cookie) in declarative HTTP headers.
    """
    def sensitive(key):
        return key in fields or AUTH_HEADER.fullmatch(str(key)) or AUTH_FIELD.fullmatch(str(key))

    def reject():
        raise ValueError("检测到明文凭据，请改用 ${cred.field} 并通过加密凭证表单录入")

    def check(item, key="", *, inside_headers=False):
        if key == "credential_headers" and isinstance(item, dict) and all(
            (isinstance(v, str) and v in fields)
            or (
                isinstance(v, dict)
                and isinstance(v.get("field"), str)
                and v["field"] in fields
                and isinstance(v.get("prefix", ""), str)
                and not TOKEN.search(v.get("prefix", ""))
            )
            for v in item.values()
        ):
            return  # A header-to-field declaration contains only identifiers and safe prefixes.
        if isinstance(item, dict):
            child_headers = inside_headers or key == "headers"
            for k, v in item.items():
                check(v, k, inside_headers=child_headers)
        elif isinstance(item, list):
            for v in item:
                check(v, inside_headers=inside_headers)
        elif isinstance(item, str):
            if TOKEN.search(item) or any(v and (v == item or (len(v) >= 4 and v in item)) for v in known):
                reject()
            if inside_headers and item and sensitive(key) and not REFERENCE.search(item):
                reject()
            if key in {"url", "endpoint", "base_url_test", "base_url_prod"} or item.startswith(("https://", "http://")):
                parts = urlsplit(item)
                if parts.password or parts.username:
                    reject()
                for k, v in parse_qsl(parts.query):
                    if v and sensitive(k) and not REFERENCE.search(v):
                        reject()

    check(value, inside_headers=in_headers)
