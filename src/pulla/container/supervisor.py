"""Executed INSIDE the account container; revocation kills the CLI process group.

The gateway refreshes a short lease file on the shared config volume. Missing,
expired or malformed leases fail closed, including when the gateway is killed.
No model keys are serialized here or written into the lease.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def main():
    run_id = os.environ["PULLA_RUN_ID"]
    if not run_id or any(c not in "0123456789abcdef-" for c in run_id):
        raise SystemExit("invalid run identity")
    lease = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "pulla-runs" / run_id
    def valid():
        try:
            return float(lease.read_text()) > time.time()
        except (OSError, ValueError):
            return False
    if not valid():
        raise SystemExit("control lease expired")
    # Linux subreaper keeps detached SDK/background grandchildren owned by this turn.
    if sys.platform == "linux":
        import ctypes
        if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
            raise SystemExit("cannot establish process ownership")
    child = subprocess.Popen(sys.argv[1:], start_new_session=True)
    try:
        while child.poll() is None:
            if not valid():
                break
            time.sleep(0.1)
    finally:
        # Gather descendants before parents exit; Linux subreaper also adopts orphans.
        def descendants(pid):
            try:
                children = [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
            except OSError:
                return []
            return [n for p in children for n in [*descendants(p), p]]
        owned = descendants(os.getpid())
        for pid in owned:
            try: os.kill(pid, signal.SIGKILL)
            except ProcessLookupError: pass
        # Always clean descendants, including shell/background tools after CLI exit.
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait()
    return child.returncode


if __name__ == "__main__":
    sys.exit(main())
