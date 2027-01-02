"""Native-process checks. No model key, Internet, Docker or WSL needed."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from pulla import network
from pulla.accounts.file_access import FileAccess
from pulla.accounts.paths import account_session_dir
from pulla.container import egress, windows_sandbox
from pulla.container.env import AccountEnv, EnvError
from pulla.container.local_sandbox import cli_wrapper, run_shell, tool_env
from pulla.container.software import software_paths
from pulla.sdkhost.sandbox import SandboxRoots, decide_tool


def _access(root, user="alice", session="now"):
    ws = account_session_dir(root, user, session, create=True)
    return FileAccess(root, user, session, ws)


def test_profile_scoped_to_account_and_role(tmp_path):
    def identity(access, *extra):
        return windows_sandbox.policy([*access.mounts.values(), *extra], [], True)["name"]

    alice = _access(tmp_path)
    assert identity(alice) == identity(_access(tmp_path, session="earlier"))
    assert identity(alice) != identity(_access(tmp_path, "bob"))
    assert identity(alice) != identity(alice, tmp_path / "browser")
    assert identity(alice) != identity(alice, tmp_path / "sdk-config")
    for key in ["SystemRoot", "ComSpec", "LOCALAPPDATA", "USERPROFILE", "MSYSTEM"]:
        with pytest.raises(EnvError):
            AccountEnv(tmp_path).put("alice", key, "untrusted")


def test_windows_private_network_is_scoped_to_the_browser_and_shell(tmp_path, monkeypatch):
    from pulla.browser.local import LocalBrowser
    from pulla.container import local_sandbox

    account = _access(tmp_path)
    worker = LocalBrowser(tmp_path, node=sys.executable, environ={})._worker("alice")
    # Exercise the real launch paths up to the Windows API on every CI platform.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(local_sandbox, "validate_local_sandbox", lambda: None)
    monkeypatch.setattr(local_sandbox, "_shell_environment", lambda access: ({}, []))
    monkeypatch.setattr(local_sandbox, "_execute_shell", lambda cmd, *args: cmd)
    monkeypatch.setattr(windows_sandbox, "command", lambda argv, spec: spec)
    monkeypatch.setattr(windows_sandbox, "job_command", lambda argv: [sys.executable, "--job-only", *argv])
    shell = run_shell(account, {"command": "curl https://erp.internal"})
    browser, resources = worker.launcher()
    resources.close()
    assert shell["network_sids"] == ["S-1-15-3-1", "S-1-15-3-3"]
    assert shell["rw"] == sorted(os.path.normcase(str(p)) for p in account.mounts.values())
    if sys.platform == "win32":
        # Windows browser uses Job Object process isolation plus Pulla's egress proxy
        # (Windows named AppContainers block Chromium Mojo named pipes).
        assert "--job-only" in browser
        assert worker.env.get("PULLA_ACCOUNT_PROXY", "").startswith("http://127.0.0.1:")
    else:
        assert shell["name"] != browser["name"]
        assert browser["network_sids"] == ["S-1-15-3-1", "S-1-15-3-3"]
    # The SDK and sealed MCP launchers keep their previous network capabilities.
    assert windows_sandbox.policy([tmp_path], [], True)["network_sids"] == ["S-1-15-3-1"]
    assert windows_sandbox.policy([tmp_path], [], False, allow_lan=True)["network_sids"] == []


def test_full_auto_never_asks_to_override_the_boundary(tmp_path):
    access = _access(tmp_path)
    sibling = _access(tmp_path, session="earlier")
    foreign = _access(tmp_path, "bob")

    def action(name, **args):
        return decide_tool(name, args, SandboxRoots(access.workspace), allow_fs=True, allow_bash=True,
                           permission_level="full_auto", file_access=access, tool_policy={name: "confirm"}).action

    assert action("Write", file_path=str(sibling.workspace / "result")) == "allow"
    assert action("Read", file_path=str(foreign.workspace / "report")) == "deny"
    assert action("Bash", command="python --version") == "allow"
    assert action("Bash", command="curl http://127.0.0.1:8780") == "deny"
    assert action("Bash", command="grep -n 'localhost' access.log") == "allow"
    assert action("Bash", command="echo 'http://127.0.0.1:8780' > notes.txt") == "allow"
    assert action("Bash", command="echo 'curl http://localhost:8780' >> notes.txt") == "allow"
    assert action("Bash", command="echo ok && curl --url=http://localhost:8780") == "deny"
    assert action("Bash", command="curl https://erp.internal/docs/localhost") == "allow"
    assert action("Bash", command="curl http://10.0.0.10") == "allow"


@pytest.mark.parametrize("host", ["localhost", "metadata.internal", "host.docker.internal", "127.0.0.1",
                                  "127.1", "0.0.0.0", "169.254.169.254", "168.63.129.16", "100.100.100.200",
                                  "198.18.0.1", "::1", "::ffff:127.0.0.1", "fd00:ec2::254", "fe80::1", "224.0.0.1"])
def test_proxy_denies_host_and_reserved_destinations(host):
    with pytest.raises(PermissionError):
        network.web_addresses(host, 443, allow_lan=True)


@pytest.mark.parametrize("name, address", [
    ("erp.internal", "10.2.3.4"), ("oa.local", "172.16.0.12"), ("wiki.lan", "192.168.0.11"),
    ("finance.corp", "fd00::1"), ("intranet", "::ffff:192.168.0.8"),
])
def test_browser_and_shell_allow_remote_lan_but_public_fetch_does_not(monkeypatch, name, address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    records = [(family, socket.SOCK_STREAM, 6, "", (address, 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: records)
    monkeypatch.setattr(network, "_on_this_host", lambda ip: False)
    for host in (name, address):
        assert network.web_addresses(host, 443, allow_lan=True) == records
        with pytest.raises(PermissionError):
            network.web_addresses(host, 443)


@pytest.mark.parametrize("blocked", ["127.0.0.1", "192.168.10.8"])
def test_proxy_rejects_mixed_dns_answers_and_pins_the_checked_address(monkeypatch, blocked):
    records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("192.168.10.9", blocked)]
    calls = []
    monkeypatch.setattr(network, "_on_this_host", lambda ip: str(ip) == "192.168.10.8")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: calls.append(a) or records)
    with pytest.raises(PermissionError):
        egress._connect("test.example", 443)
    records.pop()
    calls.clear()

    class FakeSocket:
        def settimeout(self, value):
            pass

        def connect(self, target):
            self.target = target

    monkeypatch.setattr(socket, "socket", lambda *a: FakeSocket())
    assert egress._connect("test.example", 443).target == ("192.168.10.9", 443)
    assert calls == [("test.example", 443)]


def test_host_path_is_not_a_blanket_grant(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    private = tmp_path / "documents"
    private.mkdir()
    (private / "node").touch()
    monkeypatch.setenv("PATH", str(private) + os.pathsep + os.environ.get("PATH", ""))
    env = tool_env(tmp_path / "account")
    roots = software_paths(env)
    assert str(private) not in env["PATH"] and private not in roots
    if os.name != "nt":
        node = tmp_path / ".nvm/versions/node/v22.0.0"
        (node / "bin").mkdir(parents=True)
        (node / "bin/node").touch()
        monkeypatch.setenv("PATH", str(node / "bin"))
        assert node in software_paths(env)
        assert str(node / "bin") in env["PATH"]


def test_native_shell_shares_only_the_current_account(tmp_path, monkeypatch):
    from pulla.container.local_env import package_dir

    own = _access(tmp_path)
    sibling = _access(tmp_path, session="earlier")
    other = _access(tmp_path, "bob")
    (sibling.workspace / "report").write_text("mine")
    (other.workspace / "report").write_text("theirs")
    (tmp_path / "host").write_text("host")
    packages = package_dir(tmp_path, "alice")
    packages.mkdir(parents=True)
    (packages / "private_example.py").write_text("answer = 42")
    monkeypatch.setenv("PRIVATE_SERVICE_SECRET", "private")
    with socket.create_server(("127.0.0.1", 0)) as listener:
        code = f"""
