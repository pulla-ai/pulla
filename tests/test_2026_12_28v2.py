"""Regression tests for 2026-12-28v2 long-turn performance & observability improvements."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from pulla.server.app import create_app
from pulla.sessions.events import TurnEvents
from pulla.sessions.service import _scan_recent_workspace_files
from pulla.sessions.timing import TurnTiming
from pulla.templates.access import Access


def test_b1_turn_events_coalesce_redundant_progress_and_preserve_critical_updates(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"alice"})), environ={})
    store = app.state.harness.sessions.store
    sid = app.state.harness.sessions.create("alice", title="长单事件测试")["id"]
    store.record_turn("alice", sid, "turn-prog")

    buf = TurnEvents(store, "turn-prog", progress_interval=0.25)
    # Simulate 50 rapid tool start/end pairs with progress snapshots.
    for i in range(50):
        buf.emit("tool", {"name": "Bash", "phase": "start", "index": i})
        buf.emit("progress", {"action": "运行脚本", "produced_files": [], "pending_external": None, "retry_reason": None, "retry_count": 0})
        buf.emit("tool", {"name": "Bash", "phase": "end", "index": i, "ok": True})
        buf.emit("progress", {"action": "运行脚本", "produced_files": [], "pending_external": None, "retry_reason": None, "retry_count": 0})
    # Critical field changes (produced_files & retry_reason) flush immediately.
    buf.emit("progress", {"action": "运行脚本", "produced_files": ["report.xlsx"], "pending_external": None, "retry_reason": None, "retry_count": 0})
    buf.emit("progress", {"action": "重试中", "produced_files": ["report.xlsx"], "pending_external": None, "retry_reason": "限流重试", "retry_count": 1})
    # Final action change before close is flushed by close().
    buf.emit("progress", {"action": "收尾 3/3", "produced_files": ["report.xlsx"], "pending_external": None, "retry_reason": "限流重试", "retry_count": 1})
    buf.close()

    events = store.get_turn("alice", sid, "turn-prog")["events"]
    progress_events = [e for e in events if e["type"] == "progress"]
    # 103 progress emits collapsed into <= 5 persisted rows (initial + produced_files + retry + close).
    assert len(progress_events) <= 5
    assert any("report.xlsx" in (e["data"].get("produced_files") or []) for e in progress_events)
    assert any(e["data"].get("retry_reason") == "限流重试" for e in progress_events)
    assert progress_events[-1]["data"]["action"] == "收尾 3/3"


def test_b1_context_usage_persistence_is_throttled_and_flushed_on_finish(tmp_path, monkeypatch):
    app = create_app(tmp_path, access=Access(frozenset({"alice"})), environ={})
    sessions = app.state.harness.sessions
    sid = sessions.create("alice", title="上下文落库节流测试")["id"]

    writes = []
    orig_set_usage = sessions.store.set_usage

    def counted_set_usage(actor, session_id, usage):
        writes.append(dict(usage))
        return orig_set_usage(actor, session_id, usage)

    monkeypatch.setattr(sessions.store, "set_usage", counted_set_usage)

    class ManyContextRuntime:
        name = "local"

        def run(self, request, controller):
            # 30 tiny context increments (< 2% ratio delta each, within < 5s) -> throttled writes,
            # followed by turn ending without ResultMessage usage so dirty flush persists final value.
            for i in range(30):
                controller.emit(
                    "context",
                    context_tokens=10000 + i * 20,
                    context_limit=200000,
                    turn_input_tokens=1000 * (i + 1),
                    turn_output_tokens=50 * (i + 1),
                )
            return {"text": "完成", "status": "done", "runtime": "local", "tool_trace": []}

    monkeypatch.setattr(sessions, "_runtime", lambda _: ManyContextRuntime())
    turn = sessions.turn("alice", sid, "开始执行")
    assert turn["status"] == "done"
    # First context emit persists + final dirty flush persists -> 2 writes instead of 30!
    assert len(writes) <= 3
    raw_usage = sessions.store.get("alice", sid, message_limit=0)["usage"]
    stored_usage = json.loads(raw_usage) if isinstance(raw_usage, str) else raw_usage
    assert stored_usage["context_tokens"] == 10000 + 29 * 20
    # All 30 live context SSE events are still emitted for real-time UI updates.
    ev = sessions.store.get_turn("alice", sid, turn["turn_id"])["events"]
    ctx_events = [e for e in ev if e["type"] == "context"]
    assert len(ctx_events) == 30 and ctx_events[-1]["data"]["context_tokens"] == 10000 + 29 * 20


def test_b1_workspace_scan_prunes_ignored_directories(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    # Populate 300 noisy files inside ignored directories; without pruning they would exhaust the 240-file cap.
    for d in ("node_modules/pkg", ".venv/lib", "__pycache__", ".pulla"):
        folder = ws / d
        folder.mkdir(parents=True)
        for i in range(80):
            (folder / f"noise_{i}.js").write_text("x", encoding="utf-8")
    target = ws / "outputs" / "final_report.xlsx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"real")

    found = _scan_recent_workspace_files(ws, time.time() - 5)
    assert "final_report.xlsx" in found
    assert not any(name.startswith("noise_") for name in found)


def test_o1_turn_timing_tracks_first10_vs_last10_and_excludes_human_wait():
    now = [100.0]

    def clock():
        return now[0]

    timing = TurnTiming(clock=clock)
    timing.observe(SimpleNamespace(type="status", data={"phase": "running"}))

    # 12 tool steps: first 10 have 1.0s model gap, last 2 have 4.0s model gap.
    # Step 5 also includes a 20.0s human permission wait that must be excluded!
    for i in range(12):
        gap = 1.0 if i < 10 else 4.0
        if i == 5:
            with timing.waiting():
                now[0] += 20.0
        now[0] += gap
        timing.observe(SimpleNamespace(type="tool", data={"phase": "start", "index": i}))
        now[0] += 0.2  # tool execution time
        timing.observe(SimpleNamespace(type="tool", data={"phase": "end", "index": i, "ok": True}))

    now[0] += 4.0
    timing.observe(SimpleNamespace(type="text_delta", data={"text": "done"}))

    trace = [{"name": "Bash", "duration_ms": 200, "ok": True} for _ in range(12)]
    snap = timing.snapshot({"tool_trace": trace, "model_api_ms": 22000, "model_stream_ms": 1500}, "done")
    assert snap["tool_count"] == 12
    assert snap["tool_total_ms"] == 2400
    assert snap["tool_sum_ms"] == 2400
    assert snap["model_api_ms"] == 22000
    assert snap["model_step_count"] == 13
    assert snap["first_10_avg_ms"] == 1000
    # Last 10 steps = 7 steps of 1000ms + 3 steps of 4000ms = 19000 / 10 = 1900ms
    assert snap["last_10_avg_ms"] == 1900
    assert snap["wait_ms"] == 20000


def test_b1_early_worker_init_failure_does_not_crash_in_finally(tmp_path, monkeypatch):
    from pulla.execution import CURRENT

    app = create_app(tmp_path, access=Access(frozenset({"alice"})), environ={})
    sessions = app.state.harness.sessions
    sid = sessions.create("alice", title="初始化失败清理测试")["id"]

    # Force an exception inside _run_worker before workspace/model locals would have been initialized.
    def boom(*args, **kwargs):
        raise RuntimeError("early init failure x-api-key: secret-token-abc")

    monkeypatch.setattr(sessions, "_ensure_sdk_roots", boom)
    turn = sessions.turn("alice", sid, "触发早期错误")
    assert turn["status"] == "error"
    assert "secret-token-abc" not in (turn.get("text") or "")
    # CURRENT execution scope must have been reset cleanly in finally (no UnboundLocalError!).
    assert CURRENT.get(None) is None
    # Only a single error event recorded (not doubled by _fail_worker crash fallback).
    events = sessions.store.get_turn("alice", sid, turn["turn_id"])["events"]
    error_events = [e for e in events if e["type"] == "error"]
    assert len(error_events) == 1
    assert "secret-token-abc" not in str(error_events[0])
