"""Tests for the unified pulla CLI."""

from __future__ import annotations

import os
import socket

import pytest

from pulla import cli


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_cli_version_and_help(capsys):
    assert cli.main(["--version"]) == 0
    assert "pulla " in capsys.readouterr().out
    assert cli.main([]) == 0
    assert "usage: pulla" in capsys.readouterr().out


def test_upgrade_version_selects_release_not_display(monkeypatch):
    requested = []
    monkeypatch.setattr(cli, "cmd_upgrade", lambda args, home: requested.append(args.version) or 0)
    assert cli.main(["upgrade", "--version", "v0.2.13"]) == 0
    assert cli.main(["upgrade"]) == 0
    assert requested == ["v0.2.13", None]


def test_cli_config_load_and_save(tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_HOME", str(tmp_path))
    cfg = cli.load_config()
    assert cfg["mode"] == "local"
    assert cfg["port"] == 8780

    cfg["port"] = 9999
    cli.save_config(cfg)
    assert cli.load_config()["port"] == 9999

    # PowerShell 5.1 UTF-8 BOM config files must still parse cleanly.
    cli.config_path(tmp_path).write_bytes(b'\xef\xbb\xbf{"mode": "docker", "port": 9001}\n')
    bom_cfg = cli.load_config()
    assert bom_cfg["mode"] == "docker" and bom_cfg["port"] == 9001


def test_cli_doctor_local_mode(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PULLA_HOME", str(tmp_path))
    monkeypatch.delenv("PULLA_ALLOW_HOST_PYTHON_ISOLATED", raising=False)
    code = cli.main(["doctor"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Python" in out
    assert "Claude Agent SDK" in out
    assert "Claude Code CLI" in out
    assert "Mode" in out
    assert "Host python_iso" in out and "enabled" in out

    monkeypatch.setenv("PULLA_ALLOW_HOST_PYTHON_ISOLATED", "0")
    assert cli.main(["doctor"]) == 0
    assert "disabled" in capsys.readouterr().out


def test_cli_doctor_fails_when_bundled_cli_missing(tmp_path, monkeypatch, capsys):
    import pulla.sdkhost as sdkhost_mod

    monkeypatch.setenv("PULLA_HOME", str(tmp_path))
    monkeypatch.setattr(sdkhost_mod, "bundled_cli", lambda: None)
    code = cli.main(["doctor"])
    out = capsys.readouterr().out
    assert code == 1
    assert "Claude Code CLI" in out and "FAIL" in out


def test_cli_doctor_docker_mode_succeeds_without_local_sdk(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    import pulla.harness.factory as factory_mod

    home = tmp_path / "pulla-home"
    compose_dir = tmp_path / "compose"
    compose_dir.mkdir()
    (compose_dir / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setenv("PULLA_HOME", str(home))
    cli.save_config({**cli.default_config(home), "mode": "docker", "compose_dir": str(compose_dir)}, home)

    monkeypatch.setattr(factory_mod, "sdk_available", lambda: False)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))

    code = cli.main(["doctor"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Compose Dir" in out
    assert "Claude Agent SDK" not in out


def test_cli_resolve_tool_python_follows_uv_symlink(tmp_path):
    tool_bin = tmp_path / "uv" / "tools" / "pulla" / "bin"
    tool_bin.mkdir(parents=True)
    real_pulla = tool_bin / "pulla"
    real_py = tool_bin / ("python.exe" if cli.os.name == "nt" else "python")
    real_pulla.write_text("#!/bin/sh\n", encoding="utf-8")
    real_py.write_text("", encoding="utf-8")

    local_bin = tmp_path / "local" / "bin"
    local_bin.mkdir(parents=True)
    link = local_bin / "pulla"
    link.symlink_to(real_pulla)

    resolved = cli._resolve_tool_python(str(link))
    assert resolved == real_py.resolve()


def test_cli_uninstall_docker_purge_targets_compose_dir(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    home = tmp_path / "pulla-home"
    compose_dir = tmp_path / "compose"
    (compose_dir / "data").mkdir(parents=True)
    (compose_dir / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (compose_dir / "data" / "marker.txt").write_text("docker-data", encoding="utf-8")

    unrelated_local = tmp_path / "unrelated-local-data"
    unrelated_local.mkdir()
    (unrelated_local / "keep.txt").write_text("keep", encoding="utf-8")

    monkeypatch.setenv("PULLA_HOME", str(home))
    cli.save_config(
        {**cli.default_config(home), "mode": "docker", "compose_dir": str(compose_dir), "data_dir": str(unrelated_local)},
        home,
    )

    calls = []
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: (calls.append((cmd, kw.get("cwd"))), SimpleNamespace(returncode=0))[1])

    rc = cli.main(["uninstall", "--purge", "--yes"])
    assert rc == 0
    assert (["docker", "compose", "down", "-v"], compose_dir.resolve()) in calls
    assert not (compose_dir / "data").exists()
    assert not home.exists()
    assert (unrelated_local / "keep.txt").is_file()


def test_cli_start_status_logs_stop_lifecycle(tmp_path, monkeypatch, capsys):
    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    pytest.importorskip("claude_agent_sdk")

    home = tmp_path / "pulla-home"
    port = _free_port()
    monkeypatch.setenv("PULLA_HOME", str(home))
    monkeypatch.setenv("PULLA_BROWSER", "off")

    try:
        rc = cli.main(["start", "--no-browser", "--port", str(port), "--data", str(home / "data")])
        captured = capsys.readouterr()
        out = captured.out
        if rc != 0:
            log_file = cli.log_path(home)
            log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
            raise AssertionError(f"rc={rc} stdout={out!r} stderr={captured.err!r} log={log_text!r}")
        assert f"http://localhost:{port}" in out
        assert cli.pid_path(home).is_file()

        # Status reports running
        rc_status = cli.main(["status"])
        st_out = capsys.readouterr().out
        assert rc_status == 0
        assert "running" in st_out
        assert "mode" in st_out.lower()

        # Calling start again is idempotent
        rc_again = cli.main(["start", "--port", str(port)])
        again_out = capsys.readouterr().out
        assert rc_again == 0
        assert "已在运行" in again_out

        # Logs works
        assert cli.main(["logs", "-n", "10"]) == 0
        capsys.readouterr()

        # Stop cleanly terminates server and removes PID file
        assert cli.main(["stop"]) == 0
        assert not cli.pid_path(home).exists()
        assert cli.main(["status"]) == 3
    finally:
        # Guarantee cleanup even if an assertion fails
        pid = cli._read_pid(home)
        if pid:
            cli._stop_pid(pid)
            cli.pid_path(home).unlink(missing_ok=True)
