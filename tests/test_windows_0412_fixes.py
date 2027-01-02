"""Regressions for the four TX2 Windows v0.4.12 fixes:
1. Windows install.ps1 / cmd_upgrade stop service & atomic-backup / rollback / in-place fallback.
2. Windows AppContainer browser: no host loopback outlet, headless default, --disable-gpu,
   and --no-proxy-server when WinINET has a loopback proxy.
3. Browser status consistency: worker exit clears stale state, last_error propagated.
4. Built-in skills do not instruct local mode to invoke container-only pulla-netcheck.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from pulla import cli
from pulla.browser import local as browser_local
from pulla.browser.session import BrowserWorker
from pulla.container import egress

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_install_ps1_stops_service_and_protects_existing_tool_dir():
    script = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "function Stop-RunningPulla" in script
    assert "function Install-PullaLocalTool" in script
    assert "[System.IO.Directory]::Move($toolDir, $backupDir)" in script
    assert "[System.IO.Directory]::Move($backupDir, $toolDir)" in script
    assert "existing Pulla installation remains intact" in script


def test_windows_safe_upgrade_ps1_has_backup_rollback_and_inplace_fallback():
    ps1 = cli._windows_safe_upgrade_ps1(
        uv_bin=r"C:\Users\demo\.local\bin\uv.exe",
        python_spec="3.12",
        install_spec="pulla[server,harness] @ https://example.com/pulla-0.4.13-py3-none-any.whl",
        mirror="cn",
        saved_pkgs=["openpyxl"],
        was_running=True,
        caller_pid=12345,
    )
    assert "[System.IO.Directory]::Move($toolDir, $backupDir)" in ps1
    assert "[System.IO.Directory]::Move($backupDir, $toolDir)" in ps1
    assert "Existing installation was left intact" in ps1
    assert "openpyxl" in ps1
    assert "pulla start" in ps1


def test_windows_browser_skips_loopback_outlet_and_uses_headless_disable_gpu(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    if os.name != "nt":
        monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    monkeypatch.setattr(browser_local, "_windows_has_loopback_system_proxy", lambda: True)

    env = {}
    with egress.outlet(env, browser=True) as endpoint:
        assert endpoint is None
        assert "PULLA_ACCOUNT_PROXY" not in env

    lb = browser_local.LocalBrowser(tmp_path, node=sys.executable, environ={})
    assert lb.headless is True
    worker = lb._worker("alice")
    args = worker.options["args"]
    assert "--disable-gpu" in args
    assert "--in-process-gpu" not in args
    assert "--no-proxy-server" in args


def test_windows_browser_omits_no_proxy_when_system_proxy_not_loopback(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    if os.name != "nt":
        monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    monkeypatch.setattr(browser_local, "_windows_has_loopback_system_proxy", lambda: False)

    lb = browser_local.LocalBrowser(tmp_path, node=sys.executable, environ={})
    worker = lb._worker("alice")
    assert "--no-proxy-server" not in worker.options["args"]


def test_local_browser_status_exposes_last_error(tmp_path):
    lb = browser_local.LocalBrowser(tmp_path, node=sys.executable, environ={})
    worker = BrowserWorker(node=sys.executable, state_dir=tmp_path, env={})
    worker.state = {
        "available": True,
        "started": True,
        "control": "agent",
        "tabs": [{"id": "tab-1", "url": "about:blank", "title": "", "active": True}],
        "active_tab": "tab-1",
        "last_error": "page.goto: Timeout 30000ms exceeded.",
    }
    class _Alive:
        returncode = None
    worker._process = _Alive()
    lb._workers["alice"] = worker
    monkeypatch_avail = lb.available
    lb.available = lambda: True
    try:
        st = lb.status("alice")
        assert st["started"] is True
        assert st["last_error"] == "page.goto: Timeout 30000ms exceeded."
    finally:
        lb.available = monkeypatch_avail


def test_builtin_skills_warn_local_mode_not_to_call_pulla_netcheck():
    runtime_ops = (REPO_ROOT / "src/pulla/skills/builtin/runtime-ops/SKILL.md").read_text(encoding="utf-8")
    browser_skill = (REPO_ROOT / "src/pulla/skills/builtin/browser/SKILL.md").read_text(encoding="utf-8")
    assert "本地模式" in runtime_ops and "切勿" in runtime_ops
    assert "本地模式" in browser_skill and "切勿调用" in browser_skill
