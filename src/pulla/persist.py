"""Shared relational storage and UTC time helpers.

Never used to load a .env file. Timestamps are stored in UTC ISO-8601.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Lock


SAFE_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
SHANGHAI = "Asia/Shanghai"


def now() -> str:
    return datetime.now(UTC).isoformat()


def parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            tz = ZoneInfo(SHANGHAI)
        except ZoneInfoNotFoundError:
            tz = timezone(timedelta(hours=8))
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def require_name(value: str, *, label: str = "名称") -> str:
    name = (value or "").strip().lower()
    if not SAFE_NAME.fullmatch(name):
        raise ValueError(f"{label}必须以小写字母开头，只能含小写字母、数字和连字符，最长 63 个字符")
    return name


def postgres_enabled():
    return bool(os.environ.get("PULLA_DATABASE_URL"))


def table_columns(db, table):
    if not re.fullmatch(r"[a-z_]+", table):
        raise ValueError("Invalid table name")
    if isinstance(db, sqlite3.Connection):
        return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    return {r[0] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=?", (table,))}


def connect(path, *, work_kind=""):
    if postgres_enabled():
        from pulla.pg import Connection
        return Connection(path, work_kind)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db


class DatabaseStore:
    # Append-only numbered upgrades (version 2, 3, ...). Never insert or reorder.
    schema_upgrades = ()
    postgres_upgrades = ()

    def __init__(self, path):
        self.path = Path(path)
        self._migration_lock = Lock()
        self._sqlite_migrated = False
        self._init_lock = Lock()
        self._ready = False

    def initialize(self, db: sqlite3.Connection):
        raise NotImplementedError

    @contextmanager
    def tx(self, write=True):
        kind = getattr(self, "kind", "")
        if kind and self.path.parent.name != "work":
            # Preview runs live in directories specific to a template, draft and route.
            for parent in self.path.parents:
                if parent.name in {"trials", "rehearsals"}:
                    kind = str(self.path.relative_to(parent.parent).with_suffix(""))
                    break
        db = connect(self.path, work_kind=kind)
        try:
            if postgres_enabled():
                with self._migration_lock:
                    if not self._ready:
                        self._migrate_postgres(db, kind)
                db.begin(write)
            else:
                with self._migration_lock:
                    if not self._sqlite_migrated:
                        self._migrate_sqlite(db, kind)
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def _migrate_sqlite(self, db, kind):
        # Existing databases receive their last pre-versioned schema upgrade once.
        # A new module migration is recorded only after its DDL and data backfill finish.
        module = "work" if kind else type(self).__module__
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(module TEXT, version INTEGER, applied_at TEXT NOT NULL, PRIMARY KEY(module,version))")
        if not db.execute("SELECT 1 FROM schema_migrations WHERE module=? AND version=1", (module,)).fetchone():
            self.initialize(db)
            db.execute("INSERT INTO schema_migrations VALUES(?,1,?) ON CONFLICT(module,version) DO NOTHING", (module, now()))
        if self.schema_upgrades:
            db.execute("BEGIN IMMEDIATE")
            self._apply_upgrades(db, module, self.schema_upgrades)
            db.commit()
        self._sqlite_migrated = True

    @staticmethod
    def _apply_upgrades(db, module, upgrades):
        for version, upgrade in enumerate(upgrades, start=2):
            if not db.execute("SELECT 1 FROM schema_migrations WHERE module=? AND version=?", (module, version)).fetchone():
                upgrade(db)
                db.execute("INSERT INTO schema_migrations VALUES(?,?,?)", (module, version, now()))

    def _migrate_postgres(self, db, kind):
        from pulla.pg import initialize_work
        module = "work" if kind else type(self).__module__
        db.begin()
        db.lock("pulla:schema")
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(module text, version integer, applied_at text NOT NULL, PRIMARY KEY(module,version))")
        try:
            if not db.execute("SELECT 1 FROM schema_migrations WHERE module=? AND version=1", (module,)).fetchone():
                if kind:
                    initialize_work(db)
                else:
                    self.initialize(db)
                db.execute("INSERT INTO schema_migrations VALUES(?,1,?)", (module, now()))
            self._apply_upgrades(db, module, self.schema_upgrades + self.postgres_upgrades)
            db.commit()
            self._ready = True
        except Exception:
            self._ready = False
            raise


# Older extensions use this import name.
SqliteStore = DatabaseStore


def row_dict(row: sqlite3.Row) -> dict:
    return dict(row)


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)

def load(value, default=None):
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def missing(message: str):
    from pulla.work.errors import Missing
    raise Missing(message)
