"""Persist streaming text in 100ms batches and coalesce transient progress snapshots."""

import threading
from time import monotonic

_IMPORTANT_PROGRESS_KEYS = ("produced_files", "pending_external", "retry_reason", "retry_count")


class TurnEvents:
    def __init__(self, store, turn_id, *, progress_interval: float = 0.25):
        self.store, self.turn_id = store, turn_id
        self.progress_interval = max(0.0, float(progress_interval))
        self.lock = threading.RLock()
        self.pending: list[str] = []
        self.closed = False
        self.timer: threading.Timer | None = None
        self._progress_timer: threading.Timer | None = None
        self._pending_progress: dict | None = None
        self._last_progress: dict | None = None
        self._last_progress_at = 0.0

    def _flush_text(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.pending:
            text = "".join(self.pending)
            self.store.append_event(self.turn_id, "text_delta", {"text": text})
            self.pending.clear()

    def _flush_progress(self):
        with self.lock:
            if self._progress_timer:
                self._progress_timer.cancel()
                self._progress_timer = None
            snap = self._pending_progress
            self._pending_progress = None
            if snap is not None and snap != self._last_progress:
                self.store.append_event(self.turn_id, "progress", snap)
                self._last_progress = snap
                self._last_progress_at = monotonic()

    def _flush(self):
        with self.lock:
            self._flush_text()

    def emit(self, kind, data):
        with self.lock:
            if self.closed:
                return
            if kind == "text_delta":
                self.pending.append(data.get("text") or "")
                if self.timer is None:
                    self.timer = threading.Timer(0.1, self._flush)
                    self.timer.daemon = True
                    self.timer.start()
                return
            if kind == "progress":
                snap = dict(data or {})
                if self._pending_progress is None and snap == self._last_progress:
                    return
                important_changed = self._last_progress is None or any(
                    snap.get(key) != self._last_progress.get(key) for key in _IMPORTANT_PROGRESS_KEYS
                )
                now = monotonic()
                if important_changed or self.progress_interval <= 0 or (now - self._last_progress_at) >= self.progress_interval:
                    if self._progress_timer:
                        self._progress_timer.cancel()
                        self._progress_timer = None
                    self._pending_progress = None
                    if snap != self._last_progress:
                        self.store.append_event(self.turn_id, "progress", snap)
                        self._last_progress = snap
                        self._last_progress_at = now
                else:
                    self._pending_progress = snap
                    if self._progress_timer is None:
                        delay = max(0.01, self.progress_interval - (now - self._last_progress_at))
                        self._progress_timer = threading.Timer(delay, self._flush_progress)
                        self._progress_timer.daemon = True
                        self._progress_timer.start()
                return
            self._flush_text()
            self.store.append_event(self.turn_id, kind, data)

    def close(self):
        with self.lock:
            self.closed = True
            self._flush_text()
            self._flush_progress()