import os, pathlib, socket
import private_example
assert private_example.answer == 42
if os.name == "nt":
    import ctypes as c
    from ctypes import wintypes as w
    token, value, size = w.HANDLE(), w.DWORD(), w.DWORD()
    assert c.windll.advapi32.OpenProcessToken(w.HANDLE(-1), 8, c.byref(token))
    # TokenIsAppContainer, not just a process in a different working directory.
    assert c.windll.advapi32.GetTokenInformation(token, 29, c.byref(value), 4, c.byref(size))
    assert value.value == 1
    assert c.windll.kernel32.IsProcessInJob(w.HANDLE(-1), None, c.byref(value))
    assert value.value == 1
    # Check the inherited child token, including the absence of public server access.
    for name, expected in [("S-1-15-3-1", True), ("S-1-15-3-3", True), ("S-1-15-3-2", False)]:
        sid, enabled = c.c_void_p(), w.BOOL()
        assert c.windll.advapi32.ConvertStringSidToSidW(name, c.byref(sid))
        try:
            assert c.windll.kernel32.CheckTokenCapability(None, sid, c.byref(enabled))
            assert bool(enabled.value) == expected, name
        finally:
            c.windll.kernel32.LocalFree(sid)
assert not os.getenv('PRIVATE_SERVICE_SECRET')
assert pathlib.Path('../earlier/report').read_text() == 'mine'
for target in [{str(other.workspace / 'report')!r}, {str(tmp_path / 'host')!r}]:
    try:
        pathlib.Path(target).read_text()
    except OSError:
        continue
    raise AssertionError('foreign file read')
