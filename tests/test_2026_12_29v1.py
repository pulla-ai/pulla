"""End-to-end acceptance tests for 2026-12-29v1 async external receipt delivery and session wake-up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import io
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from pulla.harness.runtime import TurnInputClosed
from pulla.server.app import create_app
from pulla.work.pack import ActionResult, BusinessPack, Route, SlotSpec
from pulla.work.registry import Registry
from pulla.work.sealed_runner import SealedHandler


_UNSET = object()


class _FakeAsyncApprovalHandler:
    """In-memory async action handler (`sync_receipt = False`) for deterministic E2E tests."""

    sync_receipt = False

    def __init__(self, *, initial_payload=_UNSET, poll_sequence=None):
        self.initial_payload = {"approval_id": "ap_100", "state": "PENDING"} if initial_payload is _UNSET else initial_payload
        self.poll_sequence = list(poll_sequence or [])
        self.poll_calls = 0
        self.execute_calls = 0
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
        self.execute_calls += 1
        self.captured_callbacks.append((self._cb_url, self._cb_token))
        if self.initial_payload is None:
            return ActionResult("pending", request)
        return ActionResult("received", request, dict(self.initial_payload))

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        self.poll_calls += 1
        if not self.poll_sequence:
            return ActionResult("pending", request)
        item = self.poll_sequence.pop(0) if len(self.poll_sequence) > 1 else self.poll_sequence[0]
        if isinstance(item, Exception):
            raise item
        if item is None:
            return ActionResult("pending", request)
        if isinstance(item, ActionResult):
            return item
        return ActionResult("received", request, item)


class _FakeSyncPostHandler:
    """Synchronous downstream write action (`sync_receipt = True`) to verify confirmation boundaries."""

    sync_receipt = True

    def __init__(self):
        self.executed: list[dict] = []

    def prepare(self, doc: dict, proposal: dict) -> dict:
        return {
            "summary": f"入账过账：{proposal.get('voucher', 'V-001')}",
            "target": "fake_erp",
            "after": dict(proposal or {}),
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        self.executed.append({"request": request, "prepared": prepared})
        return ActionResult("received", request, {"posted": True, "voucher": prepared["after"].get("voucher", "V-001")})

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        return ActionResult("pending", request)


def _async_pack(approval_handler, post_handler=None, *, kind: str = "async_approval") -> BusinessPack:
    post = post_handler or _FakeSyncPostHandler()
    return BusinessPack(
        kind=kind,
        title="异步审批工单",
        slots=(
            SlotSpec(id="approval", label="外部审批", description="发起外部异步审批", kind="action", handler="start_approval", expected_files=("any_file",)),
            SlotSpec(id="post_erp", label="ERP 过账", description="审批后执行 ERP 过账", kind="action", handler="post_erp", expected_files=("any_file",)),
        ),
        routes=(Route(id="standard", label="标准流程", steps=("approval", "post_erp")),),
        goals={"standard": "完成审批并过账"},
        actions={"approval": approval_handler, "post_erp": post},
        step_actions={"approval": {"start_approval": approval_handler}, "post_erp": {"post_erp": post}},
        version=1,
    )


def _make_app(tmp_path, pack: BusinessPack, *, environ=None, clock=None):
    reg = Registry([pack])
    env = {"PULLA_PUBLIC_BASE_URL": "https://pulla.example.com", **(environ or {})}
    app = create_app(tmp_path, registry=reg, include_issue_triage=False, environ=env, clock=clock)
    accounts = app.state.harness.accounts
    if not accounts.exists("alice"):
        accounts.setup_first_admin("alice", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("alice")})
    anon = TestClient(app)
    return app, client, anon


def _open_order_in_session(app, client, *, kind: str = "async_approval", intent: str = "采购审批单"):
    sid = client.post("/api/sessions", json={"title": intent}).json()["id"]
    card = app.state.harness.sessions.workbench.preview(
        "alice", sid, kind, intent, {"route": "standard", "goal": "standard"}
    )
    order = app.state.harness.sessions.workbench.open("alice", sid, card["id"])
    return sid, order["order_id"]


def _submit_approval(client, sid, order_id, *, kind: str = "async_approval", title: str = "服务器采购"):
    prep = client.post(
        f"/api/work/{kind}/{order_id}/steps/approval/prepare",
        json={"proposal": {"title": title}},
    )
    assert prep.status_code == 200, prep.text
    token = prep.json()["token"]
    sub = client.post(
        f"/api/work/{kind}/{order_id}/steps/approval/submit",
        json={"token": token, "session_id": sid},
    )
    assert sub.status_code == 200, sub.text
    return sub.json()


def _extract_dispatch(cb_url: str, fallback_token: str = "") -> tuple[str, str]:
    parsed = urlsplit(cb_url)
    dispatch_id = parsed.path.rsplit("/", 1)[-1]
    token = (parse_qs(parsed.query).get("token") or [fallback_token])[0]
    return dispatch_id, token


def _wait_idle(sessions, sid: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sessions._lock:
            if not sessions._running.get(sid):
                return
        time.sleep(0.02)
    raise AssertionError(f"session {sid} did not become idle within {timeout}s")


def test_1_idle_session_pull_wakeup_dedup_and_5xx_silence(tmp_path, monkeypatch):
    """Acceptance #1: idle session pull-mode polling deduplicates unchanged polls and ignores 5xx before waking on real change."""

    class _Status502:
        raw = {"error": "bad gateway"}
        body = b'{"error": "bad gateway"}'
        http_status = 502
        mime = "application/json"
        binary = False
        truncated = False
        source = "http_declarative"

    initial = {"approval_id": "ap_001", "state": "PENDING"}
    final = {"approval_id": "ap_001", "state": "APPROVED", "approver": "wang"}
    approval = _FakeAsyncApprovalHandler(
        initial_payload=initial,
        poll_sequence=[
            dict(initial),   # poll 1: identical -> dedup
            dict(initial),   # poll 2: identical -> dedup
            _Status502(),    # poll 3: HTTP 502 -> ignored, no receipt, no wake
            dict(final),     # poll 4: changed -> new receipt + notification + relay wake
        ],
    )
    app, client, _ = _make_app(tmp_path, _async_pack(approval), environ={"PULLA_PUBLIC_BASE_URL": ""})
    harness = app.state.harness
    sessions = harness.sessions

    woken_prompts: list[str] = []
    woken_event = threading.Event()

    class _FakeRuntime:
        name = "local"

        def run(self, request, controller):
            woken_prompts.append(request.text)
            woken_event.set()
            return {"text": "已收到审批通过回执，准备下一步。", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _FakeRuntime())

    sid, oid = _open_order_in_session(app, client)
    sub = _submit_approval(client, sid, oid)
    req_id = sub["receipt"]["request_id"]
    assert approval.captured_callbacks[-1][0] == ""  # PULLA_PUBLIC_BASE_URL unset -> intranet pull mode

    store = app.state.work.store("async_approval")
    row0 = store.get_async_dispatch_by_request(oid, req_id)
    assert row0 is not None and row0["session_id"] == sid
    assert row0["last_receipt_sha256"] == sub["receipt"]["sha256"]

    # Poll 1 & 2 (unchanged) + Poll 3 (502): 0 new receipts, 0 wakes, 0 notifications.
    t = datetime.now(UTC) + timedelta(seconds=35)
    r1 = harness.tick_async_receipts(now_dt=t)
    assert len(r1) == 1 and r1[0]["recorded"] is False and r1[0].get("deduped") is True
    row1 = store.get_async_dispatch(row0["dispatch_id"])
    assert row1["poll_interval"] == 60

    t += timedelta(seconds=65)
    r2 = harness.tick_async_receipts(now_dt=t)
    assert len(r2) == 1 and r2[0]["recorded"] is False and r2[0].get("deduped") is True
    row2 = store.get_async_dispatch(row0["dispatch_id"])
    assert row2["poll_interval"] == 90

    t += timedelta(seconds=95)
    r3 = harness.tick_async_receipts(now_dt=t)
    assert len(r3) == 1 and r3[0]["recorded"] is False and r3[0].get("status") == "invalid"

    view_before = app.state.work.read("alice", "async_approval", oid)
    assert len(view_before["steps"][0]["receipts"]) == 1
    assert not woken_prompts
    assert not [n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]

    # Poll 4 (changed): records new receipt, persists notification, wakes idle session via work_relay.
    t += timedelta(seconds=125)
    r4 = harness.tick_async_receipts(now_dt=t)
    assert len(r4) == 1 and r4[0]["recorded"] is True
    assert r4[0]["delivery"]["mode"] == "relay"
    rcpt_id = r4[0]["receipt_id"]
    assert r4[0]["delivery"]["relay_id"] == f"async:{req_id}:{rcpt_id}"

    assert woken_event.wait(timeout=5)
    _wait_idle(sessions, sid)
    assert len(woken_prompts) == 1
    prompt = woken_prompts[0]
    assert "外部审批" in prompt and req_id in prompt and rcpt_id in prompt
    assert "收到新回执" in prompt and "请先" not in prompt

    # Verify step stays todo (engine never auto-completes or parses APPROVED) and has 2 receipts.
    view_after = app.state.work.read("alice", "async_approval", oid)
    assert view_after["steps"][0]["state"] == "todo"
    assert len(view_after["steps"][0]["receipts"]) == 2
    assert view_after["steps"][0]["receipts"][1]["provenance"] == "system_issued"

    # In-app notification exists and points to the session.
    notifs = [n for n in sessions.notifications("alice")["items"] if n["kind"] == "async_receipt"]
    assert len(notifs) == 1
    assert notifs[0]["session_id"] == sid and notifs[0]["receipt_id"] == rcpt_id

    # Idempotency: re-delivering the exact same receipt_id must NOT start a second turn.
    dup = sessions.deliver_async_receipt("alice", sid, "async_approval", oid, "approval", "外部审批", req_id, rcpt_id)
    assert dup["delivered"] is False and dup["mode"] == "duplicate"
    assert len(woken_prompts) == 1


