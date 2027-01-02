"""Windows shared-library symlink targets must be kernel-resolvable and fail-safe without privileges."""
import os

import pytest

from pulla.accounts.file_access import FileAccess
from pulla.accounts.paths import SHARED_DIR
from pulla.container.files import _LocalFiles, ContainerFileError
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
@pytest.mark.parametrize("legacy", [False, True])
def test_windows_shared_link_privilege_denied_falls_back_cleanly(tmp_path, monkeypatch, legacy):
    account = tmp_path / "accounts" / "alice"
    sroot = account / "sessions" / "s2"
    sroot.mkdir(parents=True)
    if legacy:
        try:
            os.symlink("../../shared", sroot / SHARED_DIR, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"cannot create legacy fixture: {exc}")

    def deny_symlink(*args, **kwargs):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(os, "symlink", deny_symlink)
    ws = Workspace(sroot)
    # Falls back to direct account shared path without raising or leaving broken mount.
    assert ws.shared == (account / SHARED_DIR).resolve()
    ws.resolve("shared/中文.txt").write_text("ok")
    assert [item["path"] for item in ws.list()] == ["shared"]
    access = FileAccess(tmp_path, "alice", "s2", sroot)
    for path in ("shared/中文.txt", "/pulla/sessions/s2/shared/中文.txt"):
        assert access.resolve(path) == str(ws.shared / "中文.txt")
    fs = _LocalFiles(tmp_path, "alice")
    virtual, target = fs._resolve("/pulla/sessions/s2/shared/中文.txt")
    assert target.read_text() == "ok"
    virtual, target = fs._resolve("/pulla/sessions/s2/shared")
    with pytest.raises(ContainerFileError):
        fs._writable(virtual, target, entry=True)
