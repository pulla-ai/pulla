"""Due jobs start or continue a harness session. The server polls with a bounded worker pool."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import inspect
import logging

from pulla.schedule.cron import Schedule, parse_schedule
from pulla.schedule.store import JobStore

log = logging.getLogger(__name__)
MAX_WORKERS = 4


class JobService:
    def __init__(self, store: JobStore, *, clock=None, runner=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC))
        self.runner = runner
        if not getattr(store, "_startup_recovered", False) and hasattr(store, "recover_interrupted_runs"):
            store.recover_interrupted_runs()

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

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
            nxt = self._first_due(schedule) if effective_enabled else None
            fields["next_run_at"] = nxt.isoformat() if nxt else None
        if "enabled" in payload:
            fields["enabled"] = bool(payload["enabled"])
            if not fields["enabled"]:
                fields["next_run_at"] = None
            elif not payload.get("schedule"):
                schedule = parse_schedule(current["schedule"])
                nxt = self._first_due(schedule)
                fields["next_run_at"] = nxt.isoformat() if nxt else current.get("next_run_at")
        return self.store.update(actor, job_id, fields)

    def set_enabled(self, actor: str, job_id: str, enabled: bool) -> dict:
        return self.update(actor, job_id, {"enabled": enabled})

    def delete(self, actor: str, job_id: str) -> dict:
        return self.store.delete(actor, job_id)

    def runs(self, actor: str, job_id: str) -> list[dict]:
        return self.store.runs(actor, job_id)

    def _due(self, when=None, actor=None):
        groups = {}
        for job in self.store.due(_utc(when or self._now()).isoformat()):
            if not job["running"] and (actor is None or job["actor"] == actor):
                groups.setdefault(job["actor"], []).append((job["id"], job["next_run_at"]))
        return groups

    def _batch(self, actor, candidates, stop=None):
        runs = []
        for job_id, due in candidates:
            if stop and stop.is_set():
                break
            try:
                claim = self.store.claim(actor, job_id, expected_due=due, clock=self._now)
                if claim:
                    runs.append(self._execute(*claim))
            except Exception:
                log.exception("scheduled job failed job_id=%s", job_id)
        return runs

    def tick(self, when: datetime | None = None, *, actor: str | None = None) -> list[dict]:
        groups = self._due(when, actor)
        if len(groups) <= 1:
            return [run for owner, jobs in groups.items() for run in self._batch(owner, jobs)]
        with ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="pulla-job") as pool:
            pending = [pool.submit(self._batch, owner, jobs) for owner, jobs in groups.items()]
            return [run for future in pending for run in future.result()]

    def serve(self, stop, interval):
        # At most one batch per account, with four workers. Queued candidates
        # are only IDs and due times; a worker claims them when ready.
        active = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="pulla-job") as pool:
            while not stop.is_set():
                try:
                    active = {a: f for a, f in active.items() if not f.done()}
                    for actor, jobs in self._due().items():
                        if stop.is_set():
                            break
                        if actor not in active:
                            active[actor] = pool.submit(self._batch, actor, jobs, stop)
                except Exception:
                    log.exception("scheduled job tick failed")
                stop.wait(interval)

    def run_one(self, actor: str, job_id: str) -> dict:
        claim = self.store.claim(actor, job_id, expected_due=None, clock=self._now)
        return self._execute(*claim)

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

    def _execute(self, job: dict, run: dict) -> dict:
        session_id = run["session_id"]
        status = "ok"
        error = None
        text = None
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
        run.update(finished_at=self._now().isoformat(), status=status, session_id=session_id, error=error, text=text)
        return self.store.finish(job, run)

    def _first_due(self, schedule: Schedule) -> datetime | None:
        return schedule.at if schedule.kind == "at" else schedule.next_after(self._now())


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
