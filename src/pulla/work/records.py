"""SQLite transactions, immutable files and revisions. No business-system tables."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pulla import blobs
from pulla.work import archive
from pulla.persist import DatabaseStore
from pulla.work.errors import Missing
from pulla.work.hashing import pack


def now():
    return datetime.now(UTC).isoformat()


def deletion_receipt(doc):
    return {
        "order_id": doc["order_id"],
        "revision": doc.get("deleted_revision", doc["revision"]),
        "deleted_at": doc["deleted_at"],
    }


class RecordStore(DatabaseStore):
    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS work(id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    request TEXT NOT NULL, body TEXT NOT NULL, updated TEXT NOT NULL,
                    UNIQUE(owner,request));
                CREATE INDEX IF NOT EXISTS work_owner ON work(owner,updated);
                CREATE TABLE IF NOT EXISTS artifact(work_id TEXT NOT NULL, sha TEXT NOT NULL,
                    bytes BLOB NOT NULL, PRIMARY KEY(work_id,sha));
                CREATE TABLE IF NOT EXISTS line_review(
                    work_id TEXT, step TEXT, revision INTEGER, body TEXT,
                    PRIMARY KEY(work_id,step));
                CREATE TABLE IF NOT EXISTS action_dispatch(
                    work_id TEXT, request TEXT, body TEXT NOT NULL, PRIMARY KEY(work_id,request));
                CREATE TABLE IF NOT EXISTS event(work_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(work_id,revision));
            """)
            archive.initialize(db)
            self._ready = True


    def load_with_owner(self, db, actor, order_id, *, access="owner", include_deleted=False):
        row = db.execute(
            "SELECT owner, body FROM work WHERE id=?", (str(order_id),)
        ).fetchone()
        if not row:
            raise Missing("没有这张工单")
        owner, raw = row[0], row[1]
        if actor != owner:
            raise Missing("没有这张工单")
        doc = archive.read_document(db, raw)
        doc["owner"] = owner
        if doc.get("deleted_at") and not include_deleted:
            raise Missing("工单已删除")
        return doc, owner

    def load(self, db, actor, order_id, *, access="owner", include_deleted=False):
        doc, _ = self.load_with_owner(
            db, actor, order_id, access=access, include_deleted=include_deleted
        )
        return doc

    def save(self, db, doc, kind, detail):
        doc["revision"] += 1
        timestamp = now()
        db.execute(
            "UPDATE work SET body=?,updated=? WHERE id=?", (pack(doc), timestamp, doc["order_id"])
        )
        data = {"revision": doc["revision"], "at": timestamp, "action": kind, **detail}
        db.execute(
            "INSERT INTO event VALUES(?,?,?)", (doc["order_id"], doc["revision"], pack(data))
        )
        archive.snapshot(db, doc)

    def blob(self, db, doc, sha):
        row = db.execute(
            "SELECT bytes FROM artifact WHERE work_id=? AND sha=?", (doc["order_id"], sha)
        ).fetchone()
        if not row:
            raise ValueError("本单没有该 SHA-256 的附件，请先存入实际文件")
        return blobs.path_for(db, sha).read_bytes() if hasattr(db, "raw") else row[0]

    def changed_since(self, actor, order_id, revision):
        # Poll the event index, not large work documents or archived attachments.
        with self.tx(False) as db:
            row = db.execute(
                """SELECT e.revision FROM event e JOIN work w ON w.id=e.work_id
                   WHERE w.owner=? AND w.id=? ORDER BY e.revision DESC LIMIT 1""",
                (actor, order_id),
            ).fetchone()
            return not row or row[0] > revision

    def events(self, db, order_id, before=None, limit=50, step=None):
        sql = "SELECT body FROM event WHERE work_id=?"
        args = [order_id]
        if step:
            sql += " AND json_extract(body, '$.stage') = ?"
            args.append(step)
        if before is not None:
            sql += " AND revision < ?"
            args.append(before)
        sql += " ORDER BY revision DESC LIMIT ?"
        args.append(limit)
        import json

        return [json.loads(row[0]) for row in db.execute(sql, args)]


    def list_documents(self, actor: str, limit: int = 50):
        from pulla.work import archive

        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT body FROM work WHERE owner=? ORDER BY updated DESC LIMIT ?",
                (actor, limit),
            ).fetchall()
            docs = []
            for row in rows:
                try:
                    doc = archive.read_document(db, row[0])
                except Exception:
                    continue
                if doc.get("deleted_at"):
                    continue
                docs.append(doc)
            return docs
