"""Scheduled session jobs and their run records."""

from __future__ import annotations

from uuid import uuid4

from pulla.persist import SqliteStore, now, row_dict
from pulla.work.errors import Missing


class JobStore(SqliteStore):
    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS scheduled_job (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    title TEXT NOT NULL,
                    schedule TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    session_id TEXT,
                    session_mode TEXT NOT NULL DEFAULT 'new',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_run_at TEXT,
                    next_run_at TEXT
                );
                CREATE INDEX IF NOT EXISTS scheduled_job_actor ON scheduled_job(actor, next_run_at);
                CREATE TABLE IF NOT EXISTS job_run (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    session_id TEXT,
                    error TEXT,
                    text TEXT
                );
                CREATE INDEX IF NOT EXISTS job_run_job ON job_run(job_id, started_at DESC);
                """
            )
            self._ready = True

    def create(self, actor: str, record: dict) -> dict:
        item = {
            "id": str(uuid4()),
            "actor": actor,
            "title": record.get("title") or "定时任务",
            "schedule": record["schedule"],
            "prompt": record["prompt"],
            "session_id": record.get("session_id"),
            "session_mode": record.get("session_mode") or ("continue" if record.get("session_id") else "new"),
            "enabled": 1 if record.get("enabled", True) else 0,
            "created_at": now(),
            "updated_at": now(),
            "last_run_at": None,
            "next_run_at": record.get("next_run_at"),
        }
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO scheduled_job(
                    id, actor, title, schedule, prompt, session_id, session_mode,
                    enabled, created_at, updated_at, last_run_at, next_run_at
                ) VALUES (
                    :id, :actor, :title, :schedule, :prompt, :session_id, :session_mode,
                    :enabled, :created_at, :updated_at, :last_run_at, :next_run_at
                )
                """,
                item,
            )
        return self.get(actor, item["id"])

    def get(self, actor: str, job_id: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM scheduled_job WHERE id = ? AND actor = ?",
                (job_id, actor),
            ).fetchone()
        if not row:
            raise Missing("没有这个定时任务")
        return _job(row)

    def get_any(self, job_id: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute("SELECT * FROM scheduled_job WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise Missing("没有这个定时任务")
        return _job(row)

    def list(self, actor: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT * FROM scheduled_job WHERE actor = ? ORDER BY created_at DESC",
                (actor,),
            ).fetchall()
        return [_job(r) for r in rows]

    def due(self, when: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                """
                SELECT * FROM scheduled_job
                WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at
                """,
                (when,),
            ).fetchall()
        return [_job(r) for r in rows]

    def update(self, actor: str, job_id: str, fields: dict) -> dict:
        allowed = {
            "title",
            "schedule",
            "prompt",
            "session_id",
            "session_mode",
            "enabled",
            "next_run_at",
            "last_run_at",
        }
        sets = []
        values = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "enabled":
                value = 1 if value else 0
            sets.append(f"{key} = ?")
            values.append(value)
        if not sets:
            return self.get(actor, job_id)
        sets.append("updated_at = ?")
        values.append(now())
        values.extend([job_id, actor])
        with self.tx() as db:
            cur = db.execute(
                f"UPDATE scheduled_job SET {', '.join(sets)} WHERE id = ? AND actor = ?",
                values,
            )
            if cur.rowcount == 0:
                raise Missing("没有这个定时任务")
        return self.get(actor, job_id)

    def add_run(self, record: dict) -> dict:
        item = {
            "id": record.get("id") or str(uuid4()),
            "job_id": record["job_id"],
            "started_at": record.get("started_at") or now(),
            "finished_at": record.get("finished_at"),
            "status": record["status"],
            "session_id": record.get("session_id"),
            "error": record.get("error"),
            "text": record.get("text"),
        }
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO job_run(id, job_id, started_at, finished_at, status, session_id, error, text)
                VALUES (:id, :job_id, :started_at, :finished_at, :status, :session_id, :error, :text)
                """,
                item,
            )
        return item

    def runs(self, actor: str, job_id: str, *, limit: int = 50) -> list[dict]:
        self.get(actor, job_id)
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT * FROM job_run WHERE job_id = ? ORDER BY started_at DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        return [row_dict(r) for r in rows]

    def delete(self, actor: str, job_id: str) -> dict:
        item = self.get(actor, job_id)
        with self.tx() as db:
            db.execute("DELETE FROM job_run WHERE job_id = ?", (job_id,))
            cur = db.execute(
                "DELETE FROM scheduled_job WHERE id = ? AND actor = ?",
                (job_id, actor),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个定时任务")
        return {"ok": True, "id": item["id"]}


def _job(row) -> dict:
    item = row_dict(row)
    item["enabled"] = bool(item["enabled"])
    return item
