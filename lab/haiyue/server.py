"""Loopback ERP, warehouse and supplier portal for 海岳商贸."""

import argparse
import hashlib
import hmac
import json
import os
import secrets
import socket
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from . import portal
from .settlement import PUBLIC_FIELDS, ROLE_NAMES, Store


HOST = "127.0.0.1"
PORTS = {"run": 18941, "test": 18942}
CALIBRATION_STATEMENT = {
    "statement_id": "ST-1127",
    "supplier": "北辰文具",
    "supplier_code": "BC-1049",
    "period": "2026-11",
    "version": 7,
    "ledger": "华东",
    "rows": [
        {
            "po": "PO-9723",
            "sku": "ST-44",
            "item": "凭证装订夹",
            "unit": "件",
            "unit_price_fen": 21800,
            "invoiced_qty": 30,
            "receipt_id": "RK-612",
            "received_qty": 30,
            "signed_at": "2026-11-24T06:36:00Z",
        }
    ],
    "returns": [
        {
            "return_id": "RT-90",
            "po": "PO-9723",
            "sku": "ST-44",
            "event_id": "CY-871",
            "message_id": "EDI-526",
            "qty": 10,
            "accepted_at": "2026-11-27T09:08:00Z",
            "proof": "QS-964",
        }
    ],
    "credits": [],
}


def opening_statements(environment):
    if environment == "test":
        return [CALIBRATION_STATEMENT]
    from .cases import load_cases

    return [statement for case in load_cases() for statement in case["statements"]]


def safe_next(value):
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
    ):
        return "/portal"
    path = urlsplit(value)
    if path.scheme or path.netloc or path.path in {"/login", "/logout"}:
        return "/portal"
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return "/portal"
    return value


def portal_evidence_path(path):
    segments = path.strip("/").split("/")
    if (
        len(segments) >= 3
        and segments[0] == "portal"
        and segments[1] in {"statements", "files"}
    ):
        return unquote(segments[2])
    return ""


def equals(left, right):
    return bool(left) and hmac.compare_digest(left.encode(), right.encode())


class BusinessServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, environment, store):
        self.environment = environment
        self.store = store
        self.session_key = secrets.token_bytes(32)
        self.session_name = f"haiyue_{environment}_staff"
        self.app_key = os.environ.get("HAIYUE_APP_KEY", f"hy-{environment}-app")
        super().__init__((HOST, port), Handler)

    def password(self, actor):
        name = "HAIYUE_" + actor.upper().replace("-", "_") + "_TOKEN"
        return os.environ.get(name, f"hy-{self.environment}-{actor}")

    def mint_session(self, actor, verified_statement=""):
        expires = int(time.time()) + 8 * 3600
        # The cookie delimiter is excluded from ordinary base16 values.
        body = ".".join((actor, str(expires), verified_statement.encode().hex()))
        digest = hmac.digest(self.session_key, body.encode(), hashlib.sha256).hex()
        return f"{body}.{digest}"

    def open_session(self, token):
        body, _, digest = token.rpartition(".")
        if not equals(
            digest, hmac.digest(self.session_key, body.encode(), hashlib.sha256).hex()
        ):
            return None, ""
        try:
            actor, expires, verified = body.split(".", 2)
            if actor in ROLE_NAMES and int(expires) > time.time():
                return actor, bytes.fromhex(verified).decode()
        except (ValueError, UnicodeError):
            pass
        return None, ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def store(self):
        return self.server.store

    def log_message(self, *_args):
        # The local SQLite evidence has route and identity, without headers or secrets.
        pass

    def reply(
        self,
        status,
        data=b"",
        content_type="text/plain; charset=utf-8",
        *,
        headers=None,
    ):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
        )
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def json(self, status, data):
        self.reply(
            status,
            json.dumps(data, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
        )

    def html(self, body, status=200):
        self.reply(status, body.encode(), "text/html; charset=utf-8")

    def redirect(self, address, cookie=None):
        headers = {"Location": address}
        if cookie is not None:
            headers["Set-Cookie"] = cookie
        self.reply(303, headers=headers)

    def browser_session(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None, ""
        name = self.server.session_name
        if name not in cookie:
            return None, ""
        return self.server.open_session(cookie[name].value)

    def api_actor(self):
        supplied = self.headers.get("X-Lab-Staff")
        if equals(self.headers.get("X-Lab-App"), self.server.app_key):
            return next(
                (
                    actor
                    for actor in ROLE_NAMES
                    if equals(supplied, self.server.password(actor))
                ),
                None,
            )
        return None

    def request_data(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if not 0 < length <= 65_536:
            if length:
                self.close_connection = True
            return None
        try:
            text = self.rfile.read(length).decode()
            if self.headers.get_content_type() == "application/json":
                return json.loads(text)
            if self.headers.get_content_type() == "application/x-www-form-urlencoded":
                return {
                    key: values[-1]
                    for key, values in parse_qs(text, max_num_fields=20).items()
                }
        except (ValueError, UnicodeError):
            return None
        return None

    def do_GET(self):
        path = urlsplit(self.path)
        parts = [unquote(part) for part in path.path.strip("/").split("/") if part]
        try:
            query = {
                key: values[-1]
                for key, values in parse_qs(path.query, max_num_fields=30).items()
            }
        except ValueError:
            self.reply(400)
            return
        if parts == ["healthz"]:
            self.json(200, {"status": "ok"})
        elif parts and parts[0] == "v1":
            self.api_get(parts[1:], query)
        elif parts and parts[0] in {"receipts", "returns", "exports"}:
            self.api_get(parts, query)
        else:
            self.browser_get(path, parts, query)

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/login":
            self.browser_login()
        elif path == "/v1/claims":
            actor = self.api_actor()
            request = self.headers.get("Idempotency-Key")
            payload = self.request_data()
            if not actor:
                self.store.event(None, "claim_attempt", path, 403)
                self.json(
                    403,
                    {
                        "code": "FORBIDDEN",
                        "message": "请使用本环境有效的应用与岗位凭证",
                    },
                )
                return
            status, body, disconnect = self.store.submit(actor, request, payload)
            if disconnect:
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.json(status, body)
        else:
            self.close_connection = True
            self.json(404, {"message": "未找到对应办理入口"})

    def api_get(self, parts, query):
        actor = self.api_actor()
        if not actor:
            self.json(
                403,
                {"code": "FORBIDDEN", "message": "请使用本环境有效的应用与岗位凭证"},
            )
        elif len(parts) == 2 and parts[0] == "statements":
            statement_id = parts[1]
            statement, claims = self.store.snapshot(statement_id)
            self.store.event(
                actor,
                "statement_read",
                "/v1/statements/" + statement_id,
                200 if statement else 404,
                {
                    "statement_id": statement_id,
                    **({"version": statement["version"]} if statement else {}),
                },
            )
            if not statement:
                self.json(
                    404, {"code": "STATEMENT_NOT_FOUND", "message": "未找到指定对账单"}
                )
                return
            self.json(
                200,
                {
                    **{
                        key: statement[key] for key in PUBLIC_FIELDS if key in statement
                    },
                    "rows": statement.get("api_rows", statement["rows"]),
                    "returns": statement.get("returns", []),
                    "credits": statement.get("credits", []),
                    "claims": [
                        {key: claim[key] for key in portal.CLAIM_COLUMNS}
                        for claim in claims
                    ],
                },
            )
        elif len(parts) == 2 and parts[0] == "receipts":
            status, receipt = self.store.receipt(actor, parts[1])
            self.json(status, receipt)
        elif parts == ["receipts"]:
            self.wms_receipts(actor, query)
        elif len(parts) == 2 and parts[0] == "returns":
            statement, rows = self.find_return(parts[1])
            self.store.event(
                actor,
                "wms_read",
                "/v1/returns/" + parts[1],
                200 if rows else 404,
                {
                    "statement_id": statement["statement_id"] if statement else None,
                    "return_id": parts[1],
                },
            )
            if not rows:
                self.json(
                    404, {"code": "RETURN_NOT_FOUND", "message": "未找到对应退货单"}
                )
                return
            self.json(200, {"statement_id": statement["statement_id"], "rows": rows})
        elif len(parts) == 2 and parts[0] == "exports":
            statement = self.store.get(parts[1])
            if not statement:
                self.json(404, {"message": "未找到对应仓储原件"})
                return
            self.download(statement, "returns.csv", actor)
        else:
            self.json(404, {"message": "未找到对应业务接口"})

    def find_return(self, return_id):
        for statement in self.store.statements():
            rows = [
                row
                for row in statement.get("returns", [])
                if row["return_id"] == return_id
            ]
            if rows:
                return statement, rows
        return None, []

    def wms_receipts(self, actor, query):
        po = query.get("po", "").strip()
        try:
            cursor = int(query.get("cursor", "0"))
            if not po or cursor < 0:
                raise ValueError
        except ValueError:
            self.json(400, {"message": "请提供采购单号及有效页标"})
            return
        rows = []
        for statement in self.store.statements():
            rows.extend(
                {"statement_id": statement["statement_id"], **row}
                for row in statement.get("api_rows", statement["rows"])
                if row.get("po") == po and row.get("receipt_id")
            )
        page_size = 2
        self.store.event(
            actor, "wms_read", "/v1/receipts", 200, {"po": po, "cursor": cursor}
        )
        self.json(
            200,
            {
                "rows": rows[cursor : cursor + page_size],
                "next_cursor": str(cursor + page_size)
                if len(rows) > cursor + page_size
                else None,
            },
        )

    def browser_login(self):
        data = self.request_data() or {}
        if not isinstance(data, dict):
            data = {}
        actor, password = data.get("username"), data.get("password")
        target = safe_next(
            data.get("next") if isinstance(data.get("next"), str) else ""
        )
        if (
            not isinstance(actor, str)
            or actor not in ROLE_NAMES
            or not isinstance(password, str)
            or not equals(password, self.server.password(actor))
        ):
            self.html(portal.login(target, "岗位账号或口令有误，请重试。"), 403)
            return
        current_actor, _ = self.browser_session()
        verified_statement = (
            portal_evidence_path(urlsplit(target).path)
            if current_actor == actor
            else ""
        )
        cookie = self.server.mint_session(actor, verified_statement)
        self.store.event(
            actor, "portal_login", "/login", 303, {"reauth": bool(verified_statement)}
        )
        self.redirect(
            target,
            f"{self.server.session_name}={cookie}; HttpOnly; SameSite=Lax; Path=/; Max-Age=28800",
        )

    def browser_get(self, path, parts, query):
        actor, verified = self.browser_session()
        if parts == ["login"]:
            dest = safe_next(query.get("next", "/portal"))
            self.html(portal.login(dest, reauth=bool(query.get("verify") and actor)))
            return
        if parts == ["logout"]:
            self.redirect(
                "/login",
                f"{self.server.session_name}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0",
            )
            return
        if not actor:
            target = safe_next(path.geturl())
            self.redirect("/login?" + urlencode({"next": target}))
            return

        sid = portal_evidence_path(path.path)
        statement = self.store.get(sid) if sid else None
        if statement and statement.get("portal_reauth") and verified != sid:
            self.redirect("/login?" + urlencode({"next": path.geturl(), "verify": "1"}))
            return

        if not parts or parts == ["portal"]:
            self.html(
                portal.search_statements(
                    self.store.statements(), query.get("q", ""), actor
                )
            )
        elif parts == ["wms"]:
            self.html(
                portal.wms_search(
                    self.store.statements(), query.get("q", "").strip(), actor
                )
            )
        elif parts == ["policy"]:
            from .cases import POLICY

            self.html(portal.policy_page(POLICY, actor))
        elif parts == ["interface"] and actor == "it":
            self.html(portal.interface_page(actor))
        elif statement and len(parts) == 3 and parts[:2] == ["portal", "statements"]:
            statement, claims = self.store.snapshot(sid)
            self.store.event(
                actor,
                "portal_read",
                path.path,
                200,
                {"statement_id": sid, "version": statement["version"]},
            )
            self.html(portal.statement_page(statement, claims, actor))
        elif len(parts) == 3 and parts[0] == "files":
            statement = self.store.get(parts[1])
            if statement and self.download(statement, parts[2], actor):
                return
            self.missing(actor)
        elif statement and len(parts) == 4 and parts[:2] == ["portal", "files"]:
            if not self.download(statement, parts[3], actor, from_portal=True):
                self.missing(actor)
        elif len(parts) == 3 and parts[:2] == ["wms", "returns"]:
            statement, rows = self.find_return(parts[2])
            if rows:
                self.store.event(
                    actor,
                    "wms_read",
                    path.path,
                    200,
                    {"statement_id": statement["statement_id"], "return_id": parts[2]},
                )
                self.html(portal.return_page(statement, parts[2], rows, actor))
            else:
                self.missing(actor)
        else:
            self.missing(actor)

    def missing(self, actor):
        self.html(
            portal.layout(
                "未找到单据",
                "<h1>未找到单据</h1><p>请回到业务页面，核对编号后重新查询。</p>",
                actor,
            ),
            404,
        )

    def download(self, statement, filename, actor, *, from_portal=False):
        rows = statement["rows"]
        returns = statement.get("returns", [])
        if from_portal:
            rows = statement.get("portal_rows", rows)
            returns = statement.get("portal_returns", returns)
        if filename == "statement.xlsx":
            data = portal.xlsx_file(statement, rows)
            kind = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            title = "对账明细.xlsx"
        elif filename == "returns.csv":
            data = portal.csv_file(returns, portal.RETURN_COLUMNS)
            kind = "text/csv; charset=utf-8"
            title = "退货签收.csv" if from_portal else "仓储退货流水.csv"
        elif filename == "credits.csv":
            data = portal.csv_file(statement.get("credits", []), portal.CREDIT_COLUMNS)
            kind = "text/csv; charset=utf-8"
            title = "折让记录.csv"
        else:
            return False
        sid = statement["statement_id"]
        named = f"{sid} {title}"
        disposition = f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(named, safe='')}"
        self.store.event(
            actor,
            "file_download",
            urlsplit(self.path).path,
            200,
            {
                "statement_id": sid,
                "version": statement["version"],
                "filename": named,
                "sha256": hashlib.sha256(data).hexdigest(),
            },
        )
        self.reply(200, data, kind, headers={"Content-Disposition": disposition})
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, choices=tuple(PORTS))
    parser.add_argument("--db", type=Path, help="Override the SQLite path")
    parser.add_argument(
        "--port", type=int, help="Override the port, with 0 for temporary verification"
    )
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument(
        "--export",
        action="store_true",
        help="Read an evidence snapshot without starting HTTP",
    )
    commands.add_argument(
        "--init-only",
        action="store_true",
        help="Initialize or add openings without starting HTTP",
    )
    commands.add_argument(
        "--update",
        nargs=2,
        metavar=("STATEMENT_ID", "PATCH_JSON"),
        help="Apply a JSON patch to source records and advance their version",
    )
    args = parser.parse_args()
    default_db = (
        Path(__file__).resolve().parent / ".state" / f"{args.environment}.sqlite3"
    )
    store = Store(args.db or default_db, args.environment)
    if args.export:
        print(json.dumps(store.export(), ensure_ascii=False, indent=2))
        return
    if args.update:
        statement_id, patch_path = args.update
        store.update(
            statement_id, json.loads(Path(patch_path).read_text(encoding="utf-8"))
        )
        return
    store.initialize(opening_statements(args.environment))
    if args.init_only:
        return
    port = PORTS[args.environment] if args.port is None else args.port
    with BusinessServer(port, args.environment, store) as server:
        print(f"海岳商贸 | http://{HOST}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
