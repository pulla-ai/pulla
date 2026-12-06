"""Scheduled jobs start or continue a session. Clock is injectable; no daemon."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn, ScriptedModel
from pulla.schedule.cron import parse_schedule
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

