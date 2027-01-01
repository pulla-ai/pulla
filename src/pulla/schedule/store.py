"""Scheduled session jobs and their run records."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from pulla.persist import SqliteStore, now, row_dict
from pulla.schedule.cron import parse_schedule
from pulla.work.errors import Conflict, Missing


class JobStore(SqliteStore):
    def __init__(self, path, *, session_busy=None):
        super().__init__(path)
        self.session_busy = session_busy
        self._startup_recovered = False
        from pulla.persist import postgres_enabled

        if postgres_enabled() or self.path.exists():
            self.recover_interrupted_runs()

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

    @staticmethod
    def _recover_interrupted_runs_in(db) -> int:
        rows = db.execute("SELECT id, job_id FROM job_run WHERE status = 'running'").fetchall()
        if not rows:
            return 0
        stamp = now()
        db.execute(
            """
            UPDATE job_run
            SET status = 'error',
                finished_at = COALESCE(finished_at, ?),
                error = COALESCE(NULLIF(error, ''), '服务重启中断，未自动重放，请核对结果后按需手动执行')
            WHERE status = 'running'
            """,
            (stamp,),
        )
        # Disable orphaned one-time jobs that already cleared next_run_at before crashing.
        job_ids = list({str(r["job_id"]) for r in rows})
        placeholders = ",".join("?" for _ in job_ids)
        db.execute(
            f"""
            UPDATE scheduled_job
            SET enabled = 0, updated_at = ?
            WHERE id IN ({placeholders})
              AND enabled = 1
              AND next_run_at IS NULL
              AND LOWER(TRIM(schedule)) LIKE 'at %'
            """,
            [stamp, *job_ids],
        )
        return len(rows)

    def recover_interrupted_runs(self) -> int:
        with self.tx() as db:
            count = self._recover_interrupted_runs_in(db)
        self._startup_recovered = True
        return count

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
                """
                SELECT scheduled_job.*,
                       EXISTS(SELECT 1 FROM job_run WHERE job_id = scheduled_job.id AND status = 'running') AS running
                FROM scheduled_job WHERE id = ? AND actor = ?
                """,
                (job_id, actor),
            ).fetchone()
        if not row:
            raise Missing("没有这个定时任务")
        return _job(row)

    def get_any(self, job_id: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                """
                SELECT scheduled_job.*,
                       EXISTS(SELECT 1 FROM job_run WHERE job_id = scheduled_job.id AND status = 'running') AS running
                FROM scheduled_job WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
        if not row:
            raise Missing("没有这个定时任务")
        return _job(row)

    def list(self, actor: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                """
                SELECT scheduled_job.*,
                       EXISTS(SELECT 1 FROM job_run WHERE job_id = scheduled_job.id AND status = 'running') AS running
                FROM scheduled_job WHERE actor = ? ORDER BY created_at DESC
                """,
                (actor,),
            ).fetchall()
        return [_job(r) for r in rows]

    def due(self, when: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                """
                SELECT scheduled_job.*,
                       EXISTS(SELECT 1 FROM job_run WHERE job_id = scheduled_job.id AND status = 'running') AS running
                FROM scheduled_job
                WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at, created_at, id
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

    def claim(self, actor, job_id, *, expected_due, clock):
        """A due scan is only a hint. Reread and reserve in the same short write transaction."""
        manual = expected_due is None
        with self.tx() as db:
            row = db.execute("SELECT * FROM scheduled_job WHERE id=? AND actor=?", (job_id, actor)).fetchone()
            if not row:
                if manual:
                    raise Missing("没有这个定时任务")
                return None
            job = _job(row)
            if not manual and (not job["enabled"] or job["next_run_at"] != expected_due):
                return None
            sid = job["session_id"] if job["session_mode"] == "continue" else None
            busy = db.execute(
                "SELECT 1 FROM job_run r JOIN scheduled_job j ON j.id=r.job_id "
                "WHERE j.actor=? AND r.status='running' AND (r.job_id=? OR r.session_id=?) LIMIT 1",
                (actor, job_id, sid),
            ).fetchone()
            if busy or (sid and self.session_busy and self.session_busy(db, actor, sid)):
                if manual:
                    raise Conflict("该任务或续聊会话正在执行")
                return None
            started = clock()
            schedule = parse_schedule(job["schedule"])
            enabled = job["enabled"] and schedule.kind != "at"
            base = max(started, datetime.fromisoformat(expected_due)) if expected_due else started
            nxt = schedule.next_after(base) if enabled else None
            db.execute(
                "UPDATE scheduled_job SET enabled=?, next_run_at=?, updated_at=? WHERE id=?",
                (int(enabled), nxt.isoformat() if nxt else None, now(), job_id),
            )
            run = self._insert_run(db, {"job_id": job_id, "started_at": started.isoformat(),
                                        "status": "running", "session_id": sid})
            return job, run

    def add_run(self, record: dict) -> dict:
        with self.tx() as db:
            return self._insert_run(db, record)

    @staticmethod
    def _insert_run(db, record):
        item = {"id": str(uuid4()), "started_at": now(), "finished_at": None, "session_id": None,
                "error": None, "text": None, **record}
        db.execute(
            """
            INSERT INTO job_run(id, job_id, started_at, finished_at, status, session_id, error, text)
            VALUES (:id, :job_id, :started_at, :finished_at, :status, :session_id, :error, :text)
            """,
            item,
        )
        return item

    def finish(self, job, run):
        with self.tx() as db:
            updated = db.execute(
                "UPDATE job_run SET finished_at=?,status=?,session_id=?,error=?,text=? "
                "WHERE id=? AND job_id=? AND status='running'",
                (run["finished_at"], run["status"], run["session_id"], run["error"], run["text"],
                 run["id"], job["id"]),
            )
            if updated.rowcount:
                db.execute("UPDATE scheduled_job SET last_run_at=?, updated_at=? WHERE id=?",
                           (run["started_at"], now(), job["id"]))
                sid = run["session_id"]
                if job["session_mode"] == "continue" and sid and sid != job["session_id"]:
                    db.execute(
                        "UPDATE scheduled_job SET session_id=? WHERE id=? AND session_mode='continue' "
                        "AND COALESCE(session_id,'')=?",
                        (sid, job["id"], job["session_id"] or ""),
                    )
        return run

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
    item["running"] = bool(item.get("running"))
    return item
