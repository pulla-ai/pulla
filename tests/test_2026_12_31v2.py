"""Regression and acceptance tests for 2026-12-31v2 (async delivery concurrency, redo guards, deferred_relay & PG polish)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from pulla.harness.runtime import TurnInputClosed
from pulla.server.app import create_app
from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec
from pulla.work.registry import Registry
from pulla.work.store import _async_dispatch_v045


_UNSET = object()


class _FakeAsyncHandler:
    sync_receipt = False

    def __init__(self, *, initial_payload=_UNSET, poll_sequence=None):
        self.initial_payload = (
            {"approval_id": "ap_v2", "state": "PENDING"}
            if initial_payload is _UNSET
            else initial_payload
        )
        self.poll_sequence = list(poll_sequence or [])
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
        if not self.poll_sequence:
            return ActionResult("pending", request)
        item = self.poll_sequence.pop(0) if len(self.poll_sequence) > 1 else self.poll_sequence[0]
        if item is None:
            return ActionResult("pending", request)
        return ActionResult("received", request, dict(item))


def _async_pack(handler, *, kind: str = "async_v045_v2") -> BusinessPack:
    return BusinessPack(
        kind=kind,
        title="异步审批 v2 验收",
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


def _make_app(tmp_path: Path, pack: BusinessPack):
    reg = Registry([pack])
    app = create_app(
        tmp_path,
        registry=reg,
        include_issue_triage=False,
        environ={"PULLA_PUBLIC_BASE_URL": "https://pulla.example.com"},
    )
    accounts = app.state.harness.accounts
    if not accounts.exists("alice"):
        accounts.setup_first_admin("alice", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("alice")})
    anon = TestClient(app)
    return app, client, anon


def _open_and_submit(app, client, handler, *, kind: str = "async_v045_v2", intent: str = "异步验收单"):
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
            if not sessions._running.get(sid) and not sessions._async_delivery_inflight:
                return
        time.sleep(0.02)
    raise AssertionError(f"session {sid} did not become idle within {timeout}s")


def test_v2_p1_1_concurrent_webhook_and_tick_deliver_only_once(tmp_path: Path, monkeypatch):
    """P1-1: Webhook and tick_async_receipts racing on the same receipt_id must call supplement only once."""
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    store = app.state.work.store("async_v045_v2")

    sid, oid, _, did, tok = _open_and_submit(app, client, handler, intent="并发互斥单")

    turn_started = threading.Event()
    allow_turn_finish = threading.Event()
    in_supplement = threading.Event()
    release_supplement = threading.Event()
    supplement_calls: list[str] = []

    class _BlockingSupplementRuntime:
        name = "local"

        def run(self, request, controller):
            turn_started.set()
            allow_turn_finish.wait(timeout=5)
            return {"text": "本轮处理完成", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            supplement_calls.append(text)
            in_supplement.set()
            release_supplement.wait(timeout=5)
            return {"state": "delivered"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _BlockingSupplementRuntime())
    sessions.start_turn("alice", sid, "先整理材料")
    assert turn_started.wait(timeout=5)

    webhook_result: list[dict] = []

    def _run_webhook():
        resp = anon.post(f"/api/webhooks/work/{did}?token={tok}", json={"approval_id": "ap_v2", "state": "APPROVED"})
        assert resp.status_code == 200
        webhook_result.append(resp.json())

    wh_thread = threading.Thread(target=_run_webhook)
    wh_thread.start()
    # Wait until webhook thread is actively inside deliver_async_receipt -> supplement().
    assert in_supplement.wait(timeout=5)

    # Concurrently run background recovery tick while webhook is still mid-supplement!
    tick_res = app.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    assert len(tick_res) == 1
    assert tick_res[0]["delivery"]["mode"] == "in_progress"
    # Tick must NOT have called supplement a second time or cleared pending_delivery_receipt_id prematurely!
    assert len(supplement_calls) == 1
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] != ""

    # Release webhook thread & running turn.
    release_supplement.set()
    wh_thread.join(timeout=5)
    assert not wh_thread.is_alive()
    assert webhook_result == [{"ok": True, "recorded": True}]

    allow_turn_finish.set()
    _wait_idle(sessions, sid)

    # Final invariant: supplement called ONCE, notification count = 1, pending marker cleared.
    assert len(supplement_calls) == 1
    notifs = [n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]
    assert len(notifs) == 1
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == ""
    assert app.state.harness.tick_async_receipts(now_dt=datetime.now(UTC)) == []


def test_v2_p1_2_redo_clears_stale_pending_delivery_and_blocks_wake(tmp_path: Path, monkeypatch):
    """P1-2: Failed old receipt delivery followed by step redo must clear pending delivery and never wake Agent."""
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    store = app.state.work.store("async_v045_v2")

    sid, oid, sub, did, tok = _open_and_submit(app, client, handler, intent="重做拦截旧回执单")
    req_id = sub["receipt"]["request_id"]

    real_deliver = sessions.deliver_async_receipt

    def _boom(*args, **kwargs):
        raise RuntimeError("delivery failure before redo")

    monkeypatch.setattr(sessions, "deliver_async_receipt", _boom)

    wh = anon.post(f"/api/webhooks/work/{did}?token={tok}", json={"approval_id": "ap_v2", "state": "APPROVED"})
    assert wh.status_code == 200 and wh.json() == {"ok": True, "recorded": True}

    view_before = app.state.work.read("alice", "async_v045_v2", oid)
    rcpt_b_id = view_before["steps"][0]["receipts"][1]["receipt_id"]
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == rcpt_b_id

    # User redoes the step -> _sync_async_dispatches closes dispatch AND clears pending_delivery_receipt_id.
    app.state.work.redo("alice", "async_v045_v2", oid, "approval", reason="修改参数重发")
    row_after_redo = store.get_async_dispatch(did)
    assert row_after_redo["closed_at"] != ""
    assert row_after_redo["pending_delivery_receipt_id"] == ""

    # Even if an old DB row still carried stale pending_delivery_receipt_id after redo, tick_async_receipts must prune it without waking.
    with store.tx() as db:
        db.execute("UPDATE async_dispatch SET pending_delivery_receipt_id=? WHERE dispatch_id=?", (rcpt_b_id, did))

    wakes: list[str] = []

    class _TrackingRuntime:
        name = "local"

        def run(self, request, controller):
            wakes.append(request.text)
            return {"text": "不应被旧回执唤醒", "runtime": "local"}

    monkeypatch.setattr(sessions, "deliver_async_receipt", real_deliver)
    monkeypatch.setattr(sessions, "_runtime", lambda credential: _TrackingRuntime())

    tick_res = app.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    assert tick_res == []
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == ""
    assert wakes == []

    # Direct call to deliver_async_receipt with stale receipt_id must also refuse to wake (stale_redo).
    direct = sessions.deliver_async_receipt(
        "alice", sid, "async_v045_v2", oid, "approval", "外部审批", req_id, rcpt_b_id, dispatch_id=did
    )
    assert direct["mode"] == "notify_only"
    assert direct["reason"] == "stale_redo"
    assert wakes == []


def test_v2_p2_1_deferred_relay_keeps_marker_until_drain_and_recovers_on_restart(tmp_path: Path, monkeypatch):
    """P2-1: deferred_relay leaves DB pending marker intact until drain completes; survives restart if drain never ran."""
    handler1 = _FakeAsyncHandler()
    app1, client1, anon1 = _make_app(tmp_path, _async_pack(handler1))
    sessions1 = app1.state.harness.sessions
    store1 = app1.state.work.store("async_v045_v2")

    # Part A: Normal deferred_relay drain marks pending delivery done only after turn finishes and relay runs.
    sid1, oid1, _, did1, tok1 = _open_and_submit(app1, client1, handler1, intent="正常收尾补发单")

    turn1_started = threading.Event()
    allow_turn1_finish = threading.Event()
    woken1 = threading.Event()
    wakes1: list[str] = []

    class _ClosingThenWakeRuntime:
        name = "local"

        def run(self, request, controller):
            if not turn1_started.is_set():
                turn1_started.set()
                allow_turn1_finish.wait(timeout=5)
                return {"text": "首轮收尾结束", "runtime": "local"}
            wakes1.append(request.text)
            woken1.set()
            return {"text": "收尾后已处理回执", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            raise TurnInputClosed("closing turn")

    monkeypatch.setattr(sessions1, "_runtime", lambda credential: _ClosingThenWakeRuntime())
    sessions1.start_turn("alice", sid1, "首轮任务")
    assert turn1_started.wait(timeout=5)

    wh1 = anon1.post(f"/api/webhooks/work/{did1}?token={tok1}", json={"approval_id": "ap_v2", "state": "APPROVED_A"})
    assert wh1.status_code == 200 and wh1.json() == {"ok": True, "recorded": True}

    rcpt1 = app1.state.work.read("alice", "async_v045_v2", oid1)["steps"][0]["receipts"][1]["receipt_id"]
    # While Turn 1 is still finishing (deferred_relay queued in memory), DB pending marker MUST remain set!
    assert store1.get_async_dispatch(did1)["pending_delivery_receipt_id"] == rcpt1

    # Now let Turn 1 finish -> _drain_deferred_relays fires relay wake AND clears DB marker.
    allow_turn1_finish.set()
    assert woken1.wait(timeout=5)
    _wait_idle(sessions1, sid1)
    assert len(wakes1) == 1
    assert store1.get_async_dispatch(did1)["pending_delivery_receipt_id"] == ""

    # Part B: Simulate crash before _drain_deferred_relays runs -> fresh app instance recovers via tick_async_receipts!
    sid2, oid2, _, did2, tok2 = _open_and_submit(app1, client1, handler1, intent="收尾崩溃重启恢复单")

    turn2_started = threading.Event()
    allow_turn2_finish = threading.Event()

    class _CrashBeforeDrainRuntime:
        name = "local"

        def run(self, request, controller):
            turn2_started.set()
            allow_turn2_finish.wait(timeout=5)
            return {"text": "模拟崩溃前退出", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            raise TurnInputClosed("closing turn")

    monkeypatch.setattr(sessions1, "_runtime", lambda credential: _CrashBeforeDrainRuntime())
    monkeypatch.setattr(sessions1, "_drain_deferred_relays", lambda finished_turn_id: None)
    sessions1.start_turn("alice", sid2, "首轮任务2")
    assert turn2_started.wait(timeout=5)

    wh2 = anon1.post(f"/api/webhooks/work/{did2}?token={tok2}", json={"approval_id": "ap_v2", "state": "APPROVED_B"})
    assert wh2.status_code == 200 and wh2.json() == {"ok": True, "recorded": True}
    rcpt2 = app1.state.work.read("alice", "async_v045_v2", oid2)["steps"][0]["receipts"][1]["receipt_id"]

    allow_turn2_finish.set()
    _wait_idle(sessions1, sid2)
    # Drain never ran (simulating restart) -> DB pending marker is STILL preserved!
    assert store1.get_async_dispatch(did2)["pending_delivery_receipt_id"] == rcpt2

    # Fresh app instance (empty in-memory _deferred_relays) recovers and wakes Agent!
    handler2 = _FakeAsyncHandler()
    app2, _, _ = _make_app(tmp_path, _async_pack(handler2))
    sessions2 = app2.state.harness.sessions
    store2 = app2.state.work.store("async_v045_v2")

    woken2 = threading.Event()
    wakes2: list[str] = []

    class _RestartWakeRuntime:
        name = "local"

        def run(self, request, controller):
            wakes2.append(request.text)
            woken2.set()
            return {"text": "重启补投已唤醒", "runtime": "local"}

    monkeypatch.setattr(sessions2, "_runtime", lambda credential: _RestartWakeRuntime())
    recovered = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    assert any(r.get("recovered_delivery") and r.get("receipt_id") == rcpt2 for r in recovered)
    assert woken2.wait(timeout=5)
    _wait_idle(sessions2, sid2)
    assert len(wakes2) == 1
    assert rcpt2 in wakes2[0]
    assert store2.get_async_dispatch(did2)["pending_delivery_receipt_id"] == ""


def test_v2_p2_2_multiple_failed_receipts_do_not_overwrite_each_other(tmp_path: Path, monkeypatch):
    """P2-2: Two consecutive receipts failing delivery are both preserved and both recovered without overwrite."""
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    store = app.state.work.store("async_v045_v2")

    sid, oid, _, did, tok = _open_and_submit(app, client, handler, intent="连续双失败回执单")
    real_deliver = sessions.deliver_async_receipt

    def _boom(*args, **kwargs):
        raise RuntimeError("transient outage")

    monkeypatch.setattr(sessions, "deliver_async_receipt", _boom)

    wh1 = anon.post(f"/api/webhooks/work/{did}?token={tok}", json={"approval_id": "ap_v2", "state": "STEP_1_PASSED"})
    wh2 = anon.post(f"/api/webhooks/work/{did}?token={tok}", json={"approval_id": "ap_v2", "state": "STEP_2_APPROVED"})
    assert wh1.status_code == 200 and wh1.json() == {"ok": True, "recorded": True}
    assert wh2.status_code == 200 and wh2.json() == {"ok": True, "recorded": True}

    receipts = app.state.work.read("alice", "async_v045_v2", oid)["steps"][0]["receipts"]
    assert len(receipts) == 3
    rcpt_1, rcpt_2 = receipts[1]["receipt_id"], receipts[2]["receipt_id"]

    pending_items = store.list_pending_async_deliveries()
    assert [p["receipt_id"] for p in pending_items] == [rcpt_1, rcpt_2]

    # Partial failure during recovery: rcpt_1 succeeds, rcpt_2 still fails -> ONLY rcpt_1 is removed!
    delivered_ids: list[str] = []

    def _partial_deliver(*args, **kwargs):
        rid = args[7]
        if rid == rcpt_2:
            raise RuntimeError("still failing for second receipt")
        delivered_ids.append(rid)
        return real_deliver(*args, **kwargs)

    wake_prompts: list[str] = []

    class _FastRuntime:
        name = "local"

        def run(self, request, controller):
            wake_prompts.append(request.text)
            return {"text": "已读取回执", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            wake_prompts.append(text)
            return {"state": "delivered"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _FastRuntime())
    monkeypatch.setattr(sessions, "deliver_async_receipt", _partial_deliver)

    app.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    _wait_idle(sessions, sid)
    assert delivered_ids == [rcpt_1]
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == rcpt_2

    # Second recovery tick succeeds for rcpt_2 -> both notifications exist and pending column is empty!
    monkeypatch.setattr(sessions, "deliver_async_receipt", real_deliver)
    app.state.harness.tick_async_receipts(now_dt=datetime.now(UTC))
    _wait_idle(sessions, sid)

    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == ""
    notifs = [n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]
    assert {n["receipt_id"] for n in notifs} == {rcpt_1, rcpt_2}
    assert len(notifs) == 2


@pytest.mark.parametrize("backend", ["postgres"], indirect=True)
@pytest.mark.parametrize("has_unique", [True, False])
def test_v2_p2_3_postgres_index_guard_and_upgrade(backend, has_unique, tmp_path):
    """Upgrade both historical table layouts in an isolated PostgreSQL schema."""
    from pulla import pg
    from pulla.work.store import Store

    store = Store(tmp_path / "work" / "approval.sqlite", _async_pack(_FakeAsyncHandler()))
    with store.tx() as db:
        fields = pg.WORK_TABLES["async_dispatch"][0].split(", pending_delivery_receipt_id")[0]
        db.raw.execute("DROP VIEW async_dispatch")
        db.raw.execute("DROP TABLE pulla_async_dispatch")
        unique = ", UNIQUE(work_kind,work_id,request)" if has_unique else ""
        db.raw.execute(f"""CREATE TABLE pulla_async_dispatch ({fields},
             work_kind text DEFAULT current_setting('pulla.work_kind'),
             PRIMARY KEY(work_kind,dispatch_id){unique})""")
        for did, closed in ([("old", "closed"), ("live", "")] if not has_unique else [("live", "")]):
            db.execute("""INSERT INTO pulla_async_dispatch(dispatch_id,work_id,request,step,actor,closed_at)
                          VALUES(?,'order','req','approval','alice',?)""", (did, closed))
        _async_dispatch_v045(db)
        _async_dispatch_v045(db)
        assert db.execute("SELECT dispatch_id, pending_delivery_receipt_id FROM async_dispatch").fetchall() == [("live", "")]
        assert db.execute("""SELECT count(*) FROM pg_index WHERE indrelid='pulla_async_dispatch'::regclass
                             AND indisunique AND NOT indisprimary""").fetchone()[0] == 1


def _webhook(anon, did, token, n):
    response = anon.post(f"/api/webhooks/work/{did}?token={token}", json={"n": n})
    assert response.status_code == 200 and response.json() == {"ok": True, "recorded": True}


def test_receipts_during_startup_reach_runtime_without_exposing_model_notes(tmp_path, monkeypatch, backend):
    """Two updates to a live step may arrive while MCP or the SDK is starting."""
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    sid, oid, _, did, token = _open_and_submit(app, client, handler)
    starting, release, both = threading.Event(), threading.Event(), threading.Event()
    prompts = []

    class Runtime:
        name = "local"

        def run(self, request, controller):
            prompts.append(request.text)
            if len(prompts) == 2:
                both.set()
            return {"text": "ok", "runtime": self.name}

    def slow_start(credential):
        starting.set()
        assert release.wait(5)
        return Runtime()

    monkeypatch.setattr(sessions, "_runtime", slow_start)
    try:
        _webhook(anon, did, token, 1)
        assert starting.wait(5)
        _webhook(anon, did, token, 2)
        first_turn = sessions._running[sid]
    finally:
        release.set()
    assert both.wait(5), prompts
    _wait_idle(sessions, sid)
    app.state.harness.tick_async_receipts()
    _wait_idle(sessions, sid)
    rows = app.state.work.read("alice", "async_v045_v2", oid)["steps"][0]["receipts"][1:]
    assert len(rows) == 2
    for row in rows:
        assert sum(row["receipt_id"] in p for p in prompts) == 1
    turn = sessions.store.get_turn("alice", sid, first_turn, 0)
    assert turn["status"] == "done"
    assert all("rcpt_" not in ev["data"].get("text", "") for ev in turn["events"] if ev["type"] == "supplement_user")
    assert "model_note" not in sessions.get("alice", sid)["work_relay"]
    assert not app.state.work.list_pending_async_deliveries()


@pytest.mark.parametrize("failed_write", ["record_delivered_relay", "append_event", "append"])
def test_live_delivery_recovers_after_relay_write_failure(tmp_path, monkeypatch, backend, failed_write):
    """After runtime acceptance a bookkeeping retry must never repeat the input."""
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    sid, oid, _, did, token = _open_and_submit(app, client, handler)
    started, release = threading.Event(), threading.Event()
    inputs = []

    class Runtime:
        name = "local"

        def run(self, request, controller):
            started.set()
            assert release.wait(5)
            return {"text": "ok", "runtime": self.name}

        def supplement(self, session_id, text, *, input_id):
            inputs.append(input_id)
            return {"state": "delivered"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Runtime())
    save = getattr(sessions.store, failed_write)
    failures = []

    def fail_once(*args, **kwargs):
        if failed_write == "append_event" and args[1] != "supplement_user":
            return save(*args, **kwargs)
        failures.append(failed_write)
        monkeypatch.setattr(sessions.store, failed_write, save)
        raise RuntimeError("temporary relay write failure")

    sessions.start_turn("alice", sid, "整理材料")
    try:
        assert started.wait(5)
        monkeypatch.setattr(sessions.store, failed_write, fail_once)
        _webhook(anon, did, token, 1)
        app.state.harness.tick_async_receipts()
        assert failures == [failed_write]
        assert len(inputs) == 1
        assert not app.state.work.list_pending_async_deliveries()
        assert len([n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]) == 1
    finally:
        release.set()
        _wait_idle(sessions, sid)


def test_queued_receipt_waits_for_runtime_ack(tmp_path, monkeypatch):
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    sid, oid, _, did, token = _open_and_submit(app, client, handler)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    inputs, prompts = [], []

    class Runtime:
        name = "local"

        def run(self, request, controller):
            prompts.append(request.text)
            if not started.is_set():
                started.set()
                assert release.wait(5)
                controller.emit("supplement", input_id=inputs[0], state="delivered")
                controller.emit("supplement", input_id=inputs[1], state="rejected")
            else:
                finished.set()
            return {"text": "ok", "runtime": self.name}

        def supplement(self, session_id, text, *, input_id):
            inputs.append(input_id)
            return {"state": "queued"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: Runtime())
    sessions.start_turn("alice", sid, "整理材料")
    try:
        assert started.wait(5)
        _webhook(anon, did, token, 1)
        _webhook(anon, did, token, 2)
        pending = app.state.work.list_pending_async_deliveries()
        assert len(pending) == 2
        app.state.harness.tick_async_receipts()
        assert len(inputs) == 2
    finally:
        release.set()
    assert finished.wait(5)
    _wait_idle(sessions, sid)
    assert len(prompts) == 2
    assert pending[0]["receipt_id"] not in prompts[1] and pending[1]["receipt_id"] in prompts[1]
    assert not app.state.work.list_pending_async_deliveries()


def test_stop_keeps_notification_without_restarting_queued_work(tmp_path, monkeypatch):
    handler = _FakeAsyncHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(handler))
    sessions = app.state.harness.sessions
    sid, _, _, did, token = _open_and_submit(app, client, handler)
    started, release, drained = threading.Event(), threading.Event(), threading.Event()
    prompts = []

    class Runtime:
        name = "local"

        def run(self, request, controller):
            prompts.append(request.text)
            started.set()
            assert release.wait(5)
            return {"text": "ok"}

        def supplement(self, session_id, text, *, input_id):
            return {"state": "queued"}

    drain = sessions._drain_deferred_relays

    def observe_end(turn_id):
        drain(turn_id)
        drained.set()

    monkeypatch.setattr(sessions, "_runtime", lambda _: Runtime())
    monkeypatch.setattr(sessions, "_drain_deferred_relays", observe_end)
    turn = sessions.start_turn("alice", sid, "整理材料")
    try:
        assert started.wait(5)
        _webhook(anon, did, token, 1)
        queued, = app.state.work.list_pending_async_deliveries()
        sessions.interrupt("alice", sid, turn["turn_id"])
        # A poller may already have read the queue before the user pressed Stop.
        assert app.state.harness._deliver_receipt(queued)["mode"] == "duplicate"
        app.state.harness.tick_async_receipts()
    finally:
        release.set()
    assert drained.wait(5)
    _wait_idle(sessions, sid)
    assert prompts == ["整理材料"]
    assert not app.state.work.list_pending_async_deliveries()
    assert any(n["kind"] == "async_receipt" for n in sessions.notifications("alice")["items"])


def test_retry_backlog_does_not_starve_later_sessions(tmp_path, monkeypatch):
    handler = _FakeAsyncHandler()
    app, client, _ = _make_app(tmp_path, _async_pack(handler))
    work = app.state.work
    harness = app.state.harness
    expected = []
    for index, size in enumerate((20, 20, 11)):
        _, _, _, did, _ = _open_and_submit(app, client, handler, intent=f"并发回执 {index}")
        for n in range(size):
            result = work.ingest_async_webhook(did, str(n).encode())
            expected.append(result["receipt_id"])
    assert len(work.list_pending_async_deliveries()) == 50
    calls = []

    def still_queued(item):
        calls.append(item["receipt_id"])
        return {"mode": "deferred_relay"}

    monkeypatch.setattr(harness, "_deliver_receipt", still_queued)
    harness.tick_async_receipts()
    assert len(calls) == 50
    harness.tick_async_receipts()
    assert set(expected) == set(calls)


def test_recovery_discards_unrelated_ids_but_keeps_valid_receipt(tmp_path, backend):
    handler = _FakeAsyncHandler()
    app, client, _ = _make_app(tmp_path, _async_pack(handler))
    _, oid, _, did, _ = _open_and_submit(app, client, handler)
    work = app.state.work
    store = work.store("async_v045_v2")
    recorded = work.ingest_async_webhook(did, b'{"status":"failed","ok":false,"items":[]}')
    rid = recorded["receipt_id"]
    # Neither a stale dispatch key nor a mismatched request can close or redirect it.
    assert not store.ingest_async_receipt("alice", oid, "approval", "other", b"{}", dispatch_id=did)["recorded"]
    with store.tx() as db:
        db.execute("UPDATE async_dispatch SET pending_delivery_receipt_id=? WHERE dispatch_id=?",
                   ('["missing","' + rid + '"]', did))
    assert [r["receipt_id"] for r in work.list_pending_async_deliveries()] == [rid]
    assert store.get_async_dispatch(did)["pending_delivery_receipt_id"] == rid
    assert recorded["receipt"]["raw_body"] == {"status": "failed", "ok": False, "items": []}
