"""Regression and acceptance tests for 2026-12-31v1 (v0.4.5 stability & philosophy purity)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from pulla.persist import table_columns
from pulla.server.app import create_app
from pulla.work import view as work_view
from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec
from pulla.work.registry import Registry
from pulla.work.store import ASYNC_MAX_WAKES, Store, _async_dispatch_v045


_UNSET = object()


class _FakeAsyncHandler:
    sync_receipt = False

    def __init__(self, *, initial_payload=_UNSET, poll_sequence=None):
        self.initial_payload = (
            {"approval_id": "ap_race_1", "state": "PENDING"}
            if initial_payload is _UNSET
            else initial_payload
        )
        self.poll_sequence = list(poll_sequence or [])
        self.poll_calls = 0
        self.captured_callbacks: list[tuple[str, str]] = []
        self._cb_url = ""
        self._cb_token = ""

    def callback_context(self, url: str = "", token: str = ""):
        from contextlib import contextmanager

        @contextmanager
        def _ctx():
            old = (self._cb_url, self._cb_token)
            self._cb_url, self._cb_token = url, token
            try:
                yield
            finally:
                self._cb_url, self._cb_token = old

        return _ctx()

    def prepare(self, doc: dict, proposal: dict) -> dict:
        return {
            "summary": f"发起审批：{proposal.get('title', '默认事项')}",
            "target": "fake_approval_api",
            "after": dict(proposal or {}),
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        self.captured_callbacks.append((self._cb_url, self._cb_token))
        if self.initial_payload is None:
            return ActionResult("pending", request)
        return ActionResult("received", request, dict(self.initial_payload))

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        self.poll_calls += 1
        if not self.poll_sequence:
            return ActionResult("pending", request)
        item = self.poll_sequence.pop(0) if len(self.poll_sequence) > 1 else self.poll_sequence[0]
        if item is None:
            return ActionResult("pending", request)
        return ActionResult("received", request, dict(item))


def _async_pack(handler, *, kind: str = "async_v045") -> BusinessPack:
    return BusinessPack(
        kind=kind,
        title="异步审批验证",
        slots=(
            SlotSpec(
                id="approval",
                label="外部审批",
                description="发起外部异步审批",
                kind="action",
                handler="start_approval",
                expected_files=("any_file",),
            ),
        ),
        routes=(Route(id="standard", label="标准流程", steps=("approval",)),),
        goals={"standard": "完成审批"},
        actions={"approval": handler},
        step_actions={"approval": {"start_approval": handler}},
        version=1,
    )


def _make_app(tmp_path: Path, pack: BusinessPack, *, environ=None):
    reg = Registry([pack])
    env = {"PULLA_PUBLIC_BASE_URL": "https://pulla.example.com", **(environ or {})}
    app = create_app(tmp_path, registry=reg, include_issue_triage=False, environ=env)
    accounts = app.state.harness.accounts
    if not accounts.exists("alice"):
        accounts.setup_first_admin("alice", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("alice")})
    anon = TestClient(app)
    return app, client, anon


def _open_and_submit(app, client, handler, *, kind: str = "async_v045", intent: str = "异步验收单"):
    sid = client.post("/api/sessions", json={"title": intent}).json()["id"]
    card = app.state.harness.sessions.workbench.preview(
        "alice", sid, kind, intent, {"route": "standard", "goal": "standard"}
    )
    order = app.state.harness.sessions.workbench.open("alice", sid, card["id"])
    oid = order["order_id"]
    prep = client.post(f"/api/work/{kind}/{oid}/steps/approval/prepare", json={"proposal": {"title": intent}})
    assert prep.status_code == 200, prep.text
    sub = client.post(
        f"/api/work/{kind}/{oid}/steps/approval/submit",
        json={"token": prep.json()["token"], "session_id": sid},
    )
    assert sub.status_code == 200, sub.text
    cb_url, cb_tok = handler.captured_callbacks[-1]
    parsed = urlsplit(cb_url)
    dispatch_id = parsed.path.rsplit("/", 1)[-1]
    token = (parse_qs(parsed.query).get("token") or [cb_tok])[0]
    return sid, oid, sub.json(), dispatch_id, token


def _wait_idle(sessions, sid: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sessions._lock:
            if not sessions._running.get(sid):
                return
        time.sleep(0.02)
    raise AssertionError(f"session {sid} did not become idle within {timeout}s")


def test_p1_1_async_poll_vs_webhook_race_no_ping_pong_wake(tmp_path: Path, monkeypatch):
    """P1-1: initial A -> in-flight poll -> webhook B wakes -> stale poll A dropped -> webhook B retry deduped."""
    state_a = {"approval_id": "ap_race_1", "state": "PENDING"}
    state_b = {"approval_id": "ap_race_1", "state": "APPROVED", "approver": "li"}
    handler = _FakeAsyncHandler(initial_payload=state_a, poll_sequence=[state_a])
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    store = app.state.work.store("async_v045")

    wakes: list[str] = []
    wake_ev = threading.Event()

    class _FakeRuntime:
        name = "local"

        def run(self, request, controller):
            wakes.append(request.text)
            wake_ev.set()
            return {"text": "已读取审批通过回执", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _FakeRuntime())

    sid, oid, sub, dispatch_id, token = _open_and_submit(app, client, handler)
    req_id = sub["receipt"]["request_id"]
    sha_a = sub["receipt"]["sha256"]

    # Step 1: Background poller snapshots row while state is still A (poll is now in-flight).
    t_poll = datetime.now(UTC) + timedelta(seconds=35)
    prepared = store.prepare_async_poll(dispatch_id, now_dt=t_poll)
    assert prepared is not None
    assert prepared["dispatch"]["last_receipt_sha256"] == sha_a
    assert int(prepared["dispatch"]["wake_count"]) == 0

    # Step 2: While poll is in-flight, webhook delivers state B and wakes Agent.
    wh1 = anon.post(f"/api/webhooks/work/{dispatch_id}?token={token}", json=state_b)
    assert wh1.status_code == 200 and wh1.json() == {"ok": True, "recorded": True}
    assert wake_ev.wait(timeout=5)
    _wait_idle(sessions, sid)

    row_after_wh = store.get_async_dispatch(dispatch_id)
    assert row_after_wh is not None
    sha_b = row_after_wh["last_receipt_sha256"]
    assert sha_b != sha_a
    assert int(row_after_wh["wake_count"]) == 1
    assert row_after_wh["pending_delivery_receipt_id"] == ""

    # Step 3: Stale in-flight poll finally finishes with old state A -> MUST be dropped as stale_poll.
    polled_a = store.execute_async_poll(prepared)
    assert polled_a["status"] == "received"
    t_commit = t_poll + timedelta(seconds=5)
    commit_res = store.commit_async_poll(prepared, polled_a, now_dt=t_commit)
    assert commit_res == {"recorded": False, "stale_poll": True}

    row_after_stale = store.get_async_dispatch(dispatch_id)
    assert row_after_stale["last_receipt_sha256"] == sha_b
    assert int(row_after_stale["wake_count"]) == 1
    assert row_after_stale["pending_delivery_receipt_id"] == ""

    # Step 4: Webhook retries state B -> cleanly deduped against sha_b (no ping-pong!).
    wh2 = anon.post(f"/api/webhooks/work/{dispatch_id}?token={token}", json=state_b)
    assert wh2.status_code == 200 and wh2.json() == {"ok": True, "recorded": False}

    # Final invariant: exactly 2 receipts (initial A + webhook B), 1 async notification, 1 Agent wake.
    view = app.state.work.read("alice", "async_v045", oid)
    receipts = view["steps"][0]["receipts"]
    assert len(receipts) == 2
    assert receipts[0]["request_id"] == req_id
    assert receipts[0]["raw_body"]["state"] == "PENDING"
    assert receipts[1]["raw_body"]["state"] == "APPROVED"

    notifs = [n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]
    assert len(notifs) == 1
    assert len(wakes) == 1

    # Also verify: if the step leaves 'todo' between prepare_async_poll and commit_async_poll, commit closes cleanly.
    prepared2 = store.prepare_async_poll(dispatch_id, now_dt=t_commit + timedelta(seconds=40))
    assert prepared2 is not None
    app.state.work.put(
        "alice",
        "async_v045",
        oid,
        "approval",
        {"summary": "已采纳审批通过"},
        [],
        receipt_ids=[receipts[1]["receipt_id"]],
    )
    closed_res = store.commit_async_poll(prepared2, polled_a, now_dt=t_commit + timedelta(seconds=45))
    assert closed_res == {"recorded": False, "closed": True}


def test_p1_2_pending_async_delivery_recovery_after_failure_restart_and_max_wakes(tmp_path: Path, monkeypatch):
    """P1-2: delivery failure/restart leaves pending_delivery_receipt_id and tick_async_receipts recovers it once."""
    state_a = {"approval_id": "ap_rec_1", "state": "PENDING"}
    state_b = {"approval_id": "ap_rec_1", "state": "APPROVED"}
    handler1 = _FakeAsyncHandler(initial_payload=state_a, poll_sequence=[state_b])
    app1, client1, anon1 = _make_app(tmp_path, _async_pack(handler1))
    sessions1 = app1.state.harness.sessions
    store1 = app1.state.work.store("async_v045")

    sid1, oid1, _, did1, tok1 = _open_and_submit(app1, client1, handler1, intent="Webhook 故障恢复单")

    # Simulate outage during webhook delivery: receipt persists, delivery fails.
    def _boom(*args, **kwargs):
        raise RuntimeError("simulated delivery outage")

    monkeypatch.setattr(sessions1, "deliver_async_receipt", _boom)

    wh1 = anon1.post(f"/api/webhooks/work/{did1}?token={tok1}", json=state_b)
    assert wh1.status_code == 200 and wh1.json() == {"ok": True, "recorded": True}

    view1 = app1.state.work.read("alice", "async_v045", oid1)
    assert len(view1["steps"][0]["receipts"]) == 2
    rcpt_b_id = view1["steps"][0]["receipts"][1]["receipt_id"]

    row_pending = store1.get_async_dispatch(did1)
    assert row_pending["pending_delivery_receipt_id"] == rcpt_b_id
    # Conditional clear guard: mismatched receipt_id must NOT clear pending_delivery_receipt_id.
    assert store1.mark_async_delivery_done(did1, "rcpt_wrong_id") is False
    assert store1.get_async_dispatch(did1)["pending_delivery_receipt_id"] == rcpt_b_id

    # Subsequent duplicate webhook is deduped by sha256 and preserves pending_delivery_receipt_id.
    wh_dup = anon1.post(f"/api/webhooks/work/{did1}?token={tok1}", json=state_b)
    assert wh_dup.status_code == 200 and wh_dup.json() == {"ok": True, "recorded": False}
    assert store1.get_async_dispatch(did1)["pending_delivery_receipt_id"] == rcpt_b_id
    assert [n for n in sessions1.notifications("alice")["items"] if n["kind"] == "async_receipt"] == []

    # Simulate process restart with a brand-new app instance on the same data_dir.
    handler2 = _FakeAsyncHandler(initial_payload=state_a, poll_sequence=[state_b])
    app2, client2, _ = _make_app(tmp_path, _async_pack(handler2))
    sessions2 = app2.state.harness.sessions
    store2 = app2.state.work.store("async_v045")

    wakes: list[tuple[str, str]] = []
    wake_events: dict[str, threading.Event] = {sid1: threading.Event()}

    class _RecoveryRuntime:
        name = "local"

        def run(self, request, controller):
            wakes.append((request.session_id, request.text))
            ev = wake_events.get(request.session_id)
            if ev is not None:
                ev.set()
            return {"text": "补投唤醒完成", "runtime": "local"}

    monkeypatch.setattr(sessions2, "_runtime", lambda credential: _RecoveryRuntime())

    pending_before = app2.state.work.list_pending_async_deliveries()
    assert len(pending_before) == 1
    assert pending_before[0]["dispatch_id"] == did1
    assert pending_before[0]["receipt_id"] == rcpt_b_id

    # Background tick immediately recovers pending delivery even before next_poll_at is due!
    recovered = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    assert any(r.get("recovered_delivery") and r.get("receipt_id") == rcpt_b_id for r in recovered)
    assert wake_events[sid1].wait(timeout=5)
    _wait_idle(sessions2, sid1)

    assert store2.get_async_dispatch(did1)["pending_delivery_receipt_id"] == ""
    notifs = [n for n in sessions2.notifications("alice")["items"] if n["kind"] == "async_receipt" and n["work_id"] == oid1]
    assert len(notifs) == 1 and notifs[0]["receipt_id"] == rcpt_b_id
    assert sum(1 for sid, _ in wakes if sid == sid1) == 1

    # Next tick must NOT redeliver or wake again.
    again = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    assert again == []
    assert sum(1 for sid, _ in wakes if sid == sid1) == 1

    # Part B: Poll commit reaches ASYNC_MAX_WAKES (sets closed_at) AND delivery fails -> tick STILL recovers it!
    state_c = {"approval_id": "ap_max_wakes", "state": "FINAL_APPROVED"}
    handler2.poll_sequence = [state_c]
    sid2, oid2, _, did2, _ = _open_and_submit(app2, client2, handler2, intent="达到唤醒上限补投单")
    wake_events[sid2] = threading.Event()
    with store2.tx() as db:
        db.execute("UPDATE async_dispatch SET wake_count=? WHERE dispatch_id=?", (ASYNC_MAX_WAKES - 1, did2))

    real_deliver = sessions2.deliver_async_receipt
    monkeypatch.setattr(sessions2, "deliver_async_receipt", _boom)

    poll_res = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC) + timedelta(seconds=60))
    recorded_b = [r for r in poll_res if r.get("recorded") and r.get("order_id") == oid2]
    assert len(recorded_b) == 1
    rcpt_c_id = recorded_b[0]["receipt_id"]

    row_max = store2.get_async_dispatch(did2)
    assert row_max["closed_at"] != ""
    assert row_max["pending_delivery_receipt_id"] == rcpt_c_id

    # Restore delivery and tick -> recovers despite closed_at != ''.
    monkeypatch.setattr(sessions2, "deliver_async_receipt", real_deliver)
    recovered_b = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC) + timedelta(seconds=61))
    assert any(r.get("recovered_delivery") and r.get("receipt_id") == rcpt_c_id for r in recovered_b)
    assert wake_events[sid2].wait(timeout=5)
    _wait_idle(sessions2, sid2)

    assert store2.get_async_dispatch(did2)["pending_delivery_receipt_id"] == ""
    notifs2 = [n for n in sessions2.notifications("alice")["items"] if n["kind"] == "async_receipt" and n["work_id"] == oid2]
    assert len(notifs2) == 1 and notifs2[0]["receipt_id"] == rcpt_c_id
    assert sum(1 for sid, _ in wakes if sid == sid2) == 1


def test_p1_3_no_external_ref_guessing_pure_subtraction(tmp_path: Path):
    """P1-3: engine must not have _extract_external_ref or guess business_ref from opaque external JSON."""
    assert not hasattr(work_view, "_extract_external_ref")
    assert not hasattr(work_view, "_BUSINESS_REF_KEYS")
    assert not hasattr(work_view, "_GENERIC_REF_VALUES")

    error_like_payload = {"code": "E403", "message": "未创建", "data": {"approval_no": "AP-009"}}
    handler = _FakeAsyncHandler(initial_payload=error_like_payload)
    app, client, _ = _make_app(tmp_path, _async_pack(handler, kind="no_guess"))
    _, oid, sub, _, _ = _open_and_submit(app, client, handler, kind="no_guess", intent="禁止猜测外部单号")

    rcpt_id = sub["receipt"]["receipt_id"]
    view_before = app.state.work.read("alice", "no_guess", oid)
    step_rcpt = view_before["steps"][0]["receipts"][0]
    assert "business_ref" not in step_rcpt
    assert step_rcpt["receipt_id"] == rcpt_id
    assert step_rcpt["raw_body"] == error_like_payload

    # Adopt the receipt and inspect result_sources in full order view.
    app.state.work.put(
        "alice",
        "no_guess",
        oid,
        "approval",
        {"summary": "核对后采纳回执"},
        [],
        receipt_ids=[rcpt_id],
    )
    view_after = app.state.work.read("alice", "no_guess", oid)
    assert view_after["result_sources"]
    for src in view_after["result_sources"]:
        assert "business_ref" not in src
        for k, v in src.items():
            assert "E403" not in str(v), f"unexpected guessed code in {k}={v!r}"
            assert "AP-009" not in str(v), f"unexpected guessed approval_no in {k}={v!r}"


def test_p2_2_async_dispatch_v045_migration_sqlite_and_postgres(tmp_path: Path):
    """P2-2: append-only _async_dispatch_v045 smoothly upgrades v0.4.2-v0.4.4 SQLite and Postgres schemas."""
    # Part A: SQLite upgrade from authentic v0.4.2–v0.4.4 schema lacking pending_delivery_receipt_id.
    pack = _async_pack(_FakeAsyncHandler(), kind="legacy_async")
    db_path = tmp_path / "work" / "legacy_async.sqlite"
    bootstrap = Store(db_path, pack)
    with bootstrap.tx() as db:
        db.execute("DROP TABLE async_dispatch")
        db.execute(
            """CREATE TABLE async_dispatch (
                dispatch_id TEXT PRIMARY KEY,
                work_id TEXT NOT NULL,
                request TEXT NOT NULL,
                step TEXT NOT NULL,
                actor TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                handler_name TEXT NOT NULL DEFAULT '',
                capability_title TEXT NOT NULL DEFAULT '',
                callback_token_hash TEXT NOT NULL DEFAULT '',
                last_receipt_sha256 TEXT NOT NULL DEFAULT '',
                next_poll_at TEXT NOT NULL DEFAULT '',
                poll_interval INTEGER NOT NULL DEFAULT 30,
                expires_at TEXT NOT NULL DEFAULT '',
                wake_count INTEGER NOT NULL DEFAULT 0,
                closed_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT '',
                UNIQUE(work_id, request)
            )"""
        )
        db.execute(
            """INSERT INTO async_dispatch (
                dispatch_id, work_id, request, step, actor, session_id, handler_name,
                capability_title, callback_token_hash, last_receipt_sha256, next_poll_at,
                poll_interval, expires_at, wake_count, closed_at, created_at
            ) VALUES (
                'd_legacy_1', 'ord_legacy', 'req_legacy', 'approval', 'alice', 'sess_1', 'start_approval',
                '外部审批', 'tokhash', 'sha_init', '2026-12-31T00:00:00+00:00',
                30, '2027-01-07T00:00:00+00:00', 1, '', '2026-12-30T00:00:00+00:00'
            )"""
        )
        db.execute("DELETE FROM schema_migrations WHERE module='work' AND version >= 5")

    upgraded = Store(db_path, pack)
    row = upgraded.get_async_dispatch("d_legacy_1")
    assert row is not None
    assert row["work_id"] == "ord_legacy"
    assert row["request"] == "req_legacy"
    assert row["last_receipt_sha256"] == "sha_init"
    assert row["pending_delivery_receipt_id"] == ""
    assert upgraded.list_pending_async_deliveries() == []

    with upgraded.tx() as db:
        assert "pending_delivery_receipt_id" in table_columns(db, "async_dispatch")
        # Idempotent on direct re-run.
        _async_dispatch_v045(db)
        assert "pending_delivery_receipt_id" in table_columns(db, "async_dispatch")

    conn = sqlite3.connect(db_path)
    try:
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations WHERE module='work' ORDER BY version")]
    finally:
        conn.close()
    assert versions == [1, 2, 3, 4, 5]

    # Part B: PostgreSQL branch executes ALTER TABLE, guarded DO $$ dedup + UNIQUE INDEX, and refreshes async_dispatch VIEW.
    from pulla import pg as pg_mod
    assert "pending_delivery_receipt_id text NOT NULL DEFAULT ''" in pg_mod.WORK_TABLES["async_dispatch"][0]

    executed_sql: list[str] = []

    class _FakePgRaw:
        def execute(self, sql: str, *args):
            executed_sql.append(" ".join(sql.split()))

    class _FakePgDb:
        def __init__(self):
            self.raw = _FakePgRaw()

    fake_pg = _FakePgDb()
    _async_dispatch_v045(fake_pg)
    first_run = list(executed_sql)
    # Re-run to assert idempotency (all statements use IF NOT EXISTS / OR REPLACE / guarded DO block).
    _async_dispatch_v045(fake_pg)
    assert len(executed_sql) == 2 * len(first_run)

    assert any(
        "ALTER TABLE pulla_async_dispatch ADD COLUMN IF NOT EXISTS pending_delivery_receipt_id text NOT NULL DEFAULT ''"
        in s
        for s in first_run
    )
    assert any(
        s.startswith("DO $$")
        and "FROM pg_index i" in s
        and "JOIN pg_attribute a" in s
        and "ARRAY['request', 'work_id', 'work_kind']" in s
        and "DELETE FROM pulla_async_dispatch" in s
        and "ROW_NUMBER() OVER" in s
        and "PARTITION BY work_kind, work_id, request" in s
        and "CREATE UNIQUE INDEX IF NOT EXISTS pulla_async_dispatch_work_req ON pulla_async_dispatch(work_kind, work_id, request)" in s
        for s in first_run
    )
    view_stmts = [s for s in first_run if "CREATE OR REPLACE VIEW async_dispatch AS SELECT" in s]
    assert len(view_stmts) == 1
    assert view_stmts[0].endswith("pending_delivery_receipt_id FROM pulla_async_dispatch WHERE work_kind=current_setting('pulla.work_kind') WITH LOCAL CHECK OPTION")
