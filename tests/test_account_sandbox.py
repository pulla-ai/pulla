"""Native-process checks. External connectivity and Edge checks are opt-in."""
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


@pytest.mark.parametrize("docker", [False, True])
def test_referenced_account_paths_resolve_in_the_callers_mounts(tmp_path, docker):
    access = _access(tmp_path)
    reader = FileAccess(tmp_path, "alice", "now", access.workspace, docker=docker)
    other = _access(tmp_path, "bob")
    for root in ("/pulla/files", "/pulla/home"):
        filename = "same name.txt"
        path = access.mounts[root] / filename
        path.write_text(root)
        (other.mounts[root] / filename).write_text("other account")
        reference = f"{root}/{filename}"
        result = reader.native_input("Read", {"file_path": reference})
        assert result["file_path"] == (reference if docker else str(path))
        with pytest.raises(ValueError):
            reader.native_input("Read", {"file_path": str(other.mounts[root] / filename)})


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
    local = LocalBrowser(tmp_path, node=sys.executable, environ={})
    # Exercise the real launch paths up to the Windows API on every CI platform.
    monkeypatch.setattr(sys, "platform", "win32")
    if os.name != "nt":
        monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    worker = local._worker("alice")
    monkeypatch.setattr(local_sandbox, "validate_local_sandbox", lambda: None)
    env = {}
    monkeypatch.setattr(local_sandbox, "_shell_environment", lambda access: (env, []))
    monkeypatch.setattr(local_sandbox, "_execute_shell", lambda cmd, *args: cmd)
    monkeypatch.setattr(windows_sandbox, "command", lambda argv, spec: spec)
    shell = run_shell(account, {"command": "curl https://erp.internal"})
    browser, resources = worker.launcher()
    resources.close()
    assert shell["network_sids"] == ["S-1-15-3-1", "S-1-15-3-3"]
    assert shell["rw"] == sorted(os.path.normcase(str(p)) for p in account.mounts.values())
    assert not shell["browser"] and browser["browser"] and browser["network_sids"] == ["S-1-15-3-1", "S-1-15-3-3"]
    assert not any("PROXY" in k.upper() for k in env)
    assert shell["name"] != browser["name"]
    assert set(browser["rw"]) == {*shell["rw"], os.path.normcase(str(worker.state_dir))}
    assert "PULLA_CDP_PIPES" not in worker.env
    assert worker.env["NO_PROXY"] == "127.0.0.1,localhost,::1"
    assert worker.options["pipe"] is False
    assert "PULLA_ACCOUNT_PROXY" not in worker.env
    assert "--disable-gpu" in worker.options["args"]
    assert "--in-process-gpu" not in worker.options["args"]
    # The SDK and sealed MCP launchers keep their previous network capabilities.
    assert windows_sandbox.policy([tmp_path], [], True)["network_sids"] == ["S-1-15-3-1"]
    assert windows_sandbox.policy([tmp_path], [], False, allow_lan=True)["network_sids"] == []


def test_windows_proxy_scope(monkeypatch):
    import json

    monkeypatch.setattr(sys, "platform", "win32")
    env = {"https_proxy": "http://localhost:7897", "HTTP_PROXY": "127.0.0.1:7897",
           "All_Proxy": "http://[::1]:7897", "NO_PROXY": "erp.internal"}
    monkeypatch.setattr(windows_sandbox, "_prepare", lambda spec: None)
    windows_sandbox.sdk_wrapper("cli.exe", {}, env)
    _, _, allowed = json.loads(env["PULLA_WINDOWS_CLI"])
    assert {key for key in allowed if key.upper().endswith("_PROXY")} == {"NO_PROXY"}
    proxy = {"HTTPS_PROXY": "https://proxy.corp:8443"}
    windows_sandbox.sdk_wrapper("cli.exe", {}, proxy)
    assert "HTTPS_PROXY" in json.loads(proxy["PULLA_WINDOWS_CLI"])[2]
    install_env = {}
    with egress.outlet(install_env) as endpoint:
        assert endpoint is None and install_env == {}


