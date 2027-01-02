"""Windows shared-library symlink targets must be kernel-resolvable and fail-safe without privileges."""
import os
from pathlib import Path

import pytest

from pulla.accounts.paths import SHARED_DIR
from pulla.sessions.workspace import Workspace


@pytest.mark.skipif(os.name != "nt", reason="native Windows symlinks")
def test_windows_shared_link_uses_backslash_target_and_upgrades_legacy_link(tmp_path):
    account = tmp_path / "accounts" / "alice"
    sroot = account / "sessions" / "s1"
    sroot.mkdir(parents=True)

    # Pre-create legacy forward-slash link the way old Pulla did (unresolvable by Windows kernel).
    link = sroot / SHARED_DIR
    try:
        os.symlink(f"../../{SHARED_DIR}", link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink privilege unavailable: {exc}")

    ws = Workspace(sroot)
    assert ws.shared == (account / SHARED_DIR).resolve()
    assert (sroot / SHARED_DIR).resolve() == (account / SHARED_DIR).resolve()
    raw_target = os.readlink(link)
    assert "/" not in raw_target
    assert "\\" in raw_target


@pytest.mark.skipif(os.name != "nt", reason="native Windows symlinks")
def test_windows_shared_link_privilege_denied_falls_back_cleanly(tmp_path, monkeypatch):
    account = tmp_path / "accounts" / "alice"
    sroot = account / "sessions" / "s2"
    sroot.mkdir(parents=True)

    def deny_symlink(*args, **kwargs):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(os, "symlink", deny_symlink)
    ws = Workspace(sroot)
    # Falls back to direct account shared path without raising or leaving broken mount.
    assert ws.shared == (account / SHARED_DIR).resolve()
