"""Measure observed delays. Never copy messages, tool inputs or user answers into metrics."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic


class TurnTiming:
    def __init__(self):
        self._lock = Lock()
        self._start = monotonic()
        self._waits = 0
        self._waiting = 0
        self._wait_seconds = 0
        self._first = None
        self.prepared_ms = None

    def elapsed(self):
        return round((monotonic() - self._start) * 1000)

    def observe(self, event):
        if event.type in {"text", "text_delta", "tool", "permission"}:
            with self._lock:
                if self._first is None:
                    self._first = self.elapsed()

    @contextmanager
    def waiting(self):
        # Parallel permission prompts may overlap. Count the wall-clock interval once.
        with self._lock:
            self._waits += 1
            if not self._waiting:
                self._since = monotonic()
            self._waiting += 1
        try:
            yield
        finally:
            with self._lock:
                self._waiting -= 1
                if not self._waiting:
                    self._wait_seconds += monotonic() - self._since

    def snapshot(self, result, status):
        with self._lock:
            trace = result.get("tool_trace") or []
            return {
                "status": status,
                "elapsed_ms": self.elapsed(),
                "prepared_ms": self.prepared_ms,
                "first_feedback_ms": self._first,
                # The SDK may include earlier requests on resume. This value
                # cannot be subtracted from observed wall time.
                "sdk_reported_api_ms": result.get("model_api_ms"),
                "model_stream_ms": result.get("model_stream_ms"),
                "model_requests": result.get("model_requests"),
                "tool_sum_ms": sum(max(0, int(t.get("duration_ms") or 0)) for t in trace),
                "tool_failures": sum(t.get("ok") is False for t in trace),
                "waits": self._waits,
                "wait_ms": round(self._wait_seconds * 1000),
            }