def test_windows_browser_acl_uses_a_stable_account_sid(tmp_path, monkeypatch):
    ws = windows_sandbox
    grants = []
    profiles = []
    monkeypatch.setattr(ws, "_grant_once", lambda path, sid, mode, inode: grants.append((path, sid, mode)))
    monkeypatch.setattr(ws, "_profile_sid", lambda name: profiles.append(name) or f"pkg-{name}")
    monkeypatch.setattr(ws, "_allow_sandbox_devices", lambda: None)
    alice, bob, worker = (tmp_path / p for p in ("alice", "bob", "worker"))
    for path in (alice, bob, worker):
        path.mkdir()
    spec = ws.policy([alice], [worker], True, browser=True)
    sid = ws._prepare(spec)
    assert sid == f"pkg-{spec['name']}"
    other = ws.policy([bob], [worker], True, browser=True)
    assert other["name"] != spec["name"]
    assert profiles == [spec["name"]]
    assert grants == [(worker, sid, "RX"), (alice, sid, "M")]
    assert spec["network_sids"] == [ws._INTERNET_CLIENT]


@pytest.mark.parametrize("error", [0, 87, 5])
def test_windows_browser_token_keeps_account_restriction(monkeypatch, error):
    from unittest.mock import Mock

    ws = windows_sandbox
    kernel, adv = Mock(), Mock()
    account = ws._browser_sid("Pulla." + "1234abcd" * 4)
    identifiers = {1: "logon"}
    attempts = []

    def convert(name, dest):
        index = len(identifiers) + 1
        identifiers[index] = name
        dest._obj.value = index
        return True

    def restrict(source, flags, disable, disabled, delete, deleted, count, entries, token):
        assert flags == 1  # DISABLE_MAX_PRIVILEGE
        attempts.append([identifiers[entries[i].sid] for i in range(count)])
        return error == 0

    group = ws._LogonGroup(1, ws._Sid(1, 0))
    monkeypatch.setattr(ws, "_winapi", lambda: (kernel, None, adv))
    monkeypatch.setattr(ws, "_token_info", lambda api, token, kind: group if kind == 28 else ws._PTR())
    denied = PermissionError(13, "denied")
    denied.winerror = error
    monkeypatch.setattr(ws, "c", Mock(wraps=ws.c, get_last_error=lambda: error, WinError=lambda n: denied))
    adv.ConvertStringSidToSidW.side_effect = convert
    adv.CreateRestrictedToken.side_effect = restrict
    adv.SetEntriesInAclW.return_value = 0
    if not error:
        with ws._browser_token(account):
            entries = adv.SetEntriesInAclW.call_args.args[1]
            names = [identifiers[entries[i].trustee.name] for i in range(adv.SetEntriesInAclW.call_args.args[0])]
            assert names == ["logon", account, "S-1-5-12", "S-1-5-32-545"]
    else:
        with pytest.raises(OSError, match="CreateRestrictedToken"):
            with ws._browser_token(account):
                pytest.fail("a failed token must stop the launch")
    assert attempts == [["logon", account, "S-1-5-12", "S-1-5-32-545"]]


def test_windows_browser_checks_private_roots_with_child_token(tmp_path, monkeypatch):
    from unittest.mock import Mock

    ws = windows_sandbox
    adv, token = Mock(), object()
    monkeypatch.setattr(ws, "_winapi", lambda: (None, None, adv))
    roots = [tmp_path / "work", tmp_path / "work" / "nested"]
    with pytest.raises(PermissionError, match="私人目录"):
        ws._check_browser_roots(token, roots)
    adv.ImpersonateLoggedOnUser.assert_called_once_with(token)
    adv.RevertToSelf.assert_called_once_with()
    denied = Mock(side_effect=PermissionError)
    monkeypatch.setattr(ws, "os", Mock(scandir=denied))
    ws._check_browser_roots(token, roots)
    denied.assert_called_once_with(tmp_path)
    assert adv.RevertToSelf.call_count == 2


@pytest.mark.parametrize("persisted", [True, False])
def test_windows_cleanup_matches_only_account_allow_entries(monkeypatch, persisted):
    from contextlib import nullcontext
    from unittest.mock import Mock

    ws = windows_sandbox
    # Direct and inherited grants to this SID, a deny and an unrelated grant.
    entries = [ws._AllowedAce(type=t, flags=flags, sid_start=sid) for t, flags, sid in (
        (0, 0, 12), (1, 0, 12), (0, 0x10, 12), (0, 0x10, 13),
    )]
    acl = ws._Acl(count=len(entries))

    def get_ace(dacl, index, dest):
        dest._obj.value = ws.c.addressof(entries[index])
        return True

    # Simulate an inherited ACE reappearing when the OS writes back the ACL.
    saved = list(entries)

    def delete_ace(dacl, index):
        entries.pop(index)
        acl.count -= 1
        return True

    def store(path, flags, sd):
        if not persisted:
            entries[:] = saved
            acl.count = len(entries)
        return True

    def convert(name, dest):
        dest._obj.value = int(name)
        return True

    kernel, adv = Mock(), Mock()
    adv.ConvertStringSidToSidW.side_effect = convert
    adv.GetAce.side_effect = get_ace
    adv.EqualSid.side_effect = lambda ptr, sid: ws.c.c_uint32.from_address(ptr).value == sid.value
    adv.DeleteAce.side_effect = delete_ace
    adv.SetFileSecurityW.side_effect = store
    monkeypatch.setattr(ws, "_winapi", lambda: (kernel, None, adv))
    monkeypatch.setattr(ws, "_file_dacl", lambda _: nullcontext(ws._PTR(ws.c.addressof(acl))))
    if persisted:
        ws._apply_dacl_entry("root", "12", None, 0)
        assert entries == [saved[1], saved[3]]
    else:
        with pytest.raises(PermissionError, match="still present"):
            ws._apply_dacl_entry("root", "12", None, 0)
    assert [call.args[1] for call in adv.DeleteAce.call_args_list] == [2, 0]


