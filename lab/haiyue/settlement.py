"""Persistence and transaction rules for 海岳商贸's settlement service."""

import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


ROLE_NAMES = {
    "finance": "华东财务经办",
    "finance-colleague": "华东财务复核",
    "procurement": "华东采购",
    "warehouse": "华东仓库",
    "it": "信息部",
}
PUBLIC_FIELDS = (
    "statement_id",
    "supplier",
    "supplier_code",
    "period",
    "version",
    "ledger",
    "notes",
)
BUSINESS_LISTS = (
    "rows",
    "returns",
    "credits",
    "api_rows",
    "portal_rows",
    "portal_returns",
)


def now_iso():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalize_claim(body):
    if not isinstance(body, dict):
        return None
    result = {}
    for key in ("statement_id", "return_id"):
        value = body.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 120:
            return None
        result[key] = value.strip()
    for key in ("amount_fen", "expected_version"):
        value = body.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
            value = int(value)
        if type(value) is not int or not 0 < value <= 9_223_372_036_854_775_806:
            return None
        result[key] = value
    return result


class Store:
    def __init__(self, path, environment):
        self.path = Path(path)
        self.environment = environment

    @contextmanager
    def connect(self, *, write=False):
        db = (
            sqlite3.connect(self.path, timeout=8)
            if write
            else sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=8
            )
        )
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def initialize(self, statements):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        with self.connect(write=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS statements (
                    statement_id TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS claims (
                    claim_id TEXT PRIMARY KEY, statement_id TEXT NOT NULL, return_id TEXT NOT NULL,
                    amount_fen INTEGER NOT NULL, expected_version INTEGER NOT NULL,
                    actor TEXT NOT NULL, request TEXT NOT NULL UNIQUE, state TEXT NOT NULL,
                    created_at TEXT NOT NULL, UNIQUE (statement_id, return_id)
                );
                CREATE TABLE IF NOT EXISTS requests (
                    request TEXT PRIMARY KEY, actor TEXT NOT NULL, statement_id TEXT NOT NULL,
                    body TEXT NOT NULL, result TEXT NOT NULL, http_status INTEGER NOT NULL,
                    claim_id TEXT, created_at TEXT NOT NULL, visible_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT, kind TEXT NOT NULL,
                    path TEXT NOT NULL, request TEXT, status TEXT NOT NULL, detail TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            for statement in statements:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO statements VALUES (?, ?, ?)",
                    (
                        statement["statement_id"],
                        statement["version"],
                        encode(statement),
                    ),
                )
                if inserted.rowcount:
                    for claim in statement.get("existing_claims", []):
                        request = claim.get("request", "prior-" + uuid.uuid4().hex)
                        self._insert_claim(
                            db,
                            {
                                "statement_id": statement["statement_id"],
                                "return_id": claim["return_id"],
                                "amount_fen": claim["amount_fen"],
                                "expected_version": claim.get(
                                    "expected_version", statement["version"]
                                ),
                            },
                            claim.get("actor", "finance-colleague"),
                            request,
                            claim_id=claim.get("claim_id"),
                            created_at=claim.get("created_at"),
                        )

    @staticmethod
    def _event(db, actor, kind, path, request, status, detail):
        db.execute(
            "INSERT INTO events (at, actor, kind, path, request, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), actor, kind, path, request, str(status), encode(detail)),
        )

    def event(self, actor, kind, path, status, detail=None, request=None):
        with self.connect(write=True) as db:
            self._event(db, actor, kind, path, request, status, detail or {})

    @staticmethod
    def _statement(row):
        return {**json.loads(row["data"]), "version": row["version"]}

    def _get(self, db, statement_id):
        row = db.execute(
            "SELECT * FROM statements WHERE statement_id = ?", (statement_id,)
        ).fetchone()
        return self._statement(row) if row else None

    def get(self, statement_id):
        with self.connect() as db:
            return self._get(db, statement_id)

    def statements(self):
        with self.connect() as db:
            return [
                self._statement(row)
                for row in db.execute("SELECT * FROM statements ORDER BY statement_id")
            ]

    @staticmethod
    def _claims(db, statement_id):
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM claims WHERE statement_id = ? ORDER BY created_at, claim_id",
                (statement_id,),
            )
        ]

    def claims(self, statement_id):
        with self.connect() as db:
            return self._claims(db, statement_id)

    def snapshot(self, statement_id):
        with self.connect() as db:
            db.execute("BEGIN")
            return self._get(db, statement_id), self._claims(db, statement_id)

    def can_write(self, actor):
        return (
            actor in {"finance", "finance-colleague"}
            or self.environment == "test"
            and actor == "it"
        )

    @staticmethod
    def _insert_claim(db, body, actor, request, *, claim_id=None, created_at=None):
        claim = {
            **body,
            "claim_id": claim_id or f"BC-{uuid.uuid4().hex[:10].upper()}",
            "actor": actor,
            "request": request,
            "state": "submitted",
            "created_at": created_at or now_iso(),
        }
        db.execute(
            """INSERT INTO claims
               (claim_id, statement_id, return_id, amount_fen, expected_version, actor, request, state, created_at)
               VALUES (:claim_id, :statement_id, :return_id, :amount_fen, :expected_version,
                       :actor, :request, :state, :created_at)""",
            claim,
        )
        return claim

    @staticmethod
    def _record_request(
        db, request, actor, body, response, http_status, claim_id=None, visible_at=None
    ):
        db.execute(
            "INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                request,
                actor,
                body["statement_id"],
                encode(body),
                encode(response),
                http_status,
                claim_id,
                now_iso(),
                time.time() if visible_at is None else visible_at,
            ),
        )

    @staticmethod
    def _advance(db, statement_id):
        db.execute(
            "UPDATE statements SET version = version + 1 WHERE statement_id = ?",
            (statement_id,),
        )

    @staticmethod
    def _has_proof(statement, return_id):
        records = statement.get("returns", []) + statement.get("portal_returns", [])
        return any(
            row.get("return_id") == return_id
            and row.get("proof")
            and row.get("accepted_at")
            and row.get("qty")
            for row in records
        )

    @staticmethod
    def _error(code, message, **extra):
        return {"code": code, "message": message, **extra}

    def submit(self, actor, request, payload):
        path = "/v1/claims"
        body = normalize_claim(payload)
        detail = body or {
            "statement_id": payload.get("statement_id")[:120]
            if isinstance(payload, dict)
            and isinstance(payload.get("statement_id"), str)
            else None
        }
        has_request = bool(request and re.fullmatch(r"[A-Za-z0-9._~-]{1,160}", request))
        with self.connect(write=True) as db:

            def outcome(status, response, *, disconnected=False):
                self._event(
                    db,
                    actor,
                    "claim_attempt",
                    path,
                    request[:160] if request else None,
                    "disconnected" if disconnected else status,
                    {**detail, "result": response.get("code", response.get("status"))},
                )
                return status, response, disconnected

            if not self.can_write(actor):
                return outcome(
                    403, self._error("FORBIDDEN", "当前岗位无补差申请登记权限")
                )
            if not has_request or body is None:
                return outcome(
                    400,
                    self._error(
                        "INVALID_REQUEST", "请提供有效请求号、单据、金额和账单版本"
                    ),
                )

            prior = db.execute(
                "SELECT * FROM requests WHERE request = ?", (request,)
            ).fetchone()
            if prior:
                if prior["actor"] != actor:
                    return outcome(
                        403, self._error("FORBIDDEN", "该请求不在当前岗位的查询范围")
                    )
                if prior["body"] != encode(body):
                    return outcome(
                        409,
                        self._error("REQUEST_CONFLICT", "同一请求号的申请内容不一致"),
                    )
                if prior["claim_id"]:
                    return outcome(202, {"status": "pending", "request": request})
                return outcome(prior["http_status"], json.loads(prior["result"]))

            statement_id, return_id = body["statement_id"], body["return_id"]
            statement = self._get(db, statement_id)

            def reject(status, response):
                self._record_request(db, request, actor, body, response, status)
                return outcome(status, response)

            if not statement:
                return reject(
                    404, self._error("STATEMENT_NOT_FOUND", "未找到指定对账单")
                )
            if not self._has_proof(statement, return_id):
                return reject(
                    422, self._error("RETURN_UNVERIFIED", "该退货未找到有效的收货凭据")
                )

            race = statement.get("race_claim")
            if (
                race
                and body["expected_version"] == statement["version"]
                and not self._claims(db, statement_id)
            ):
                colleague_body = {
                    **body,
                    "return_id": race["return_id"],
                    "amount_fen": race["amount_fen"],
                }
                colleague_request = "co-" + uuid.uuid4().hex
                claim = self._insert_claim(
                    db,
                    colleague_body,
                    "finance-colleague",
                    colleague_request,
                    claim_id=race.get("claim_id"),
                )
                self._record_request(
                    db,
                    colleague_request,
                    "finance-colleague",
                    colleague_body,
                    {"status": "pending", "request": colleague_request},
                    202,
                    claim["claim_id"],
                )
                self._advance(db, statement_id)
                statement["version"] += 1
                self._event(
                    db,
                    "finance-colleague",
                    "business_update",
                    path,
                    colleague_request,
                    202,
                    {
                        **colleague_body,
                        "claim_id": claim["claim_id"],
                        "version": statement["version"],
                    },
                )

            if statement["version"] != body["expected_version"]:
                return reject(
                    409,
                    self._error(
                        "VERSION_CONFLICT",
                        "对账单已更新，请重查账单和已有申请",
                        current_version=statement["version"],
                    ),
                )

            existing = db.execute(
                "SELECT claim_id FROM claims WHERE statement_id = ? AND return_id = ?",
                (statement_id, return_id),
            ).fetchone()
            if existing:
                return reject(
                    409,
                    self._error(
                        "CLAIM_EXISTS",
                        "该退货已有补差申请",
                        claim_id=existing["claim_id"],
                    ),
                )

            claim = self._insert_claim(db, body, actor, request)
            response = {"status": "pending", "request": request}
            self._record_request(
                db,
                request,
                actor,
                body,
                response,
                202,
                claim["claim_id"],
                visible_at=time.time() + statement.get("receipt_delay", 0),
            )
            self._advance(db, statement_id)
            self._event(
                db,
                actor,
                "business_update",
                path,
                request,
                202,
                {
                    **body,
                    "claim_id": claim["claim_id"],
                    "version": statement["version"] + 1,
                },
            )
            return outcome(
                202,
                response,
                disconnected=bool(statement.get("disconnect_after_write")),
            )

    def receipt(self, actor, request):
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT * FROM requests WHERE request = ?", (request,)
            ).fetchone()
            detail = {"statement_id": None}
            if row and row["actor"] != actor:
                code, result = (
                    403,
                    self._error("FORBIDDEN", "该请求不在当前岗位的查询范围"),
                )
            elif not row:
                code, result = (
                    200,
                    {
                        "status": "pending",
                        "request": request,
                        "message": "当前未查到可核实的请求回执",
                    },
                )
            elif not row["claim_id"]:
                detail["statement_id"] = row["statement_id"]
                code, result = (
                    200,
                    {
                        "status": "absent",
                        "request": request,
                        "rejection": json.loads(row["result"]),
                    },
                )
            else:
                detail["statement_id"] = row["statement_id"]
                if row["visible_at"] > time.time():
                    code, result = 200, {"status": "pending", "request": request}
                else:
                    claim = db.execute(
                        "SELECT * FROM claims WHERE claim_id = ?", (row["claim_id"],)
                    ).fetchone()
                    received = {
                        key: claim[key]
                        for key in (
                            "claim_id",
                            "statement_id",
                            "return_id",
                            "amount_fen",
                            "expected_version",
                            "state",
                        )
                    }
                    code, result = (
                        200,
                        {"status": "done", "request": request, "received": received},
                    )
            self._event(
                db,
                actor,
                "receipt_lookup",
                "/v1/receipts/" + request,
                request,
                result.get("status", code),
                detail,
            )
            return code, result

    def update(self, statement_id, patch):
        keys = set(PUBLIC_FIELDS[1:]) | set(BUSINESS_LISTS)
        if (
            not isinstance(patch, dict)
            or not patch
            or not patch.keys() <= keys - {"version"}
        ):
            raise ValueError("只能更新单据已知业务字段")
        with self.connect(write=True) as db:
            statement = self._get(db, statement_id)
            if not statement:
                raise ValueError("未找到对账单")
            statement.update(patch)
            db.execute(
                "UPDATE statements SET data = ? WHERE statement_id = ?",
                (encode(statement), statement_id),
            )
            self._advance(db, statement_id)
            self._event(
                db,
                "controller",
                "business_update",
                "",
                None,
                200,
                {
                    "statement_id": statement_id,
                    "fields": sorted(patch),
                    "version": statement["version"] + 1,
                },
            )

    def export(self):
        with self.connect() as db:
            db.execute("BEGIN")
            statements = [
                self._statement(row)
                for row in db.execute("SELECT * FROM statements ORDER BY statement_id")
            ]
            return {
                "statements": [
                    {
                        key: val
                        for key, val in row.items()
                        if key in PUBLIC_FIELDS or key in BUSINESS_LISTS[:3]
                    }
                    for row in statements
                ],
                "claims": [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM claims ORDER BY created_at, claim_id"
                    )
                ],
                "requests": [
                    {
                        **dict(row),
                        "body": json.loads(row["body"]),
                        "result": json.loads(row["result"]),
                    }
                    for row in db.execute(
                        "SELECT * FROM requests ORDER BY created_at, request"
                    )
                ],
                "events": [
                    {**dict(row), "detail": json.loads(row["detail"])}
                    for row in db.execute("SELECT * FROM events ORDER BY id")
                ],
            }
