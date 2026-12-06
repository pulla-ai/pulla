"""Persist streaming text in 100ms batches, preserving boundaries and reconnect cursors."""
import threading

class TurnEvents:
    def __init__(self, store, turn_id):
        self.store, self.turn_id = store, turn_id
        self.lock = threading.RLock()
        self.pending = []
        self.closed = False
        self.timer = None

    def _flush(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.pending:
                text = ''.join(self.pending)
                self.store.append_event(self.turn_id, 'text_delta', {'text':text})
                self.pending.clear()

    def emit(self, kind, data):
        with self.lock:
            if self.closed:
                return
            if kind == 'text_delta':
                self.pending.append(data.get('text') or '')
                if self.timer is None:
                    self.timer = threading.Timer(0.1, self._flush)
                    self.timer.daemon = True
                    self.timer.start()
            else:
                self._flush()
                self.store.append_event(self.turn_id, kind, data)

    def close(self):
        with self.lock:
            self.closed = True
            self._flush()