try:
    socket.create_connection({listener.getsockname()!r}, timeout=1)
except OSError:
    pass
else:
    raise AssertionError('host connection')
"""
        # Minimal Linux hosts need no Git install. Windows includes Git Bash.
        tool = "git" if os.name == "nt" or shutil.which("git") else "bash"
        result = run_shell(own, {"command": f"{tool} --version && python - <<'PY'\n{code}\nPY"})
        assert result["exit_code"] == 0, result
        assert tool in result["output"].lower()
        listener.settimeout(0.1)
        with pytest.raises(TimeoutError):
            listener.accept()
    check_import = "import importlib.util; assert importlib.util.find_spec('private_example') is None"
    other_result = run_shell(other, {"command": f'python -c "{check_import}"'})
    assert other_result["exit_code"] == 0, other_result


@pytest.mark.skipif(os.name == "nt", reason="Unix read-only mounts")
def test_startup_probe_detects_shared_software_containing_data(tmp_path, monkeypatch):
    from pulla.container import local_sandbox, software

    monkeypatch.setattr(software, "software_paths", lambda env: [tmp_path])
    assert local_sandbox._probe_failure.__wrapped__(tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="native Windows")
def test_windows_sdk_launcher_and_path_aliases(tmp_path):
    from pulla.sdkhost.cli import bundled_cli

    access = _access(tmp_path)
    assert access.resolve(r"..\now\report") == str(access.workspace / "report")
    for raw in [r"\\host\share", r"\\?\C:\temp", r"C:relative", "report:ads", "CON"]:
        with pytest.raises(ValueError):
            access.resolve(raw)
    config = tmp_path / "sdk-config"
    config.mkdir()
    env = tool_env(config)
    exe = cli_wrapper(access, config, bundled_cli(), env)
    # Windows launcher uses the signed base Python interpreter (never unsigned .exe shims
    # that Smart App Control blocks with WinError 4551), executing windows_sandbox.py.
    assert Path(exe) == Path(sys._base_executable)
    script = str(Path(windows_sandbox.__file__).resolve())
    output = subprocess.check_output([exe, "-I", "-S", script, "--version"], stdin=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, cwd=access.workspace, env=env, timeout=30)
    assert b"Claude Code" in output or output.strip()


def test_shell_cancellation_closes_descendants(tmp_path):
    from pulla.execution import CURRENT, ExecutionScope

    access = _access(tmp_path)
    scope = ExecutionScope()
    stopped = threading.Event()

    def execute():
        CURRENT.set(scope)
        run_shell(access, {"command": "(touch ready && sleep 2 && touch late) & wait"})
        stopped.set()

    thread = threading.Thread(target=execute, daemon=True)
    thread.start()
    deadline = time.monotonic() + 25
    while not (access.workspace / "ready").exists() and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.025)
    scope.cancel()
    assert (access.workspace / "ready").exists()
    assert stopped.wait(2), "shell did not stop"
    time.sleep(2.1)
    assert not (access.workspace / "late").exists()


def test_windows_installer_git_is_discoverable_without_login_path(tmp_path):
    from pulla.sdkhost.env import _detect_windows_git_bash
    git = tmp_path / 'tools/git/bin/bash.exe'
    git.parent.mkdir(parents=True)
    git.touch()
    cfg = {'PULLA_HOME': str(tmp_path), 'PROGRAMFILES': str(tmp_path / 'system'),
           'PROGRAMFILES(X86)': str(tmp_path / 'system32'), 'LOCALAPPDATA': str(tmp_path / 'local')}
    assert _detect_windows_git_bash(cfg) == str(git)


def test_windows_git_preparation_stages_verified_files_once(tmp_path, monkeypatch):
    from pulla.browser import install
    from pulla.container.software import ensure_windows_git
    from pulla.sdkhost import env

    home = tmp_path / "Account Home"
    target = home / "tools/git"
    monkeypatch.setattr(env, "_detect_windows_git_bash", lambda _: (target / "bin/bash.exe").is_file())
    downloads = []

    def download(url, archive, sha):
        assert not target.exists() and len(sha) == 64
        downloads.append(url)
        if len(downloads) == 1:
            raise OSError("mirror unavailable")
        archive.touch()

    def extract(cmd, **kwargs):
        assert Path(cmd[0]).is_file() and kwargs["check"]
        staging = Path(cmd[2].removeprefix("-o"))
        for name in ("bin/bash.exe", "usr/bin/msys-2.0.dll"):
            (staging / name).parent.mkdir(parents=True)
            (staging / name).touch()

    monkeypatch.setattr(install, "_download_with_sha256", download)
    monkeypatch.setattr(subprocess, "run", extract)
    ensure_windows_git(home, "cn")
    ensure_windows_git(home, "cn")
    assert len(downloads) == 2 and downloads[1].startswith("https://github.com/")
    assert list(target.parent.iterdir()) == [target]


def test_windows_git_rejects_unverified_archive(tmp_path, monkeypatch):
    from pulla.browser import install
    from pulla.container.software import ensure_windows_git
    from pulla.sdkhost import env

    def invalid(*args):
        raise install.BrowserInstallError("SHA256")

    monkeypatch.setattr(env, "_detect_windows_git_bash", lambda _: None)
    monkeypatch.setattr(install, "_download_with_sha256", invalid)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unverified archive executed"))
    with pytest.raises(install.BrowserInstallError, match="SHA256"):
        ensure_windows_git(tmp_path, "global")
    assert not list((tmp_path / "tools").iterdir())


def test_linux_prefers_system_bwrap_then_installed_binary(monkeypatch):
    import sys
    from types import SimpleNamespace
    from pulla.container.software import linux_bwrap

    monkeypatch.setitem(sys.modules, "bubblewrap_bin", SimpleNamespace(bwrap_path=lambda: "/portable/bwrap"))
    monkeypatch.setattr(os, "access", lambda *args: True)
    assert linux_bwrap() == "/usr/bin/bwrap"
    monkeypatch.setattr(os, "access", lambda *args: False)
    assert linux_bwrap() == "/portable/bwrap"


def test_windows_busybox_preparation_stages_verified_binary_once(tmp_path, monkeypatch):
    from pulla.browser import install
    from pulla.container import software

    home = tmp_path / "Account Home"
    monkeypatch.setattr(software, "detect_windows_busybox", lambda _=None: str(home / "tools/busybox/busybox.exe") if (home / "tools/busybox/busybox.exe").is_file() else None)
    downloads = []

    def download(url, dest, sha):
        assert len(sha) == 64
        downloads.append(url)
        dest.write_bytes(b"MZ")

    monkeypatch.setattr(install, "_download_with_sha256", download)
    first = software.ensure_windows_busybox(home)
    second = software.ensure_windows_busybox(home)
    assert first == second == (home / "tools/busybox/busybox.exe").resolve()
    assert len(downloads) == 1
    assert downloads[0].startswith("https://github.com/pulla-ai/pulla/releases/download/busybox-w32-FRP-6354/")


@pytest.mark.skipif(os.name != "nt", reason="native Windows sandbox")
def test_windows_sandbox_long_paths_and_metadata_ancestors(tmp_path):
    import win32security
    from pulla.container import local_sandbox

    base = tmp_path.resolve()
    work = base / "account" / "work"
    work.mkdir(parents=True)
    sentinel_dir = base / "outside_sentinel"
    sentinel_dir.mkdir()
    (sentinel_dir / "keep.txt").write_text("outside", encoding="utf-8")

    # Pre-create a file whose full path exceeds legacy MAX_PATH (260 chars).
    long_rel = "sdk/" + ("seg" * 22 + "/") * 3 + "logs"
    long_file = work / long_rel / ("f" * 60 + ".jsonl")
    from pulla.container.windows_sandbox import _extended
    ext_lf = Path(_extended(long_file))
    ext_lf.parent.mkdir(parents=True)
    ext_lf.write_text("LONG_OK_123", encoding="utf-8")
    assert len(str(long_file)) > 280

    # Forward-slash symlink (unresolvable on Windows) and junction pointing outside rw.
    symlink_ok = True
    try:
        os.symlink("../../missing_target", work / "fwd_link", target_is_directory=True)
    except OSError:
        symlink_ok = False
    subprocess.run(["cmd", "/c", "mklink", "/J", str(work / "junc"), str(sentinel_dir)], check=True,
                   capture_output=True)

    node_code = r"""