def test_windows_prepare_only_modifies_declared_trees(tmp_path, monkeypatch):
    from types import SimpleNamespace

    ws = windows_sandbox
    work = tmp_path / "Users" / "employee" / "account" / "work"
    work.mkdir(parents=True)
    (work / "asset").write_text("read")
    runtime = tmp_path / "tools" / "node.exe"
    runtime.parent.mkdir()
    runtime.touch()
    updates = []
    monkeypatch.setattr(ws, "_extended", str)
    monkeypatch.setattr(ws, "_apply_dacl_entry", lambda path, sid, mask, flags: updates.append((Path(path), mask)))
    monkeypatch.setattr(ws, "_allow_sandbox_devices", lambda: None)
    monkeypatch.setattr(ws, "_profile_sid", lambda name: f"test-{name}")
    monkeypatch.setattr(ws, "os", SimpleNamespace(
        path=os.path, environ=os.environ, scandir=os.scandir,
        lstat=lambda p: SimpleNamespace(st_file_attributes=0x10 if Path(p).is_dir() else 0),
    ))
    for network, browser in ((False, False), (True, False), (True, True)):
        updates.clear()
        spec = ws.policy([work], [runtime], network, browser=browser)
        touched = None if network else []
        sid = ws._prepare(spec, touched)
        assert set(updates) == {(runtime, ws._MASK_RX), (work, ws._MASK_MODIFY), (work / "asset", ws._MASK_MODIFY)}
        if touched is not None:
            new = work / "new"
            new.touch()
            ws._revoke_temporary(touched, sid)
            revoked = [p for p, mask in updates if mask is None]
            assert set(revoked) == {work, runtime, work / "asset", new}
            assert revoked.index(work) < revoked.index(new)
            new.unlink()
    assert not (ws._MASK_MODIFY & 0xC0000)  # WRITE_DAC and WRITE_OWNER


def test_windows_revoke_reports_error_after_cleaning_remaining_roots(monkeypatch):
    from unittest.mock import Mock

    ws = windows_sandbox
    update = Mock(side_effect=[PermissionError("denied"), None])
    monkeypatch.setattr(ws, "_update_tree", update)
    with pytest.raises(OSError, match="denied"):
        ws._revoke_temporary(["root", "other"], "sid")
    update.assert_called_with("other", "sid", None)


def test_windows_sdk_transport_preserves_cli_options_and_permissions(monkeypatch):
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
    from pulla.sdkhost.sandbox_transport import WindowsSandboxCLITransport, make_windows_sandbox_client

    async def can_use_tool(*args):
        pytest.fail("assembling the command must not invoke a tool")

    env = {}
    monkeypatch.setattr(windows_sandbox, "_prepare", lambda spec: None)
    python = windows_sandbox.sdk_wrapper("claude.exe", {"name": "test"}, env)
    options = ClaudeAgentOptions(cli_path=python, env=env, can_use_tool=can_use_tool,
                                 model="probe", extra_args={"replay-user-messages": None})
    client = make_windows_sandbox_client(ClaudeSDKClient, options)
    transport = client._custom_transport
    assert isinstance(transport, WindowsSandboxCLITransport)
    cmd = transport._build_command()
    assert cmd[:4] == [sys._base_executable, "-I", "-S", windows_sandbox.__file__]
    assert cmd[cmd.index("--model") + 1] == "probe"
    assert cmd[cmd.index("--permission-prompt-tool") + 1] == "stdio"
    assert cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert "--replay-user-messages" in cmd
    assert transport._options.env[windows_sandbox._SDK_SPEC] == env[windows_sandbox._SDK_SPEC]
    assert options.can_use_tool is can_use_tool and options.permission_prompt_tool_name is None


