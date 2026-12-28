"""Due jobs start or continue a harness session. The server runs tick() in a background thread."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import inspect
import threading

from pulla.persist import now
from pulla.schedule.cron import Schedule, parse_schedule
from pulla.schedule.store import JobStore
from pulla.work.errors import Missing


class JobService:
    def __init__(self, store: JobStore, *, clock=None, runner=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC))
        self.runner = runner
        self._run_lock = threading.RLock()
        if not getattr(store, "_startup_recovered", False) and hasattr(store, "recover_interrupted_runs"):
            store.recover_interrupted_runs()

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _stamp(self) -> str:
        return self._now().isoformat()

    def create(self, actor: str, payload: dict) -> dict:
        prompt = (payload.get("prompt") or payload.get("text") or "").strip()
        if not prompt:
            raise ValueError("请填写到点后要说的内容")
        schedule = parse_schedule(payload.get("schedule") or "")
        session_id = payload.get("session_id") or None
        session_mode = payload.get("session_mode") or ("continue" if session_id else "new")
        if session_mode not in {"new", "continue"}:
            raise ValueError("会话方式只能是 new 或 continue")
        enabled = bool(payload.get("enabled", True))
        next_run = self._first_due(schedule) if enabled else None
        return self.store.create(
            actor,
            {
                "title": (payload.get("title") or "").strip() or "定时任务",
                "schedule": schedule.expression,
                "prompt": prompt,
                "session_id": session_id,
                "session_mode": session_mode,
                "enabled": enabled,
                "next_run_at": next_run.isoformat() if next_run else None,
            },
        )

    def preview(self, expression: str) -> dict:
        schedule = parse_schedule(expression)
        nxt = self._first_due(schedule)
        return {
            "kind": schedule.kind,
            "expression": schedule.expression,
            "next_run_at": nxt.isoformat() if nxt else None,
        }

    def list(self, actor: str) -> list[dict]:
        return self.store.list(actor)

    def get(self, actor: str, job_id: str) -> dict:
        return self.store.get(actor, job_id)

    def update(self, actor: str, job_id: str, payload: dict) -> dict:
        current = self.store.get(actor, job_id)
        fields = {}
        if "title" in payload:
            fields["title"] = (payload["title"] or "").strip() or current["title"]
        if "prompt" in payload or "text" in payload:
            prompt = (payload.get("prompt") or payload.get("text") or "").strip()
            if not prompt:
                raise ValueError("请填写到点后要说的内容")
            fields["prompt"] = prompt
        if "session_id" in payload:
            fields["session_id"] = payload["session_id"] or None
        if "session_mode" in payload:
            if payload["session_mode"] not in {"new", "continue"}:
                raise ValueError("会话方式只能是 new 或 continue")
            fields["session_mode"] = payload["session_mode"]
        if "schedule" in payload:
            schedule = parse_schedule(payload["schedule"])
            fields["schedule"] = schedule.expression
            effective_enabled = bool(payload["enabled"]) if "enabled" in payload else bool(current.get("enabled", True))
            nxt = self._next(schedule, last=None, created=self._now()) if effective_enabled else None
            fields["next_run_at"] = nxt.isoformat() if nxt else None
        if "enabled" in payload:
            fields["enabled"] = bool(payload["enabled"])
            if not fields["enabled"]:
                fields["next_run_at"] = None
            elif not payload.get("schedule"):
                schedule = parse_schedule(current["schedule"])
                nxt = self._next(schedule, last=None, created=self._now())
                fields["next_run_at"] = nxt.isoformat() if nxt else current.get("next_run_at")
        return self.store.update(actor, job_id, fields)

    def set_enabled(self, actor: str, job_id: str, enabled: bool) -> dict:
        return self.update(actor, job_id, {"enabled": enabled})

    def delete(self, actor: str, job_id: str) -> dict:
        return self.store.delete(actor, job_id)

    def runs(self, actor: str, job_id: str) -> list[dict]:
        return self.store.runs(actor, job_id)

    def tick(self, when: datetime | None = None, *, actor: str | None = None) -> list[dict]:
        """Run every due job once. Call this from tests or a manual endpoint. No daemon."""
        moment = _utc(when or self._now())
        stamp = moment.isoformat()
        ran = []
        for job in self.store.due(stamp):
            if actor is not None and job["actor"] != actor:
                continue
            result = self._run(job, moment)
            if result is not None: ran.append(result)
        return ran

    def run_one(self, actor: str, job_id: str) -> dict:
        job = self.store.get(actor, job_id)
        return self._run(job, self._now(), force=True)

    def _run(self, job: dict, moment: datetime, *, force=False) -> dict:
        with self._run_lock:
            current = self.store.get(job["actor"], job["id"])
            if not force and current.get("next_run_at") != job.get("next_run_at"):
                return None
            schedule = parse_schedule(job["schedule"])
            nxt = self._next(schedule, last=moment, created=None) if current.get("enabled") else None
            self.store.update(job["actor"], job["id"], {"next_run_at": nxt.isoformat() if nxt else None})
            return self._execute(job, moment, force=force)

    @staticmethod
    def _runner_accepts_title(runner) -> bool:
        try:
            sig = inspect.signature(runner)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == "title":
                return True
        return False

    def _execute(self, job: dict, moment: datetime, *, force=False) -> dict:
        started = moment.isoformat()
        session_id = job.get("session_id")
        status = "ok"
        error = None
        text = None
        pending = self.store.add_run(
            {
                "job_id": job["id"],
                "started_at": started,
                "finished_at": None,
                "status": "running",
                "session_id": session_id,
                "error": None,
                "text": None,
            }
        )
        try:
            if self.runner is None:
                raise RuntimeError("还没有接上会话运行器")
            kwargs = {
                "prompt": job["prompt"],
                "session_id": session_id if job["session_mode"] == "continue" else None,
            }
            if self._runner_accepts_title(self.runner):
                kwargs["title"] = job.get("title") or ""
            outcome = self.runner(job["actor"], **kwargs)
            if isinstance(outcome, dict):
                session_id = outcome.get("session_id", session_id)
                text = outcome.get("text")
                raw_status = str(outcome.get("status") or "ok")
                if raw_status != "ok":
                    status = "error"
                    error = str(outcome.get("error") or text or "定时任务执行失败")
            else:
                session_id, text = outcome
        except Exception as exc:  # noqa: BLE001 — record the failure, keep other jobs going
            status = "error"
            error = str(exc)
            if getattr(exc, "session_id", None):
                session_id = exc.session_id
            if getattr(exc, "text", None) is not None:
                text = exc.text
        finished = self._now().isoformat()
        record = self.store.update_run(
            pending["id"],
            {
                "finished_at": finished,
                "status": status,
                "session_id": session_id,
                "error": error,
                "text": text,
            },
        )
        schedule = parse_schedule(job["schedule"])
        enabled = bool(job.get("enabled", True))
        nxt = self._next(schedule, last=moment, created=None) if enabled else None
        fields = {"last_run_at": started, "next_run_at": nxt.isoformat() if nxt else None}
        if job["session_mode"] == "continue" and session_id:
            fields["session_id"] = session_id
        if schedule.kind == "at":
            fields["enabled"] = False
            fields["next_run_at"] = None
        self.store.update(job["actor"], job["id"], fields)
        return record

    def _first_due(self, schedule: Schedule) -> datetime | None:
        now = self._now()
        if schedule.kind == "every":
            return schedule.next_after(now)
        if schedule.kind == "at":
            return schedule.at
        return schedule.next_after(now)

    def _next(self, schedule: Schedule, *, last: datetime | None, created: datetime | None) -> datetime | None:
        if schedule.kind == "every":
            base = last or created or self._now()
            return schedule.next_after(base)
        if schedule.kind == "at":
            assert schedule.at
            if last and last >= schedule.at:
                return None
            return schedule.at if schedule.at > self._now() else schedule.at
        after = last or self._now()
        return schedule.next_after(after)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
