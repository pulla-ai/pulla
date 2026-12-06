"""Enterprise MCP catalogue and account subscriptions. Credentials are not stored here."""

from __future__ import annotations

from pulla.persist import SqliteStore, dump, load, now, require_name, row_dict, table_columns
from pulla.work.errors import Conflict, Missing


def add_connector_scope(db):
    if "connector_only" not in table_columns(db, "enterprise_mcp"):
        db.execute("ALTER TABLE enterprise_mcp ADD COLUMN connector_only INTEGER NOT NULL DEFAULT 0")


class McpStore(SqliteStore):
    schema_upgrades = (add_connector_scope,)

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS enterprise_mcp (
                    name TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    transport TEXT NOT NULL,
                    config TEXT NOT NULL,
                    auth_schema TEXT NOT NULL,
                    tools TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    created_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mcp_subscription (
                    actor TEXT NOT NULL,
                    service TEXT NOT NULL,
                    tools TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(actor, service)
                );
                CREATE TABLE IF NOT EXISTS mcp_health (
                    service TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    tool_count INTEGER NOT NULL DEFAULT 0,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'check',
                    checked_at TEXT NOT NULL,
                    last_ok_at TEXT
                );
                """
            )
            self._ready = True

    def upsert_enterprise(self, actor: str, record: dict, *, connector_only=False, expected_version=None) -> dict:
        name = require_name(record["name"], label="服务名")
        stamp = now()
        with self.tx() as db:
            existing = db.execute("SELECT created_at,updated_at,connector_only FROM enterprise_mcp WHERE name = ?", (name,)).fetchone()
            if existing and bool(existing["connector_only"]) != connector_only:
                raise Conflict("该服务标识已用于另一个目录，请使用独立标识")
            if expected_version is not None and expected_version != (existing["updated_at"] if existing else ""):
                raise Conflict("MCP 源已更新，请重新同步")
            created = existing["created_at"] if existing else stamp
            db.execute(
                """
                INSERT INTO enterprise_mcp(
                    name, title, description, transport, config, auth_schema, tools,
                    status, created_at, updated_at, created_by, connector_only
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    title=excluded.title, description=excluded.description,
                    transport=excluded.transport, config=excluded.config,
                    auth_schema=excluded.auth_schema, tools=excluded.tools,
                    status=excluded.status, updated_at=excluded.updated_at
                """,
                (
                    name,
                    record.get("title") or name,
                    record.get("description") or "",
                    record["transport"],
                    dump(record.get("config") or {}),
                    dump(record.get("auth_schema") or []),
                    dump(record.get("tools") or []),
                    record.get("status") or "published",
                    created,
                    stamp,
                    actor,
                    int(connector_only),
                ),
            )
        return self.get_enterprise(name, include_connector_sources=connector_only)

    def get_enterprise(self, name: str, *, include_connector_sources=False) -> dict:
        with self.tx(write=False) as db:
            row = db.execute("SELECT * FROM enterprise_mcp WHERE name = ?", (name,)).fetchone()
        if not row or (row["connector_only"] and not include_connector_sources):
            raise Missing("没有这个 MCP 服务")
        return _enterprise(row)

    def list_enterprise(self, *, include_disabled=False, include_connector_sources=False) -> list[dict]:
        conditions = []
        if not include_connector_sources:
            conditions.append("connector_only=0")
        if not include_disabled:
            conditions.append("status='published'")
        sql = "SELECT * FROM enterprise_mcp" + (" WHERE " + " AND ".join(conditions) if conditions else "")
        sql += " ORDER BY updated_at DESC"
        with self.tx(write=False) as db:
            rows = db.execute(sql).fetchall()
        return [_enterprise(r) for r in rows]

    def set_status(self, name: str, status: str) -> dict:
        with self.tx() as db:
            cur = db.execute(
                "UPDATE enterprise_mcp SET status = ?, updated_at = ? WHERE name = ? AND connector_only=0",
                (status, now(), name),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个 MCP 服务")
        return self.get_enterprise(name)

    def put_subscription(self, actor: str, service: str, *, tools=None, enabled=True) -> dict:
        stamp = now()
        with self.tx() as db:
            existing = db.execute(
                "SELECT created_at FROM mcp_subscription WHERE actor = ? AND service = ?",
                (actor, service),
            ).fetchone()
            db.execute(
                """
                INSERT INTO mcp_subscription(actor, service, tools, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(actor, service) DO UPDATE SET
                    tools=excluded.tools, enabled=excluded.enabled, updated_at=excluded.updated_at
                """,
                (
                    actor,
                    service,
                    dump(tools) if tools is not None else None,
                    1 if enabled else 0,
                    existing["created_at"] if existing else stamp,
                    stamp,
                ),
            )
        return self.get_subscription(actor, service)

    def get_subscription(self, actor: str, service: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM mcp_subscription WHERE actor = ? AND service = ?",
                (actor, service),
            ).fetchone()
        if not row:
            raise Missing("还没有订阅这个服务")
        return _subscription(row)

    def list_subscriptions(self, actor: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT * FROM mcp_subscription WHERE actor = ? ORDER BY updated_at DESC",
                (actor,),
            ).fetchall()
        return [_subscription(r) for r in rows]

    def delete_subscription(self, actor: str, service: str):
        with self.tx() as db:
            cur = db.execute(
                "DELETE FROM mcp_subscription WHERE actor = ? AND service = ?",
                (actor, service),
            )
            if cur.rowcount == 0:
                raise Missing("还没有订阅这个服务")


    def put_health(self, service: str, record: dict) -> dict:
        stamp = now()
        ok = record.get("status") == "ok"
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO mcp_health(service, status, error, tool_count, elapsed_ms, source, checked_at, last_ok_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service) DO UPDATE SET
                    status=excluded.status, error=excluded.error, tool_count=excluded.tool_count,
                    elapsed_ms=excluded.elapsed_ms, source=excluded.source, checked_at=excluded.checked_at,
                    last_ok_at=COALESCE(excluded.last_ok_at, mcp_health.last_ok_at)
                """,
                (
                    service,
                    record.get("status") or "unknown",
                    str(record.get("error") or "")[:500],
                    int(record.get("tool_count") or 0),
                    int(record.get("elapsed_ms") or 0),
                    record.get("source") or "check",
                    stamp,
                    stamp if ok else None,
                ),
            )
        return self.get_health(service) or {}

    def get_health(self, service: str) -> dict | None:
        with self.tx(write=False) as db:
            row = db.execute("SELECT * FROM mcp_health WHERE service = ?", (service,)).fetchone()
        return row_dict(row) if row else None

    def all_health(self) -> dict[str, dict]:
        with self.tx(write=False) as db:
            rows = db.execute("SELECT * FROM mcp_health").fetchall()
        return {row["service"]: row_dict(row) for row in rows}


def _enterprise(row) -> dict:
    item = row_dict(row)
    item["config"] = load(item["config"], {})
    item["auth_schema"] = load(item["auth_schema"], [])
    item["tools"] = load(item["tools"], [])
    return item


def _subscription(row) -> dict:
    item = row_dict(row)
    item["tools"] = load(item["tools"], None)
    item["enabled"] = bool(item["enabled"])
    return item
