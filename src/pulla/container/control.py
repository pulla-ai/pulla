"""Gateway-owned, revocable leases for processes inside an account container."""
from pathlib import Path
import os
import threading
import time
from uuid import uuid4


class ControlLease:
    def __init__(self, config_dir: Path, *, stopped=lambda: False, ttl=5, identity=None):
        self.id = identity or uuid4().hex
        if not self.id or any(c not in '0123456789abcdef-' for c in self.id):
            raise ValueError('invalid run identity')
        self.path = config_dir / "pulla-runs" / self.id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._closed = threading.Event()
        self._stopped, self._ttl = stopped, ttl
        # Keep the inode stable: atomic replace can briefly appear missing on
        # macOS/Colima shared mounts. An open fd also cannot recreate a revoked lease.
        self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            self._refresh()
        except BaseException:
            os.close(self._fd)
            self.path.unlink(missing_ok=True)
            raise
        self._thread = threading.Thread(target=self._keep, name="pulla-control-lease", daemon=True)
        self._thread.start()

    def _refresh(self):
        os.pwrite(self._fd, f'{time.time() + self._ttl:020.6f}'.encode('ascii'), 0)

    def _keep(self):
        try:
            while not self._closed.wait(0.25) and not self._stopped():
                self._refresh()
        except OSError:
            pass  # Failing to renew must stop execution.
        finally:
            self.path.unlink(missing_ok=True)
            os.close(self._fd)

    def close(self):
        self._closed.set()
        self.path.unlink(missing_ok=True)
        self._thread.join(timeout=0.5)
        self.path.unlink(missing_ok=True)