def test_2_running_session_live_supplement_and_race_fallback(tmp_path, monkeypatch):
    """Acceptance #2: webhook injects via supplement when running, and falls back to relay if turn is closing."""
    approval = _FakeAsyncApprovalHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(approval))
    sessions = app.state.harness.sessions

    sid, oid = _open_order_in_session(app, client)
    sub = _submit_approval(client, sid, oid)
    req_id = sub["receipt"]["request_id"]
    dispatch_id, raw_token = _extract_dispatch(*approval.captured_callbacks[-1])

    # Part A: Running turn with live supplement support -> direct supplement injection.
    turn_started = threading.Event()
    allow_finish = threading.Event()
    injected: list[str] = []

    class _LiveRuntime:
        name = "local"

        def run(self, request, controller):
            turn_started.set()
            allow_finish.wait(timeout=5)
            return {"text": "已在当前轮次处理补充回执", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            injected.append(text)
            return {"state": "delivered"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _LiveRuntime())
    started = sessions.start_turn("alice", sid, "先帮我整理一下其他材料")
    assert turn_started.wait(timeout=5)

    resp = anon.post(
        f"/api/webhooks/work/{dispatch_id}",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={"stage": "level1", "result": "ok"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "recorded": True}
    assert len(injected) == 1
    assert req_id in injected[0] and "外部审批" in injected[0]
    # Still the same running turn — no conflicting turn spawned.
    assert sessions._running.get(sid) == started["turn_id"]

    allow_finish.set()
    _wait_idle(sessions, sid)

    # Part B: Closing-turn race window (supplement raises TurnInputClosed) -> deferred relay wakes cleanly!
    turn2_started = threading.Event()
    turn2_release = threading.Event()
    fallback_woken = threading.Event()
    fallback_prompts: list[str] = []
    call_count = {"n": 0}

    class _RaceRuntime:
        name = "local"

        def run(self, request, controller):
            call_count["n"] += 1
            if call_count["n"] == 1:
                turn2_started.set()
                turn2_release.wait(timeout=5)
                return {"text": "上一轮收尾完成", "runtime": "local"}
            fallback_prompts.append(request.text)
            fallback_woken.set()
            return {"text": "降级唤醒新回合已读到回执", "runtime": "local"}

        def supplement(self, session_id, text, *, input_id=None):
            raise TurnInputClosed("本轮正在结束")

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _RaceRuntime())
    sessions.start_turn("alice", sid, "正在收尾的一轮")
    assert turn2_started.wait(timeout=5)

    resp2 = anon.post(
        f"/api/webhooks/work/{dispatch_id}",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={"stage": "level2", "result": "approved"},
    )
    assert resp2.status_code == 200
    assert resp2.json() == {"ok": True, "recorded": True}
    assert not fallback_prompts  # Not started while turn 1 is still finalizing

    turn2_release.set()
    assert fallback_woken.wait(timeout=5)
    _wait_idle(sessions, sid)
    assert len(fallback_prompts) == 1
    assert req_id in fallback_prompts[0] and "外部审批" in fallback_prompts[0]


def test_3_multilevel_approval_auto_close_on_complete_and_redo(tmp_path, monkeypatch):
    """Acceptance #3: multi-level approvals wake repeatedly while todo; completing or redoing closes tracking and returns 403."""
    approval = _FakeAsyncApprovalHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(approval))
    sessions = app.state.harness.sessions

    wakes: list[str] = []
    wake_ev = threading.Event()

    class _ObserveRuntime:
        name = "local"

        def run(self, request, controller):
            wakes.append(request.text)
            wake_ev.set()
            return {"text": "收到，继续关注", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _ObserveRuntime())

    sid, oid = _open_order_in_session(app, client)
    _submit_approval(client, sid, oid)
    dispatch_id, raw_token = _extract_dispatch(*approval.captured_callbacks[-1])

    # Level 1 webhook -> wakes Agent, Agent leaves step todo.
    wake_ev.clear()
    r1 = anon.post(f"/api/webhooks/work/{dispatch_id}?token={raw_token}", json={"level": 1, "note": "初审通过"})
    assert r1.status_code == 200 and r1.json() == {"ok": True, "recorded": True}
    assert wake_ev.wait(timeout=5)
    _wait_idle(sessions, sid)

    # Level 2 webhook -> wakes Agent a second time!
    wake_ev.clear()
    r2 = anon.post(f"/api/webhooks/work/{dispatch_id}?token={raw_token}", json={"level": 2, "note": "终审通过"})
    assert r2.status_code == 200 and r2.json() == {"ok": True, "recorded": True}
    assert wake_ev.wait(timeout=5)
    _wait_idle(sessions, sid)
    assert len(wakes) == 2

    # Agent adopts the latest receipt and completes the step.
    view = app.state.work.read("alice", "async_approval", oid)
    latest_rcpt = view["steps"][0]["receipts"][-1]["receipt_id"]
    app.state.work.complete_step("alice", "async_approval", oid, "approval", receipt_ids=[latest_rcpt], revision=view["revision"])

    # Subsequent stale webhook returns 403 and background poller has nothing due.
    r3 = anon.post(f"/api/webhooks/work/{dispatch_id}?token={raw_token}", json={"level": 3, "note": "迟到回调"})
    assert r3.status_code == 403
    assert oid not in r3.text and sid not in r3.text
    assert app.state.work.list_due_async_dispatches(now_dt=datetime.now(UTC) + timedelta(days=1)) == []

    # Verify redo on an active todo step ALSO closes the old dispatch and blocks old webhook with 403.
    sid2, oid2 = _open_order_in_session(app, client, intent="重做测试单")
    _submit_approval(client, sid2, oid2)
    dispatch_id2, raw_token2 = _extract_dispatch(*approval.captured_callbacks[-1])
    app.state.work.redo("alice", "async_approval", oid2, "approval", reason="改金额重发")
    r_redone = anon.post(f"/api/webhooks/work/{dispatch_id2}?token={raw_token2}", json={"level": 1, "note": "旧单回调"})
    assert r_redone.status_code == 403
    assert app.state.work.list_due_async_dispatches(now_dt=datetime.now(UTC) + timedelta(days=1)) == []