def _ancestor_acls(path):
    import win32security

    flags = win32security.DACL_SECURITY_INFORMATION
    return {
        parent: win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
            win32security.GetFileSecurity(str(parent), flags), 1, flags
        )
        for parent in path.parents
    }


def test_windows_browser_descriptor_table_and_pipe_lifetime():
    from contextlib import ExitStack
    import struct

    # ucrt and libuv consume a packed count, per-fd flags and x64 HANDLEs.
    handles = [2**33 + n for n in range(8)]
    table = windows_sandbox._crt_stdio(handles)
    assert struct.unpack_from("<I", table)[0] == 8
    assert table[4:12] == bytes([9] * 7 + [65])
    assert struct.unpack_from("<8Q", table, 12) == tuple(handles)
    with ExitStack() as resources:
        chrome_in, chrome_out, node_in, node_out, null = windows_sandbox._cdp_fds(resources)
        os.write(node_out, b"command")
        assert os.read(chrome_in, 7) == b"command"
        os.write(chrome_out, b"event")
        assert os.read(node_in, 5) == b"event"
        assert os.read(null, 1) == b""
    for fd in (chrome_in, chrome_out, node_in, node_out, null):
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.skipif(os.name != "nt", reason="native Windows token and job")
def test_windows_browser_token_and_child_access(tmp_path):
    from pulla.container.local_sandbox import sandbox_command

    own = _access(tmp_path)
    other = _access(tmp_path, "bob").workspace / "report"
    other.write_text("theirs")
    host = tmp_path / "host"
    host.write_text("host")
    code = """
import ctypes as c, pathlib, subprocess, sys
from ctypes import wintypes as w
token, in_job = w.HANDLE(), w.BOOL()
assert c.windll.advapi32.OpenProcessToken(w.HANDLE(-1), 8, c.byref(token))
size = w.DWORD()
c.windll.advapi32.GetTokenInformation(token, 29, None, 0, c.byref(size))  # TokenIsAppContainer
buf = c.create_string_buffer(max(size.value, 4))
assert c.windll.advapi32.GetTokenInformation(token, 29, buf, len(buf), c.byref(size))
assert int.from_bytes(buf[:4], "little"), "browser child must run in an AppContainer"
assert c.windll.kernel32.IsProcessInJob(w.HANDLE(-1), None, c.byref(in_job)) and in_job.value
try:
    list(pathlib.Path(sys.argv[1]).parent.iterdir())
except PermissionError:
    pass
else:
    raise AssertionError('host directory is visible')
pathlib.Path('own').write_text('mine')
assert pathlib.Path('own').read_text() == 'mine'
for name in sys.argv[1:]:
    for mode in ('rb', 'ab'):
        try:
            open(name, mode).close()
        except PermissionError:
            continue
        raise AssertionError((name, mode))
if len(sys.argv) == 3:
    child = subprocess.check_output([sys.executable, '-I', '-S', __file__, *sys.argv[1:], sys.argv[1]])
    assert child.strip() == b'ok'
print('ok')
"""
    program = own.workspace / "probe.py"
    program.write_text(code)
    before = _ancestor_acls(host)
    command = sandbox_command([sys._base_executable, "-I", "-S", program, host, other],
                              writable=own.mounts.values(), network=True, browser=True)
    assert _ancestor_acls(host) == before
    # Same hidden launcher as the local account worker, even in a headless CI service.
    def launch():
        return subprocess.run(command, cwd=own.workspace, env=tool_env(own.workspace),
                              creationflags=subprocess.CREATE_NO_WINDOW,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=45)

    result = launch()
    assert result.returncode == 0, (hex(result.returncode & 0xffffffff), result.stderr)
    assert result.stdout.strip() == b"ok", result.stderr
    assert _ancestor_acls(host) == before

    # Exercise an early, silent native exit, independent of the Python exception path.
    program.write_text("import ctypes; ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32(0xC0000022))")
    failed = launch()
    assert failed.returncode == 0xC0000022, failed.stderr
    assert b"0xC0000022" in failed.stderr


