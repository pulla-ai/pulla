"""Scheduled jobs start or continue a session. Clock is injectable; no daemon."""

import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel
from pulla.schedule.cron import parse_schedule
from pulla.schedule.service import JobService
from pulla.schedule.store import JobStore
from pulla.work.errors import Conflict
from pulla.server.app import create_app
from pulla.templates.access import Access

SHANGHAI = ZoneInfo("Asia/Shanghai")


class Clock:
    def __init__(self, when):
        self.when = when

    def __call__(self):
        return self.when


def test_parse_every_at_and_cron():
    every = parse_schedule("every 1h")
    start = datetime(2026, 11, 28, 1, 0, tzinfo=UTC)
    assert every.next_after(start) == start + timedelta(hours=1)
    at = parse_schedule("at 2026-11-29 09:00")
    assert at.at == datetime(2026, 11, 29, 1, 0, tzinfo=UTC)  # 09:00 Shanghai
    cron = parse_schedule("30 9 * * 1-5")
    nxt = cron.next_after(datetime(2026, 11, 27, 12, 0, tzinfo=SHANGHAI))  # Friday noon
    local = nxt.astimezone(SHANGHAI)
    assert local.hour == 9 and local.minute == 30
    assert local.weekday() == 0  # next Monday


def test_tick_creates_a_session_and_records_a_run(tmp_path):
    start = datetime(2026, 11, 28, 8, 0, tzinfo=SHANGHAI)
    clock = Clock(start)
    model = ScriptedModel([ModelTurn(text="定时任务已执行。")])
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        model=model,
        clock=clock,
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    created = alice.post(
        "/api/jobs",
        json={"title": "早间提醒", "schedule": "every 1h", "prompt": "提醒我看一眼材料"},
    )
    assert created.status_code == 201
    job = created.json()
    assert job["enabled"] is True
    # First due is one hour later; a tick now should do nothing.
    idle = alice.post("/api/jobs/tick", json={})
    assert idle.json()["runs"] == []
    clock.when = start + timedelta(hours=1)
    ran = alice.post("/api/jobs/tick", json={})
    assert len(ran.json()["runs"]) == 1
    record = ran.json()["runs"][0]
    assert record["status"] == "ok"
    assert record["session_id"]
    assert record["text"] == "定时任务已执行。"
    runs = alice.get(f"/api/jobs/{job['id']}/runs").json()["runs"]
    assert runs[0]["status"] == "ok"
    sessions = alice.get("/api/sessions").json()["sessions"]
    assert any(item["id"] == record["session_id"] for item in sessions)
    # The job is not bound to a work order.
    assert "order" not in job
    refreshed = alice.get(f"/api/jobs/{job['id']}").json()
    assert refreshed["last_run_at"]
    nxt = datetime.fromisoformat(refreshed["next_run_at"])
    assert nxt > clock.when or nxt == clock.when + timedelta(hours=1)


def test_continue_mode_and_one_shot_at(tmp_path):
    start = datetime(2026, 11, 28, 8, 0, tzinfo=SHANGHAI)
    clock = Clock(start)
    model = ScriptedModel([ModelTurn(text="第一轮"), ModelTurn(text="第二轮")])
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        model=model,
        clock=clock,
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={"title": "长期会话"}).json()
    job = alice.post(
        "/api/jobs",
        json={
            "title": "一次提醒",
            "schedule": "at 2026-11-28 08:00",
            "prompt": "到点了",
            "session_id": session["id"],
            "session_mode": "continue",
        },
    ).json()
    store = app.state.harness.sessions.store
    store.record_turn("alice", session["id"], "interactive")
    assert not app.state.harness.jobs.tick()
    assert app.state.harness.jobs.get("alice", job["id"])["next_run_at"] == job["next_run_at"]
    store.finish_turn("interactive", "done")
    ran = alice.post("/api/jobs/tick", json={})
    assert ran.json()["runs"][0]["session_id"] == session["id"]
    detail = alice.get(f"/api/jobs/{job['id']}").json()
    assert detail["enabled"] is False
    assert detail["next_run_at"] is None


def test_disable_then_tick_skips_the_job(tmp_path):
    start = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
    clock = Clock(start)
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        clock=clock,
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    job = alice.post("/api/jobs", json={"schedule": "every 5m", "prompt": "hi"}).json()
    alice.post(f"/api/jobs/{job['id']}/disable")
    clock.when = start + timedelta(minutes=10)
    assert alice.post("/api/jobs/tick", json={}).json()["runs"] == []


def test_delete_job_is_scoped_to_actor(tmp_path):
    start = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
    clock = Clock(start)
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        clock=clock,
        environ={},
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    job = alice.post("/api/jobs", json={"title": "可删的任务", "schedule": "every 1h", "prompt": "提醒一下"}).json()
    assert bob.delete(f"/api/jobs/{job['id']}").status_code == 404
    assert alice.get(f"/api/jobs/{job['id']}").status_code == 200
    assert bob.get("/api/jobs").json()["jobs"] == []
    removed = alice.delete(f"/api/jobs/{job['id']}")
    assert removed.status_code == 200
    assert removed.json()["ok"] is True
    assert alice.get(f"/api/jobs/{job['id']}").status_code == 404
    assert alice.get("/api/jobs").json()["jobs"] == []
    assert alice.delete(f"/api/jobs/{job['id']}").status_code == 404
    assert alice.get(f"/api/jobs/{job['id']}/runs").status_code == 404