def test_4_webhook_security_idempotency_size_limit_and_no_token_storage(tmp_path, monkeypatch):
    """Acceptance #4: bad/missing tokens, enumeration resistance, duplicate payload dedup, 16 MiB cap, zero plaintext token storage."""
    approval = _FakeAsyncApprovalHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(approval))
    sessions = app.state.harness.sessions

    wakes: list[str] = []
    wake_ev = threading.Event()

    class _CountingRuntime:
        name = "local"

        def run(self, request, controller):
            wakes.append(request.text)
            wake_ev.set()
            return {"text": "ok", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _CountingRuntime())

    sid, oid = _open_order_in_session(app, client)
    sub = _submit_approval(client, sid, oid)
    req_id = sub["receipt"]["request_id"]
    dispatch_id, raw_token = _extract_dispatch(*approval.captured_callbacks[-1])

    # Raw token is NEVER persisted in async_dispatch, action_dispatch, or work doc.
    store = app.state.work.store("async_approval")
    with store.tx(False) as db:
        ad_row = dict(db.execute("SELECT * FROM async_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone())
        assert ad_row["callback_token_hash"] == hashlib.sha256(raw_token.encode()).hexdigest()
        assert raw_token not in json.dumps(ad_row)
        act_body = db.execute("SELECT body FROM action_dispatch WHERE work_id=? AND request=?", (oid, req_id)).fetchone()[0]
        assert raw_token not in act_body
        work_body = db.execute("SELECT body FROM work WHERE id=?", (oid,)).fetchone()[0]
        assert raw_token not in work_body

    # Missing token -> 401
    r_no_tok = anon.post(f"/api/webhooks/work/{dispatch_id}", json={"x": 1})
    assert r_no_tok.status_code == 401
    assert oid not in r_no_tok.text

    # Wrong token & unknown dispatch_id -> uniform 403 with zero order leakage
    r_bad = anon.post(f"/api/webhooks/work/{dispatch_id}", headers={"Authorization": "Bearer wrong-token"}, json={"x": 1})
    r_unknown = anon.post("/api/webhooks/work/dsp_doesnotexist", headers={"Authorization": "Bearer wrong-token"}, json={"x": 1})
    assert r_bad.status_code == 403 and r_unknown.status_code == 403
    assert r_bad.json() == r_unknown.json()
    assert oid not in r_bad.text and sid not in r_bad.text

    # Oversized payload (> 16 MiB) -> 413
    r_big = anon.post(
        f"/api/webhooks/work/{dispatch_id}",
        headers={"Authorization": f"Bearer {raw_token}", "Content-Type": "application/octet-stream"},
        content=b"A" * (16 * 1024 * 1024 + 1),
    )
    assert r_big.status_code == 413

    # Duplicate webhook payload -> 1st recorded & wakes, 2nd idempotently skipped!
    payload = b'{"status":"APPROVED","seq":42}'
    r_first = anon.post(
        f"/api/webhooks/work/{dispatch_id}",
        headers={"Authorization": f"Bearer {raw_token}", "Content-Type": "application/json"},
        content=payload,
    )
    assert r_first.status_code == 200 and r_first.json() == {"ok": True, "recorded": True}
    assert wake_ev.wait(timeout=5)
    _wait_idle(sessions, sid)

    r_second = anon.post(
        f"/api/webhooks/work/{dispatch_id}",
        headers={"Authorization": f"Bearer {raw_token}", "Content-Type": "application/json"},
        content=payload,
    )
    assert r_second.status_code == 200 and r_second.json() == {"ok": True, "recorded": False}
    assert len(wakes) == 1
    assert len(app.state.work.read("alice", "async_approval", oid)["steps"][0]["receipts"]) == 2


def test_5_focus_isolation_external_mcp_and_execution_mode_preserved(tmp_path, monkeypatch):
    """Acceptance #5: focus switch / external MCP never hijack another chat; woken non-full_auto still pauses on write preview."""
    approval = _FakeAsyncApprovalHandler()
    post_handler = _FakeSyncPostHandler()
    app, client, anon = _make_app(tmp_path, _async_pack(approval, post_handler))
    sessions = app.state.harness.sessions

    woken_sessions: list[str] = []

    class _TrackRuntime:
        name = "local"

        def run(self, request, controller):
            woken_sessions.append(request.session_id)
            return {"text": "ok", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _TrackRuntime())

    # Part A: Session switched from Order A to Order B -> Order A webhook records + notifies ONLY, zero hijack!
    sid, oid_a = _open_order_in_session(app, client, intent="工单A")
    _submit_approval(client, sid, oid_a, title="A事项")
    did_a, tok_a = _extract_dispatch(*approval.captured_callbacks[-1])

    # Open Order B in the same session, shifting focus to Order B.
    card_b = sessions.workbench.preview("alice", sid, "async_approval", "工单B", {"route": "standard", "goal": "standard"})
    oid_b = sessions.workbench.open("alice", sid, card_b["id"])["order_id"]
    assert sessions.store.work_context("alice", sid)["work_id"] == oid_b

    r_a = anon.post(f"/api/webhooks/work/{did_a}?token={tok_a}", json={"state": "APPROVED", "for": "A"})
    assert r_a.status_code == 200 and r_a.json() == {"ok": True, "recorded": True}
    assert woken_sessions == []  # Did NOT wake or hijack Order B's chat!
    assert len(app.state.work.read("alice", "async_approval", oid_a)["steps"][0]["receipts"]) == 2
    assert any(n["kind"] == "async_receipt" and n["work_id"] == oid_a for n in sessions.notifications("alice")["items"])

    # Part B: External MCP order (no session_id) -> records + notifies cleanly, zero web session wake.
    ext_order = app.state.work.open(
        "alice", "async_approval", "外部MCP审批", {"route": "standard", "goal": "standard"},
        approved_goal="standard", origin={"kind": "external"},
    )
    ext_oid = ext_order["order_id"]
    prep = app.state.work.prepare_action("alice", "async_approval", ext_oid, "approval", {"title": "MCP单"})
    app.state.work.submit_action("alice", "async_approval", ext_oid, "approval", token=prep["token"], user_confirmed=True)
    did_ext, tok_ext = _extract_dispatch(*approval.captured_callbacks[-1])

    r_ext = anon.post(f"/api/webhooks/work/{did_ext}?token={tok_ext}", json={"state": "APPROVED", "for": "MCP"})
    assert r_ext.status_code == 200 and r_ext.json() == {"ok": True, "recorded": True}
    assert woken_sessions == []
    ext_notif = next(n for n in sessions.notifications("alice")["items"] if n.get("work_id") == ext_oid)
    assert ext_notif["session_id"] is None

    # Part C: Non-full_auto session woken by async receipt STILL stops at PrepareWorkAction preview card for next step!
    sid_c, oid_c = _open_order_in_session(app, client, intent="非全自动工单")
    assert sessions.store.execution.session("alice", sid_c)["permission_level"] != "full_auto"
    _submit_approval(client, sid_c, oid_c, title="C事项")
    did_c, tok_c = _extract_dispatch(*approval.captured_callbacks[-1])

    agent_done = threading.Event()

    class _StepAdvancingRuntime:
        name = "local"

        def run(self, request, controller):
            tools = {t.name: t for t in request.tools}
            read_view = tools["ReadWork"].handler({})
            latest_rcpt = read_view["steps"][0]["receipts"][-1]["receipt_id"]
            tools["CompleteWorkStep"].handler({"step": "approval", "receipt_ids": [latest_rcpt], "revision": read_view["revision"]})
            # Attempt to prepare the downstream external write (post_erp)
            prep_res = tools["PrepareWorkAction"].handler({"step": "post_erp", "proposal": {"voucher": "V-999"}})
            assert "token" in prep_res  # Stopped on preview card!
            agent_done.set()
            return {"text": "已采纳审批并生成 ERP 过账预览卡，请本人核对确认。", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _StepAdvancingRuntime())
    r_c = anon.post(f"/api/webhooks/work/{did_c}?token={tok_c}", json={"state": "APPROVED", "for": "C"})
    assert r_c.status_code == 200 and r_c.json() == {"ok": True, "recorded": True}
    assert agent_done.wait(timeout=5)
    _wait_idle(sessions, sid_c)

    view_c = app.state.work.read("alice", "async_approval", oid_c)
    assert view_c["steps"][0]["state"] == "done"
    assert view_c["steps"][1]["state"] == "todo"
    assert view_c["preview"] is not None and view_c["preview"]["step"] == "post_erp"
    assert post_handler.executed == []  # Downstream write MUST NOT have auto-executed!


def test_6_restart_recovery_webhook_and_background_polling(tmp_path, monkeypatch):
    """Acceptance #6: fresh app instance after restart resumes webhook handling and background reconcile polling."""
    approval1 = _FakeAsyncApprovalHandler(initial_payload={"approval_id": "ap_r1", "state": "PENDING"})
    app1, client1, _ = _make_app(tmp_path, _async_pack(approval1))
    sid1, oid1 = _open_order_in_session(app1, client1, intent="重启回调恢复单")
    _submit_approval(client1, sid1, oid1, title="回调单")
    did1, tok1 = _extract_dispatch(*approval1.captured_callbacks[-1])

    sid2, oid2 = _open_order_in_session(app1, client1, intent="重启轮询恢复单")
    _submit_approval(client1, sid2, oid2, title="轮询单")

    # Simulate full server restart with a fresh app & fresh WorkService against the same data_dir.
    approval2 = _FakeAsyncApprovalHandler(
        initial_payload={"approval_id": "ap_r1", "state": "PENDING"},
        poll_sequence=[{"approval_id": "ap_r1", "state": "APPROVED_AFTER_RESTART"}],
    )
    app2, _, anon2 = _make_app(tmp_path, _async_pack(approval2))
    sessions2 = app2.state.harness.sessions

    woken_by_sid: list[tuple[str, str]] = []
    wake_events = {sid1: threading.Event(), sid2: threading.Event()}

    class _RestartRuntime:
        name = "local"

        def run(self, request, controller):
            woken_by_sid.append((request.session_id, request.text))
            if request.session_id in wake_events:
                wake_events[request.session_id].set()
            return {"text": "重启后已唤醒", "runtime": "local"}

    monkeypatch.setattr(sessions2, "_runtime", lambda credential: _RestartRuntime())

    # 1. Webhook still authenticates & wakes order 1 after restart (cold in-memory cache).
    r_wh = anon2.post(f"/api/webhooks/work/{did1}?token={tok1}", json={"state": "APPROVED_VIA_WEBHOOK_POST_RESTART"})
    assert r_wh.status_code == 200 and r_wh.json() == {"ok": True, "recorded": True}
    assert wake_events[sid1].wait(timeout=5)
    _wait_idle(sessions2, sid1)

    # 2. Background poller discovers order 2 from SQLite after restart, polls reconcile, records & wakes!
    results = app2.state.harness.tick_async_receipts(now_dt=datetime.now(UTC) + timedelta(seconds=60))
    recorded = [r for r in results if r.get("recorded") and r.get("order_id") == oid2]
    assert len(recorded) == 1
    assert wake_events[sid2].wait(timeout=5)
    _wait_idle(sessions2, sid2)
    assert len(app2.state.work.read("alice", "async_approval", oid2)["steps"][0]["receipts"]) == 2


def test_connector_callback_url_http_declarative_and_python_isolated_and_redaction(tmp_path, monkeypatch):
    """Verify ctx.callback_url (python_isolated) and {{callback_url}} (http_declarative) with redaction & sync isolation."""

    class _FakeResponse:
        def __init__(self, body: bytes, status: int = 200):
            self.status = status
            self.headers = {"Content-Type": "application/json"}
            self._buf = io.BytesIO(body)

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    sent_requests: list[tuple[dict, dict]] = []

    class _FakeOpener:
        def open(self, req, timeout=25):
            headers = {k.lower(): v for k, v in req.header_items()}
            body = json.loads(req.data.decode("utf-8")) if req.data else {}
            sent_requests.append((headers, body))
            return _FakeResponse(b'{"accepted": true}')

    monkeypatch.setattr("pulla.work.sealed_runner.build_opener", lambda *a, **kw: _FakeOpener())

    class _EmptySecrets:
        def get_json(self, key):
            return {}

    # 1. http_declarative with sync_receipt=False -> {{callback_url}} expanded in headers & body_template, token redacted!
    http_async = SealedHandler(
        {
            "driver": "http_declarative",
            "kind": "action",
            "sync_receipt": False,
            "allowed_hosts": ["api.ding.local"],
            "test": {
                "execute": "https://api.ding.local/approvals",
                "reconcile": "https://api.ding.local/approvals/${request}",
            },
            "headers": {"X-Callback": "{{callback_url}}"},
            "body_template": {"note": "${note}", "callback": "{{callback_url}}"},
            "parameters": ["note"],
        },
        environment="test",
        secrets=_EmptySecrets(),
        mcp=None,
    )
    http_async.request_log = []
    http_async.diagnostics = {}
    cb_token = "super-secret-callback-token-99999"
    cb_url = f"https://pulla.example.com/api/webhooks/work/dsp_abc?token={cb_token}"
    with SealedHandler.callback_context(cb_url, cb_token):
        res = http_async.execute({"owner": "alice", "scope": {}, "slots": {}}, {"after": {"note": "报销"}}, "req-1")
    assert res.has_response
    headers_sent, body_sent = sent_requests[-1]
    assert headers_sent["x-callback"] == cb_url
    assert body_sent["callback"] == cb_url
    # Raw token must be redacted from request_log!
    assert cb_token not in json.dumps(http_async.request_log, ensure_ascii=False)

    # Without PULLA_PUBLIC_BASE_URL (empty callback_url), {{callback_url}} resolves cleanly to "".
    with SealedHandler.callback_context("", ""):
        http_async.execute({"owner": "alice", "scope": {}, "slots": {}}, {"after": {"note": "内网单"}}, "req-2")
    assert sent_requests[-1][1]["callback"] == ""

    # 2. http_declarative with sync_receipt=True -> {{callback_url}} NOT expanded (zero impact on sync capabilities).
    http_sync = SealedHandler(
        {
            "driver": "http_declarative",
            "kind": "action",
            "sync_receipt": True,
            "allowed_hosts": ["api.ding.local"],
            "test": {"execute": "https://api.ding.local/sync"},
            "body_template": {"callback": "{{callback_url}}"},
            "parameters": [],
        },
        environment="test",
        secrets=_EmptySecrets(),
        mcp=None,
    )
    with SealedHandler.callback_context(cb_url, cb_token):
        http_sync.execute({"owner": "alice", "scope": {}, "slots": {}}, {"after": {}}, "req-3")
    assert sent_requests[-1][1]["callback"] == "{{callback_url}}"

    # 3. python_isolated with sync_receipt=False -> ctx.callback_url is readable, read-only, and redacted in debug_logs!
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    py_source = (
        "def prepare(payload):\n"
        "    return {'summary': 'py', 'after': dict(payload)}\n"
        "def execute(payload, ctx):\n"
        "    print('debug url:', ctx.callback_url)\n"
        "    readonly_ok = False\n"
        "    try:\n"
        "        ctx.callback_url = 'tampered'\n"
        "    except AttributeError:\n"
        "        readonly_ok = True\n"
        "    return {'got_url': ctx.callback_url, 'readonly_ok': readonly_ok}\n"
        "def reconcile(payload, ctx):\n"
        "    return {'reconcile_cb': ctx.callback_url}\n"
    )
    py_async = SealedHandler(
        {
            "driver": "python_isolated",
            "kind": "action",
            "sync_receipt": False,
            "source": py_source,
            "parameters": [],
        },
        environment="test",
        secrets=_EmptySecrets(),
        mcp=None,
    )
    py_async.diagnostics = {}
    with SealedHandler.callback_context(cb_url, cb_token):
        py_res = py_async.execute({"owner": "alice", "scope": {}, "slots": {}}, {"after": {}}, "req-py")
    assert py_res.data["got_url"] == cb_url
    assert py_res.data["readonly_ok"] is True
    assert cb_token not in py_async.diagnostics.get("debug_logs", "")
    assert "[已隐藏]" in py_async.diagnostics.get("debug_logs", "")

    # In reconcile phase, ctx.callback_url is empty (only exposed on execute).
    with SealedHandler.callback_context(cb_url, cb_token):
        rec_res = py_async.reconcile({"owner": "alice", "scope": {}, "slots": {}}, "req-py")
    assert rec_res.data["reconcile_cb"] == ""


def test_e2e_sealed_http_callback_roundtrip_pending_recovery_and_expiry(tmp_path, monkeypatch):
    """Full roundtrip with real SealedHandler(http_declarative, sync_receipt=False), pending recovery, draft-focus guard, and 7-day expiry."""

    class _FakeResponse:
        def __init__(self, body: bytes, status: int = 200):
            self.status = status
            self.headers = {"Content-Type": "application/json"}
            self._buf = io.BytesIO(body)

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    captured_cb_urls: list[str] = []

    class _FakeOpener:
        def open(self, req, timeout=25):
            body = json.loads(req.data.decode("utf-8")) if req.data else {}
            if body.get("cb"):
                captured_cb_urls.append(body["cb"])
            return _FakeResponse(b'{"accepted": true, "status": "PENDING"}', status=202)

    monkeypatch.setattr("pulla.work.sealed_runner.build_opener", lambda *a, **kw: _FakeOpener())

    class _EmptySecrets:
        def get_json(self, key):
            return {}

    sealed_approval = SealedHandler(
        {
            "driver": "http_declarative",
            "kind": "action",
            "sync_receipt": False,
            "allowed_hosts": ["api.ding.local"],
            "test": {
                "execute": "https://api.ding.local/approvals",
                "reconcile": "https://api.ding.local/approvals/${request}",
            },
            "body_template": {"title": "${title}", "cb": "{{callback_url}}"},
            "parameters": ["title"],
        },
        environment="test",
        secrets=_EmptySecrets(),
        mcp=None,
    )
    app, client, anon = _make_app(tmp_path, _async_pack(sealed_approval))
    sessions = app.state.harness.sessions

    woken_prompts: list[str] = []
    wake_ev = threading.Event()

    class _Runtime:
        name = "local"

        def run(self, request, controller):
            woken_prompts.append(request.text)
            wake_ev.set()
            return {"text": "收到回调", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: _Runtime())

    sid, oid = _open_order_in_session(app, client, intent="真实连接器异步回调单")
    _submit_approval(client, sid, oid, title="合同审批")
    assert len(captured_cb_urls) == 1
    cb_url = captured_cb_urls[0]
    assert cb_url.startswith("https://pulla.example.com/api/webhooks/work/dsp_")
    parsed = urlsplit(cb_url)

    # First check opening-draft focus guard: while user is on an opening card, webhook records + notifies but does NOT wake.
    sessions.workbench.preview("alice", sid, "async_approval", "另一张草稿单", {"route": "standard", "goal": "standard"})
    r_draft = anon.post(f"{parsed.path}?{parsed.query}", json={"stage": "draft_guard", "status": "IN_PROGRESS"})
    assert r_draft.status_code == 200 and r_draft.json() == {"ok": True, "recorded": True}
    assert woken_prompts == []

    # Cancel the draft card so session returns to Order focus, then send a new callback -> wakes cleanly!
    draft_card = sessions.store.work_context("alice", sid)["work_card"]
    sessions.workbench.select_opening("alice", sid, draft_card["id"], cancel=True)
    r_live = anon.post(f"{parsed.path}?{parsed.query}", json={"stage": "final", "status": "APPROVED"})
    assert r_live.status_code == 200 and r_live.json() == {"ok": True, "recorded": True}
    assert wake_ev.wait(timeout=5)
    _wait_idle(sessions, sid)
    assert len(woken_prompts) == 1

    # Expired (> 7 days) dispatch is rejected with 403 and closed!
    dispatch_id, raw_token = _extract_dispatch(cb_url)
    expired_outcome = app.state.work.ingest_async_webhook(
        dispatch_id,
        b'{"stage": "too_late"}',
        "application/json",
        now_dt=datetime.now(UTC) + timedelta(days=8),
    )
    assert expired_outcome["active"] is False
    assert anon.post(f"{parsed.path}?{parsed.query}", json={"stage": "after_expiry"}).status_code == 403

    # Frozen pending dispatch (initial execute got no reply) recovers cleanly when webhook delivers first receipt!
    pending_handler = _FakeAsyncApprovalHandler(initial_payload=None)
    app_p, client_p, anon_p = _make_app(tmp_path / "pending_case", _async_pack(pending_handler))
    woken_p = threading.Event()
    monkeypatch.setattr(
        app_p.state.harness.sessions,
        "_runtime",
        lambda credential: type("_R", (), {"name": "local", "run": lambda self, req, ctrl: (woken_p.set(), {"text": "ok", "runtime": "local"})[1]})(),
    )
    sid_p, oid_p = _open_order_in_session(app_p, client_p, intent="超时冻结恢复单")
    sub_p = _submit_approval(client_p, sid_p, oid_p, title="超时单")
    assert sub_p["frozen"] is not None
    did_p, tok_p = _extract_dispatch(*pending_handler.captured_callbacks[-1])
    r_p = anon_p.post(f"/api/webhooks/work/{did_p}?token={tok_p}", json={"status": "RECOVERED"})
    assert r_p.status_code == 200 and r_p.json() == {"ok": True, "recorded": True}
    assert woken_p.wait(timeout=5)
    _wait_idle(app_p.state.harness.sessions, sid_p)
    view_p = app_p.state.work.read("alice", "async_approval", oid_p)
    assert view_p["frozen"] is None
    assert len(view_p["steps"][0]["receipts"]) == 1