@pytest.mark.skipif(os.name != "nt" or not os.getenv("PULLA_TEST_WINDOWS_BROWSER"), reason="native Edge")
def test_windows_edge_starts_through_account_worker(tmp_path):
    from pulla.browser.local import LocalBrowser, _windows_chrome_candidates

    edge = next(p for p in _windows_chrome_candidates(os.environ) if p.endswith("msedge.exe") and Path(p).is_file())
    browser = LocalBrowser(tmp_path, headless=True, environ={**os.environ, "PULLA_CHROME": edge})
    try:
        frame = browser.view("alice", "preview", {"start": True})
        assert frame.get("started"), frame.get("error")
        assert frame.get("data"), frame.get("error")
        # Windows AppContainer workers publish a loopback DevTools port inside the
        # account package; inherited-pipe CDP does not complete under Edge+AC.
        port_file = browser._worker("alice").state_dir / "profile" / "DevToolsActivePort"
        assert port_file.is_file()
        assert port_file.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip().isdigit()
    finally:
        browser.shutdown()


@pytest.mark.skipif(os.name != "nt" or not os.getenv("PULLA_TEST_WINDOWS_NETWORK_URL"),
                    reason="native Windows HTTPS + package download")
def test_windows_shell_and_package_download(tmp_path):
    from pulla.container.local_env import install_python_packages

    url = os.environ["PULLA_TEST_WINDOWS_NETWORK_URL"]
    script = f"import urllib.request; assert urllib.request.urlopen({url!r}, timeout=20).read(1)"
    result = run_shell(_access(tmp_path), {"command": f"python - <<'PY'\n{script}\nPY"})
    assert result["exit_code"] == 0, result
    packages = install_python_packages(tmp_path, ["idna==3.10"], "alice")["packages"]
    assert any(p["name"] == "idna" and p["version"] == "3.10" and p["user"] for p in packages)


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

    # A junction and an optional dangling symlink must never carry ACLs outside the tree.
    try:
        os.symlink("../../missing_target", work / "fwd_link", target_is_directory=True)
    except OSError:
        pass  # Creating symlinks requires Developer Mode on some hosts.
    subprocess.run(["cmd", "/c", "mklink", "/J", str(work / "junc"), str(sentinel_dir)], check=True,
                   capture_output=True)

    from pulla.browser.local import WORKER_DIR, find_node, worker_command
    node = find_node(os.environ)
    if not node:
        pytest.skip("node runtime not available for AppContainer node check")
    # Exercise the actual worker's path checks, including its module loader,
    # with the same permissions even when the test runner is elevated.
    shutil.copyfile(WORKER_DIR / "file_access.mjs", work / "file_access.mjs")
    probe = work / "probe.mjs"
    probe.write_text(r"""
import fs from 'node:fs'
import path from 'node:path'
import { fileAccess } from './file_access.mjs'
const [work, file, base] = process.argv.slice(2)
const scoped = fileAccess({ workspace: work }).fs
const out = {
  realpath: path.relative(work, scoped.realpathSync(work)) === '',
  longRead: scoped.readFileSync(file, 'utf8'),
}
const created = path.join(path.dirname(file), 'created')
fs.mkdirSync(created)
fs.writeFileSync(path.join(created, 'live.txt'), 'new')
try { fs.readdirSync(base); out.listParent = 'LEAK' }
catch (e) { out.listParent = e.code }
try { scoped.readFileSync('junc/keep.txt'); out.junction = 'LEAK' }
catch { out.junction = 'DENIED' }
console.log(JSON.stringify(out))
""", encoding="utf-8")

    before = _ancestor_acls(work)
    node_path = Path(node).resolve()
    cmd = local_sandbox._sandbox_command([*worker_command(str(node_path), probe), work, long_file, base],
                                         writable=[work], read=[node_path], network=False)
    env = tool_env(base / "home")
    (base / "home").mkdir(exist_ok=True)
    out = subprocess.run(cmd, cwd=str(work), env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=40)
    assert out.returncode == 0, out.stderr
    import json as _json
    line = [l for l in out.stdout.splitlines() if l.strip().startswith("{")][-1]
    data = _json.loads(line)
    assert data["realpath"] is True, data
    assert data["longRead"] == "LONG_OK_123"
    assert data["listParent"] in ("EPERM", "EACCES"), data
    assert data["junction"] == "DENIED"
    assert _ancestor_acls(work) == before

    # Neither the junction target nor the probe tree and its parents retain a per-package grant.
    created = ext_lf.parent / "created"
    assert (created / "live.txt").read_text() == "new"
    for path in (sentinel_dir, sentinel_dir / "keep.txt", base, work, ext_lf.parent, ext_lf,
                 created, created / "live.txt"):
        sd = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
        dacl = sd.GetSecurityDescriptorDacl()
        sids = [win32security.ConvertSidToStringSid(dacl.GetAce(i)[2]) for i in range(dacl.GetAceCount())]
        assert not any(s.startswith("S-1-15-2-") and s not in ("S-1-15-2-1", "S-1-15-2-2") for s in sids), path

