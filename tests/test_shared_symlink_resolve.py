"""Cross-mount account symlinks (session ./shared -> account library) must resolve, external escapes must 403."""

from pathlib import Path

import pytest

from pulla.accounts.paths import account_root, account_shared_dir, account_sessions_dir, ensure_account
from pulla.container.files import ContainerFiles, ContainerFileError


def test_session_shared_symlink_resolves_but_external_escape_blocked(tmp_path):
    data_dir = tmp_path / "data"
    ensure_account(data_dir, "admin")
    shared_host = account_shared_dir(data_dir, "admin")
    shared_host.mkdir(parents=True, exist_ok=True)
    (shared_host / "qa_lib_doc.txt").write_text("shared library body 049", encoding="utf-8")

    sess_host = account_sessions_dir(data_dir, "admin") / "s1"
    sess_host.mkdir(parents=True, exist_ok=True)
    link = sess_host / "shared"
    os_symlink_dir(shared_host, link)

    # Symlink pointing outside any account mount must still be rejected
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir(parents=True, exist_ok=True)
    (outside_dir / "secret.txt").write_text("top secret", encoding="utf-8")
    escape_link = sess_host / "escape_dir"
    os_symlink_dir(outside_dir, escape_link)

    svc = ContainerFiles(data_dir, "admin", environ={"PULLA_RUNTIME": "local"})
    res = svc.call("list", path="/pulla/sessions/s1/shared")
    names = [f["name"] for f in res["files"]]
    assert "qa_lib_doc.txt" in names, res

    with pytest.raises(ContainerFileError) as exc:
        svc.call("list", path="/pulla/sessions/s1/escape_dir")
    assert getattr(exc.value, "status", None) == 403


def os_symlink_dir(src: Path, dst: Path):
    import os
    try:
        os.symlink(str(src), str(dst), target_is_directory=True)
    except OSError:
        # Windows non-elevated fallback: directory junction via mklink
        import subprocess
        subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], check=True, capture_output=True)
