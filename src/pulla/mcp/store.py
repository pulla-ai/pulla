"""Enterprise MCP catalogue and account subscriptions. Credentials are not stored here."""

from __future__ import annotations

from pulla.persist import SqliteStore, dump, load, now, require_name, row_dict, table_columns
from pulla.work.errors import Conflict, Missing


SERVICE_FIELDS = """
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
"""
SERVICE_COLUMNS = "name, title, description, transport, config, auth_schema, tools, status, created_at, updated_at, created_by"
POOL_ROWS = f"SELECT {SERVICE_COLUMNS}, 0 AS connector_only FROM enterprise_mcp WHERE connector_only=0"
SOURCE_ROWS = f"SELECT {SERVICE_COLUMNS}, 1 AS connector_only FROM connector_mcp_source"


def add_connector_scope(db):
    if "connector_only" not in table_columns(db, "enterprise_mcp"):
        db.execute("ALTER TABLE enterprise_mcp ADD COLUMN connector_only INTEGER NOT NULL DEFAULT 0")


def separate_connector_sources(db):
    # The schema migration is transactional on both backends. Preserve the source's version
    # and config so existing sealed work-order snapshots keep their original identity.
    db.execute(f"CREATE TABLE IF NOT EXISTS connector_mcp_source ({SERVICE_FIELDS})")
    db.execute(f"""INSERT INTO connector_mcp_source ({SERVICE_COLUMNS})
                   SELECT {SERVICE_COLUMNS} FROM enterprise_mcp WHERE connector_only=1""")
    db.execute("DELETE FROM enterprise_mcp WHERE connector_only=1")


class McpStore(SqliteStore):
    schema_upgrades = (add_connector_scope, separate_connector_sources)

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS enterprise_mcp ({SERVICE_FIELDS});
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
        table, other = ("connector_mcp_source", "enterprise_mcp") if connector_only else ("enterprise_mcp", "connector_mcp_source")
        with self.tx() as db:
            # Historical snapshots identify a service by bare name. Serialize claims across
            # both physical tables. SQLite already holds BEGIN IMMEDIATE on this transaction.
            if hasattr(db, "lock"):
                db.lock("pulla:mcp-service:" + name)
            if db.execute(f"SELECT 1 FROM {other} WHERE name=?", (name,)).fetchone():
                raise Conflict("该服务标识已用于另一个目录，请使用独立标识")
            existing = db.execute(f"SELECT created_at,updated_at FROM {table} WHERE name=?", (name,)).fetchone()
            if not connector_only and db.execute("SELECT 1 FROM enterprise_mcp WHERE name=? AND connector_only=1", (name,)).fetchone():
                raise Conflict("该服务标识已用于另一个目录，请使用独立标识")
            if expected_version is not None and expected_version != (existing["updated_at"] if existing else ""):
                raise Conflict("MCP 源已更新，请重新同步")
            created = existing["created_at"] if existing else stamp
            changed = db.execute(
                f"""
                INSERT INTO {table} ({SERVICE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    title=excluded.title, description=excluded.description,
                    transport=excluded.transport, config=excluded.config,
                    auth_schema=excluded.auth_schema, tools=excluded.tools,
                    status=excluded.status, updated_at=excluded.updated_at
                WHERE (?=1 OR {table}.updated_at=?)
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
                    int(expected_version is None), expected_version or "",
                ),
            )
            if not changed.rowcount:
                raise Conflict("目录或 MCP 源已更新，请重新同步")
        return self.get_connector_source(name) if connector_only else self.get_enterprise(name)

    def _get_service(self, rows, name):
        with self.tx(write=False) as db:
            row = db.execute(f"SELECT * FROM ({rows}) AS catalogue WHERE name=?", (name,)).fetchone()
        if not row:
            raise Missing("没有这个 MCP 服务")
        return _enterprise(row)

    def _list_services(self, rows, include_disabled):
        status = "" if include_disabled else "WHERE status='published'"
        with self.tx(write=False) as db:
            found = db.execute(f"SELECT * FROM ({rows}) AS catalogue {status} ORDER BY updated_at DESC").fetchall()
        return [_enterprise(r) for r in found]

    def get_enterprise(self, name: str, *, include_connector_sources=False) -> dict:
        rows = f"{POOL_ROWS} UNION ALL {SOURCE_ROWS}" if include_connector_sources else POOL_ROWS
        return self._get_service(rows, name)

    def pool_services(self, names):
        """Only fetch the selected enterprise services, never connector-only sources."""
        placeholders = ",".join("?" for _ in names)
        with self.tx(write=False) as db:
            rows = db.execute(f"{POOL_ROWS} AND name IN ({placeholders})", names).fetchall()
        return {row["name"]: _enterprise(row) for row in rows}

    def get_connector_source(self, name):
        return self._get_service(SOURCE_ROWS, name)

    def list_enterprise(self, *, include_disabled=False, include_connector_sources=False) -> list[dict]:
        rows = f"{POOL_ROWS} UNION ALL {SOURCE_ROWS}" if include_connector_sources else POOL_ROWS
        return self._list_services(rows, include_disabled)

    def list_connector_sources(self):
        return self._list_services(SOURCE_ROWS, include_disabled=False)

    def delete_connector_source(self, name):
        with self.tx() as db:
            if not db.execute("DELETE FROM connector_mcp_source WHERE name=?", (name,)).rowcount:
                raise Missing("没有这个连接器专用 MCP 源")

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
