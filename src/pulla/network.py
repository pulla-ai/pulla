"""Checked web destinations and cancellable urllib transports."""
import base64
import errno
import json
import ipaddress
import socket
import urllib.request
from decimal import Decimal, InvalidOperation
from http.client import IncompleteRead

from pulla.execution import check_active, register_abort


def _unique_object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate JSON keys cannot be projected into a dictionary")
    return obj


def _json_number(token):
    # Only use a numeric preview when JSON round-trips through both Python and the browser.
    if "." not in token and "e" not in token.lower():
        number = int(token)
        if abs(number) > 2**53 - 1:
            raise ValueError("Integer is outside the browser's exact range")
        return number
    number = float(token)
    if Decimal(str(number)) != Decimal(token):
        raise ValueError("Number cannot round-trip")
    return number


class HttpReply:
    """A received HTTP body, independent of status and vendor schema."""

    def __init__(self, response, limit):
        self.status = getattr(response, "status", 200)
        headers = {k.lower(): v for k, v in (getattr(response, "headers", None) or {}).items()}
        self.headers = {k: v for k, v in headers.items() if k in {"content-type", "content-disposition"}}
        self.mime = self.headers.get("content-type", "").partition(";")[0].strip().lower()
        # A response with an interrupted body still has a status and may contain usable bytes.
        try:
            body = response.read(limit + 1)
        except IncompleteRead as exc:
            body, self.truncated = exc.partial, True
        except OSError:
            body, self.truncated = b"", True
        else:
            length = str(headers.get("content-length", "")).strip()
            self.truncated = len(body) > limit or (
                length.isdecimal() and len(length) < 20 and int(length) > len(body)
            )
        self.body = body[:limit]
        self.binary = False
        self.raw = self._decode()

    def _decode(self):
        if not self.body:
            return ""
        if not self.mime or self.mime.startswith("text/") or self.mime.endswith(("json", "xml", "javascript")):
            try:
                text = self.body.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                if self.truncated or (self.mime and not self.mime.endswith("json")):
                    return text
                try:
                    value = json.loads(text, object_pairs_hook=_unique_object, parse_int=_json_number,
                                       parse_float=_json_number)
                    json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
                    return value
                except (ValueError, InvalidOperation, RecursionError):
                    return text
        self.binary = True
        return base64.b64encode(self.body).decode("ascii")

    def as_dict(self):
        return {"http_status": self.status, "raw_body": self.raw,
                **({"raw_encoding": "base64"} if self.binary else {}),
                **({"truncated": True, "stored_bytes": len(self.body)} if self.truncated else {})}


_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")
_LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_PLATFORM_IPS = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("168.63.129.16")}
_HOST_NAMES = {"localhost", "localhost.localdomain", "host.docker.internal", "gateway.docker.internal",
               "host.containers.internal", "host.lima.internal", "metadata.google.internal", "metadata.internal"}


def _on_this_host(ip):
    """Ask the kernel about this exact address, including VPNs and secondary NICs.

    A UDP bind sends no traffic and needs neither a DNS lookup nor a listener.
    """
    family = socket.AF_INET if ip.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(ip), 0))
    except OSError as exc:
        if exc.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
            return False
        raise PermissionError("无法确认目标是否为本机地址") from exc
    return True


def _check_ip_allowed(ip, host, *, allow_lan=False, is_literal_ipv4=False):
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip in _PLATFORM_IPS or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise PermissionError("不能访问本机或云平台保留地址")
    if allow_lan:
        if _on_this_host(ip):
            raise PermissionError("不能访问宿主机地址")
        if any(ip in net for net in _LAN):
            return
    # Desktop DNS proxies use synthetic addresses for domain names.
    # Literal IPs (including abbreviated or octal forms) get no exception.
    if ip in _FAKE_IP and "." in host and ":" not in host and not is_literal_ipv4:
        return
    if not ip.is_global or ip.is_multicast or ip.is_reserved or (ip.version == 6 and (ip.sixtofour or ip.teredo)):
        raise PermissionError("不能访问保留地址")


def web_addresses(host, port, *, allow_lan=False):
    """Validate every answer before any connection, including IPv4-mapped IPv6."""
    host = (host or "").lower().rstrip(".")
    if not host or host in _HOST_NAMES or host.endswith(".localhost") or "%" in host:
        raise PermissionError("不能访问本机或云平台保留地址")
    if not allow_lan and host.endswith((".local", ".internal", ".lan")):
        raise PermissionError("公开网页工具不能访问内网地址")
    lookup_host = host
    if ":" not in host:
        try:
            packed = socket.inet_aton(host)
        except OSError:
            pass
        else:
            ip = ipaddress.ip_address(packed)
            _check_ip_allowed(ip, host, allow_lan=allow_lan, is_literal_ipv4=True)
            lookup_host = str(ip)
    records = socket.getaddrinfo(lookup_host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, addr in records:
        ip = ipaddress.ip_address(addr[0])
        is_literal = False
        if "." in host and ":" not in host:
            try:
                socket.inet_aton(host)
            except OSError:
                pass
            else:
                is_literal = True
        _check_ip_allowed(ip, host, allow_lan=allow_lan, is_literal_ipv4=is_literal)
    return records


def web_connection(address, timeout=10, source_address=None, *, allow_lan=False):
    """Dial a checked address directly. Keep the original hostname for TLS and HTTP."""
    last = OSError("DNS failure")
    for family, kind, proto, _, addr in web_addresses(*address, allow_lan=allow_lan):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            return sock
        except OSError as exc:
            sock.close()
            last = exc
    raise last


def _disconnect(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


class _TrackedConnection:
    def connect(self):
        check_active()
        register_abort(lambda: _disconnect(self.sock))
        timeout = self.timeout
        self.timeout = min(timeout, 5) if isinstance(timeout, (int, float)) else 5
        if self.public_only:
            self._create_connection = web_connection
        try:
            super().connect()
            check_active()  # A cancelled DNS/connect must never send the request.
            if self.sock is not None:
                self.sock.settimeout(timeout if timeout is None or isinstance(timeout, (int, float)) else socket.getdefaulttimeout())
        except BaseException:
            self.close()
            raise
        finally:
            self.timeout = timeout

    def getresponse(self):
        check_active()
        response = super().getresponse()
        # http.client may transfer ownership to the response on Connection: close.
        sock = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
        register_abort(lambda: _disconnect(sock))
        return response


class _Handler:
    def do_open(self, http_class, request, **kwargs):
        # The configured proxy is a trusted hop. Check the actual destination
        # on every direct attempt, including proxy bypass and retry.
        direct = not request.has_proxy() and not getattr(request, "_tunnel_host", None)
        tracked = type('CancellableHTTP', (_TrackedConnection, http_class),
                       {"public_only": self.public_only and direct})
        return super().do_open(tracked, request, **kwargs)


class _HTTP(_Handler, urllib.request.HTTPHandler):
    pass


class _HTTPS(_Handler, urllib.request.HTTPSHandler):
    pass


def cancellation_handlers(context=None, *, public_only=False):
    handlers = _HTTP(), _HTTPS(context=context)
    for handler in handlers:
        handler.public_only = public_only
    return handlers