const fs = require('fs');
const out = {};
out.realpath = true;
try { fs.realpathSync(process.argv[1]); } catch (e) { out.realpath = e.code; }
out.longRead = fs.readFileSync(process.argv[2], 'utf8');
try { fs.readdirSync(process.argv[3]); out.listParent = 'LEAK'; } catch (e) { out.listParent = 'DENIED'; }
console.log(JSON.stringify(out));
"""
    # Run node from available distribution or skip when node not present
    from pulla.browser.local import find_node
    node = find_node(os.environ)
    if not node:
        pytest.skip("node runtime not available for AppContainer node check")
    node_path = Path(node).resolve()
    cmd = local_sandbox._sandbox_command([str(node_path), "-e", node_code, str(work), str(long_file), str(base)],
                                         writable=[work], read=[node_path], network=False, allow_lan=False)
    env = tool_env(base / "home")
    (base / "home").mkdir(exist_ok=True)
    out = subprocess.run(cmd, cwd=str(work), env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=40)
    assert out.returncode == 0, out.stderr
    import json as _json
    line = [l for l in out.stdout.splitlines() if l.strip().startswith("{")][-1]
    data = _json.loads(line)
    assert data["realpath"] is True
    assert data["longRead"] == "LONG_OK_123"
    assert data["listParent"] == "DENIED"

    # Junction target outside rw must not have received sandbox grants.
    sd = win32security.GetFileSecurity(str(sentinel_dir), win32security.DACL_SECURITY_INFORMATION)
    dacl = sd.GetSecurityDescriptorDacl()
    sids = [win32security.ConvertSidToStringSid(dacl.GetAce(i)[2]) for i in range(dacl.GetAceCount())]
    assert not any(s.startswith("S-1-15-2-") and s not in ("S-1-15-2-1", "S-1-15-2-2") for s in sids)

