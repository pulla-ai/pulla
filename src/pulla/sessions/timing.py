"""Measure observed delays. Never copy messages, tool inputs or user answers into metrics."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic


class TurnTiming:
    def __init__(self, *, clock=None):
        self._clock = clock
        self._lock = Lock()
        self._start = self._now()
        self._waits = 0
        self._waiting = 0
        self._wait_seconds = 0.0
        self._since = 0.0
        self._first = None
        self.prepared_ms = None
        self._active_tools = 0
        self._step_started: float | None = None
        self._step_wait_base = 0.0
        self._step_latencies_ms: list[int] = []

    def _now(self) -> float:
        return self._clock() if self._clock is not None else monotonic()

    def _wait_total_locked(self, now: float) -> float:
        return self._wait_seconds + ((now - self._since) if self._waiting else 0.0)

    def _finish_model_gap_locked(self, now: float) -> None:
        if self._step_started is None:
            return
        waited = self._wait_total_locked(now) - self._step_wait_base
        gap_ms = max(0, round(((now - self._step_started) - max(0.0, waited)) * 1000))
        self._step_latencies_ms.append(gap_ms)
        self._step_started = None

    def elapsed(self):
        return round((self._now() - self._start) * 1000)

    def observe(self, event):
        etype = getattr(event, "type", None)
        data = getattr(event, "data", None) or {}
        now = self._now()
        with self._lock:
            if etype in {"text", "text_delta", "tool", "permission"} and self._first is None:
                self._first = round((now - self._start) * 1000)
            if etype == "status" and data.get("phase") == "running":
                if self._step_started is None and self._active_tools == 0:
                    self._step_started = now
                    self._step_wait_base = self._wait_total_locked(now)
            elif etype == "tool":
                phase = data.get("phase")
                if phase == "start":
                    if self._active_tools == 0:
                        self._finish_model_gap_locked(now)
                    self._active_tools += 1
                else:
                    if self._active_tools > 0:
                        self._active_tools -= 1
                    if self._active_tools == 0:
                        self._step_started = now
                        self._step_wait_base = self._wait_total_locked(now)
            elif etype in {"text", "text_delta"} and self._active_tools == 0:
                self._finish_model_gap_locked(now)

    @contextmanager
    def waiting(self):
        # Parallel permission prompts may overlap. Count the wall-clock interval once.
        with self._lock:
            self._waits += 1
            if not self._waiting:
                self._since = self._now()
            self._waiting += 1
        try:
            yield
        finally:
            with self._lock:
                self._waiting -= 1
                if not self._waiting:
                    self._wait_seconds += self._now() - self._since

    def snapshot(self, result, status):
        with self._lock:
            trace = result.get("tool_trace") or []
            tool_sum = sum(max(0, int(t.get("duration_ms") or 0)) for t in trace)
            steps = list(self._step_latencies_ms)
            first_10 = steps[:10]
            last_10 = steps[-10:]
            return {
                "status": status,
                "elapsed_ms": self.elapsed(),
                "prepared_ms": self.prepared_ms,
                "first_feedback_ms": self._first,
                # The SDK may include earlier requests on resume. This value
                # cannot be subtracted from observed wall time.
                "sdk_reported_api_ms": result.get("model_api_ms"),
                "model_api_ms": result.get("model_api_ms"),
                "model_stream_ms": result.get("model_stream_ms"),
                "model_requests": result.get("model_requests"),
                "tool_count": len(trace),
                "tool_sum_ms": tool_sum,
                "tool_total_ms": tool_sum,
                "tool_failures": sum(t.get("ok") is False for t in trace),
                "model_step_count": len(steps),
                "first_10_avg_ms": round(sum(first_10) / len(first_10)) if first_10 else None,
                "last_10_avg_ms": round(sum(last_10) / len(last_10)) if last_10 else None,
                "waits": self._waits,
                "wait_ms": round(self._wait_seconds * 1000),
            }