def test_batch_uses_live_config_and_skips_deleted_jobs(tmp_path, backend):
    clock = Clock(datetime(2027, 1, 1, tzinfo=UTC))
    seen = []

    def run(actor, *, prompt, **kw):
        seen.append(prompt)
        if prompt == "one":
            svc.update(actor, one, {"schedule": "every 4h", "session_id": "changed"})
            svc.update(actor, two, {"prompt": "updated"})
            svc.delete(actor, three)
            clock.when += timedelta(minutes=5)
        return "generated", "ok"

    svc = JobService(JobStore(tmp_path / "jobs.sqlite"), clock=clock, runner=run)
    one, two, three, four = [
        svc.create("alice", {"prompt": text, "schedule": f"every {i}m", "session_mode": "continue"})["id"]
        for i, text in enumerate(("one", "two", "three", "four"), 1)
    ]
    clock.when += timedelta(hours=1)
    runs = svc.tick()
    assert seen == ["one", "updated", "four"]
    assert runs[0]["started_at"] != runs[1]["started_at"]
    saved = svc.get("alice", one)
    assert saved["session_id"] == "changed"
    assert datetime.fromisoformat(saved["next_run_at"]) == datetime(2027, 1, 1, 5, tzinfo=UTC)
    assert svc.get("alice", four)["session_id"] == "generated"


def test_claim_rolls_back_and_busy_continuation_stays_due(tmp_path, backend, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def run(actor, **kw):
        entered.set()
        release.wait(4)
        return kw["session_id"], "done"

    store = JobStore(tmp_path / "jobs.sqlite")
    svc = JobService(store, runner=run)
    item = {"schedule": "at 2020-01-01 00:00", "prompt": "test", "session_id": "shared"}
    a, b = [svc.create("alice", item)["id"] for _ in range(2)]
    with monkeypatch.context() as patch:
        def crash(*args):
            raise OSError("insert failed")
        patch.setattr(store, "_insert_run", crash)
        with pytest.raises(OSError):
            svc.run_one("alice", a)
    assert svc.get("alice", a)["next_run_at"] and not store.runs("alice", a)
    thread = threading.Thread(target=svc.run_one, args=("alice", a))
    thread.start()
    try:
        assert entered.wait(2)
        for id_ in (a, b):
            with pytest.raises(Conflict):
                svc.run_one("alice", id_)
        assert svc.tick() == []
        assert svc.get("alice", b)["next_run_at"]
        svc.update("alice", a, {"enabled": True, "schedule": "every 1h"})
    finally:
        release.set()
        thread.join(5)
    assert svc.get("alice", a)["enabled"] and svc.get("alice", a)["next_run_at"]
    assert [r["job_id"] for r in svc.tick()] == [b]


def test_scheduler_slow_actor_does_not_block_new_arrival(tmp_path):
    entered, release, other, stop = (threading.Event() for _ in range(4))

    def run(actor, **kw):
        if actor == "alice":
            entered.set()
            release.wait(4)
        else:
            other.set()
        return actor, "ok"

    svc = JobService(JobStore(tmp_path / "jobs.sqlite"), runner=run)
    job = {"schedule": "at 2020-01-01 00:00", "prompt": "test"}
    first = svc.create("alice", job)
    worker = threading.Thread(target=svc.serve, args=(stop, 0.02))
    worker.start()
    try:
        assert entered.wait(2)
        svc.create("bob", job)
        assert other.wait(2)
        assert svc.get("alice", first["id"])["running"]
    finally:
        stop.set()
        release.set()
        worker.join(5)
    assert len(svc.store.runs("alice", first["id"])) == 1


def test_scheduler_drains_more_accounts_than_workers_in_one_poll(tmp_path):
    stop, done = threading.Event(), threading.Event()
    seen = set()
    lock = threading.Lock()

    def run(actor, **kw):
        with lock:
            seen.add(actor)
            if len(seen) == 8:
                done.set()
        return actor, "ok"

    svc = JobService(JobStore(tmp_path / "jobs.sqlite"), runner=run)
    for i in range(8):
        svc.create(f"account{i}", {"schedule": "at 2020-01-01 00:00", "prompt": "test"})
    worker = threading.Thread(target=svc.serve, args=(stop, 60))
    worker.start()
    try:
        assert done.wait(3)
    finally:
        stop.set()
        worker.join(5)
    assert not svc.tick()


def test_continuation_recovers_after_restart_without_replaying_old_turn(tmp_path):
    def start(model):
        return create_app(tmp_path, access=Access(admins=frozenset({"admin"})),
                          include_issue_triage=False, model=model, environ={}).state.harness

    h = start(ScriptedModel([]))
    sid = h.sessions.create("alice")["id"]
    h.sessions.store.record_turn("alice", sid, "orphan", user_text="中断的上一轮")
    job = h.jobs.create("alice", {"session_id": sid, "prompt": "本次提醒", "schedule": "at 2020-01-01 00:00"})
    assert not h.jobs.tick()
    h = start(ScriptedModel([ModelTurn(text="完成")]))
    run, = h.jobs.tick()
    assert run["status"] == "ok" and run["session_id"] == sid and run["job_id"] == job["id"]
    assert h.sessions.turn_events("alice", sid, "orphan")["turn"]["status"] == "error"
    assert not h.jobs.tick()
