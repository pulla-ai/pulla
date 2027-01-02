"""Tests for v0.2 lightweight local runtime mode (no Docker required)."""

from __future__ import annotations

from receipt_support import adopt
import io
import os
import zipfile

import pytest
from starlette.testclient import TestClient

from pulla.browser.local import _windows_chrome_candidates, default_browser
from pulla.browser.runtime import UnavailableBrowser
from pulla.container.docker import ContainerError, runtime_mode
from pulla.container.files import ContainerFileError, ContainerFiles
from pulla.container import local_env
from pulla.server.app import create_app
from pulla.server.operations import InstanceLock
from pulla.templates.access import Access
from pulla.work.errors import Conflict
from pulla.work.sealed_runner import SealedHandler


def _login_client(tmp_path, monkeypatch, *, environ=None):
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    monkeypatch.setenv("PULLA_ALLOW_INSECURE_HEADER_AUTH", "1")
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        environ=environ if environ is not None else {"PULLA_RUNTIME": "local"},
        include_issue_triage=False,
    )
    client = TestClient(app)
    client.headers.update({"X-Pulla-Actor": "admin"})
    return client, app


def test_runtime_mode_parsing():
    assert runtime_mode({}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "local"}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "native"}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "host"}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "docker"}) == "docker"
    assert runtime_mode({"PULLA_RUNTIME": "container"}) == "docker"
    assert runtime_mode({"PULLA_RUNTIME": "cloud"}) == "docker"
    with pytest.raises(ContainerError):
        runtime_mode({"PULLA_RUNTIME": "podman"})


def test_local_readyz_without_docker(tmp_path, monkeypatch):
    client, _ = _login_client(tmp_path, monkeypatch)
    resp = client.get("/readyz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["runtime"] == "local"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["sdk"] == "ok"
    assert "docker" not in body["checks"]
    assert body["checks"]["sandbox"] == "ok"


def test_preparing_git_is_temporary_for_an_existing_browser(tmp_path, monkeypatch):
    from pulla.browser import local
    from pulla.container import local_sandbox

    monkeypatch.setattr(local_sandbox, "_preparing", True)
    monkeypatch.setattr(local_sandbox, "_probe_failure", lambda _: "")
    monkeypatch.setattr(local, "probe", lambda _: dict(node="node", chrome="chrome", playwright="pw", missing=[]))
    browser = default_browser(tmp_path, environ={"PULLA_RUNTIME": "local"})
    assert local_sandbox.sandbox_status()[0] == "preparing"
    assert not browser.available() and "Git Bash" in browser.status()["reason"]
    monkeypatch.setattr(local_sandbox, "_preparing", False)
    assert browser.available()


def test_sandbox_failure_keeps_service_available_but_stops_execution(tmp_path, monkeypatch):
    from pulla.container import local_sandbox
    from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
    from pulla.sdkhost.runtime import SdkRuntime

    def unavailable():
        raise RuntimeError("账号沙箱不可用")

    monkeypatch.setattr(local_sandbox, "validate_local_sandbox", unavailable)
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    app = create_app(tmp_path, manage_runtime=True)
    with TestClient(app) as client:
        # 0.2.12's upgrade command waits for this exact HTTP response.
        response = client.get("/readyz")
        assert response.status_code == 200 and response.json()["status"] == "ok"
        assert response.json()["checks"]["sandbox"] == "unavailable"
        assert client.post("/api/auth/setup", json={"name": "first", "password": "local-test-password"}).status_code == 201
        assert client.get("/api/works").status_code == 200
        assert client.get("/api/ledger").status_code == 200
        info = client.get("/api/runtime/container").json()
        assert not info["enabled"] and info["local"]["state"] == "unavailable"
        assert "账号沙箱不可用" in info["enable_hint"]
        assert not client.get("/api/runtime/python").json()["available"]
        blocked = client.post("/api/runtime/python/install", json={"packages": ["pillow"]})
        assert blocked.status_code == 409 and "账号沙箱不可用" in blocked.json()["error"]
        assert client.get("/readyz?deep=1").status_code == 503

    from pulla.browser.local import LocalBrowser
    browser = LocalBrowser(tmp_path, node="node")
    assert not browser.available() and browser.status()["reason"] == "账号沙箱不可用"
    with pytest.raises(RuntimeError, match="账号沙箱不可用"):
        local_sandbox.sandbox_command(["test"], writable=[tmp_path])
    runtime = SdkRuntime(credential=ModelCredential(), client_factory=lambda *_: pytest.fail("started SDK"))
    events = []
    req = TurnRequest("session", "first", "hello", tmp_path, "chat", "", data_root=tmp_path,
                      permission_level="full_auto")
    result = runtime.run(req, TurnController(emit=events.append))
    assert result["error_code"] == "sandbox"
    assert [event.type for event in events] == ["error"]


def test_local_container_files_full_lifecycle(tmp_path):
    files = ContainerFiles(tmp_path, "alice", environ={"PULLA_RUNTIME": "local"})

    # 1. Root listing exposes standard virtual folders
    root_list = files.call("list", path="/pulla")
    names = {item["name"] for item in root_list["files"]}
    assert {"files", "sessions", "projects", "downloads", "home"} <= names

    # 2. Create dir and write file
    created_dir = files.call("mkdir", path="/pulla/files/reports")
    assert created_dir["path"] == "/pulla/files/reports" and created_dir["kind"] == "dir"

    payload = b"hello, pulla local!\nline 2\n"
    written = files.call(
        "write",
        path="/pulla/files/reports/note.txt",
        size=len(payload),
        upload_stream=io.BytesIO(payload),
    )
    assert written["path"] == "/pulla/files/reports/note.txt"
    assert written["size"] == len(payload)

    # Conflict keeps duplicate name
    kept = files.call(
        "write",
        path="/pulla/files/reports/note.txt",
        size=4,
        conflict="keep",
        upload_stream=io.BytesIO(b"dup!"),
    )
    assert kept["path"] == "/pulla/files/reports/note (2).txt"

    # 3. Preview & search
    prev = files.call("preview", path="/pulla/files/reports/note.txt")
    assert prev["text"] == payload.decode("utf-8")
    assert prev["path"] == "/pulla/files/reports/note.txt"

    searched = files.call("list", path="/pulla", query="note")
    assert any(item["path"] == "/pulla/files/reports/note.txt" for item in searched["files"])

    # 4. Download copies to a temp file so cleanup does NOT delete original!
    dl = files.call("download", path="/pulla/files/reports/note.txt")
    temp_file = dl["local_path"]
    assert temp_file.read_bytes() == payload
    temp_file.unlink()
    assert files.call("stat", path="/pulla/files/reports/note.txt")["size"] == len(payload)

    # 5. Zip download of directory
    zdl = files.call("download", path="/pulla/files/reports")
    try:
        assert zdl["mime"] == "application/zip"
        with zipfile.ZipFile(zdl["local_path"]) as zf:
            assert "reports/note.txt" in zf.namelist()
    finally:
        zdl["local_path"].unlink(missing_ok=True)

    # 6. Copy, move, trash, restore, purge
    copied = files.call("copy", source="/pulla/files/reports/note.txt", destination="/pulla/projects/note-copy.txt")
    assert copied["path"] == "/pulla/projects/note-copy.txt"

    moved = files.call("move", source="/pulla/projects/note-copy.txt", destination="/pulla/projects/note-moved.txt")
    assert moved["path"] == "/pulla/projects/note-moved.txt"

    trashed = files.call("trash", path="/pulla/projects/note-moved.txt")
    assert any(item["id"] == trashed["id"] for item in files.call("trash_list")["items"])

    restored = files.call("restore", id=trashed["id"])
    assert restored["path"] == "/pulla/projects/note-moved.txt"

    trashed_again = files.call("trash", path="/pulla/projects/note-moved.txt")
    assert files.call("purge", id=trashed_again["id"]) == {"ok": True}

    # 7. Path traversal outside /pulla is blocked
    with pytest.raises(ContainerFileError) as exc:
        files.call("list", path="/etc")
    assert exc.value.status == 403

    with pytest.raises(ContainerFileError) as exc:
        files.call("stat", path="/pulla/files/../../etc/passwd")
    assert exc.value.status == 403


def test_local_runtime_http_routes(tmp_path, monkeypatch):
    client, _ = _login_client(tmp_path, monkeypatch)

    st = client.get("/api/runtime/container")
    assert st.status_code == 200
    body = st.json()
    assert body["mode"] == "local"
    assert body["container"] is None
    assert body["local"]["mode"] == "local"
    assert body["local"]["python_version"]

    # Container start/sleep/restart cleanly returns 409 in local mode
    act = client.post("/api/runtime/container/restart")
    assert act.status_code == 409

    # Python package list works locally without Docker
    py = client.get("/api/runtime/python")
    assert py.status_code == 200
    py_body = py.json()
    assert py_body["mode"] == "local"
    assert py_body["running"] is True
    assert py_body["total_count"] > 0

    # Reset is rejected honestly in local mode
    reset = client.post("/api/runtime/python/reset")
    assert reset.status_code == 409

    # Account env vars still work
    put = client.put("/api/runtime/env/MY_LOCAL_KEY", json={"value": "secret-val"})
    assert put.status_code == 200
    assert any(item["name"] == "MY_LOCAL_KEY" for item in put.json()["env"])


def test_local_browser_graceful_degradation_and_windows_paths(tmp_path):
    # With empty PATH and fake Chrome path, default_browser degrades gracefully instead of raising
    b = default_browser(tmp_path, environ={"PULLA_RUNTIME": "local", "PATH": "", "PULLA_CHROME": str(tmp_path / "nope")})
    assert isinstance(b, UnavailableBrowser)
    assert b.available() is False

    win_cands = _windows_chrome_candidates({"PROGRAMFILES": r"C:\Program Files", "LOCALAPPDATA": r"C:\Users\u\AppData\Local"})
    assert any("chrome.exe" in p for p in win_cands)
    assert any("msedge.exe" in p for p in win_cands)


def test_python_isolated_runs_in_local_sandbox_with_rpc_and_opt_out(tmp_path, monkeypatch):
    import hashlib
    import hmac
    from pulla.work.sealed_runner import host_python_isolated_allowed

    monkeypatch.setenv("PULLA_RUNTIME", "local")
    monkeypatch.setenv("PULLA_HOME", str(tmp_path))
    monkeypatch.delenv("PULLA_ALLOW_HOST_PYTHON_ISOLATED", raising=False)
    monkeypatch.setenv("LEAKED_SECRET_TOKEN", "top-secret-should-not-leak")

    assert host_python_isolated_allowed() is True

    # 1-arg handler: runs on host Python with cleaned env (zero parent secrets).
    cap1 = SealedHandler(
        {
            "driver": "python_isolated",
            "kind": "capture",
            "source": (
                "import os\n"
                "def capture(payload):\n"
                "    return {'echo': payload['x'], 'secret_absent': 'LEAKED_SECRET_TOKEN' not in os.environ}\n"
            ),
        },
        environment="test",
        secrets=None,
        mcp=None,
    )
    res1 = cap1.python("capture", {"x": "你好"}, {})
    assert res1 == {"echo": "你好", "secret_absent": True}

    # 2-arg ctx handler: host RPC bridge provides slot_data & hmac_sha256 without exposing raw secret!
    cap2 = SealedHandler(
        {
            "driver": "python_isolated",
            "kind": "capture",
            "reads_slots": ["prev"],
            "source": (
                "import os\n"
                "def capture(payload, ctx):\n"
                "    prev = ctx.slot_data('prev')\n"
                "    sig = ctx.hmac_sha256('api_secret', 'msg')\n"
                "    return {'prev': prev, 'sig': sig, 'env_clean': 'api_secret' not in str(os.environ)}\n"
            ),
        },
        environment="test",
        secrets=None,
        mcp=None,
    )
    res2 = cap2.python(
        "capture",
        {"request": {}},
        {"api_secret": "s3cr3t"},
        doc={"scope": {}, "slots": {"prev": {"data": {"amount": 128}}}},
    )
    expected_sig = hmac.new(b"s3cr3t", b"msg", hashlib.sha256).hexdigest()
    assert res2 == {"prev": {"amount": 128}, "sig": expected_sig, "env_clean": True}

    # Heavy stderr logging in 2-arg RPC mode must not deadlock the pipe.
    cap_noisy = SealedHandler(
        {
            "driver": "python_isolated",
            "kind": "capture",
            "source": (
                "import sys\n"
                "def capture(payload, ctx):\n"
                "    sys.stderr.write('x' * 200000)\n"
                "    sys.stderr.flush()\n"
                "    return {'ok': True}\n"
            ),
        },
        environment="test",
        secrets=None,
        mcp=None,
    )
    assert cap_noisy.python("capture", {"request": {}}, {}) == {"ok": True}

    # Opt-out via config.json
    (tmp_path / "config.json").write_text('{"allow_host_python_isolated": false}\n', encoding="utf-8")
    assert host_python_isolated_allowed() is False
    with pytest.raises(Conflict, match="PULLA_ALLOW_HOST_PYTHON_ISOLATED=0"):
        cap1.python("capture", {"x": 1}, {})

    # Env var overrides config.json
    monkeypatch.setenv("PULLA_ALLOW_HOST_PYTHON_ISOLATED", "1")
    assert host_python_isolated_allowed() is True
    assert cap1.python("capture", {"x": 2}, {})["echo"] == 2

    # Env var = 0 disables host execution
    monkeypatch.setenv("PULLA_ALLOW_HOST_PYTHON_ISOLATED", "0")
    assert host_python_isolated_allowed() is False
    with pytest.raises(Conflict, match="Docker"):
        cap1.python("capture", {"x": 3}, {})


def test_instance_lock_roundtrip(tmp_path):
    lock = InstanceLock(tmp_path)
    try:
        with pytest.raises(RuntimeError):
            InstanceLock(tmp_path)
    finally:
        lock.close()
    lock2 = InstanceLock(tmp_path)
    lock2.close()


def test_local_env_validates_package_specs(tmp_path):
    with pytest.raises(ValueError):
        local_env.install_python_packages(tmp_path, ["--index-url=http://evil.invalid"], "alice")
    with pytest.raises(ValueError, match="缺少账号"):
        local_env.install_python_packages(tmp_path, ["httpx"], "")


@pytest.mark.parametrize("installer", ["uv", None])
def test_local_env_allows_a_different_version_in_the_account_only(tmp_path, monkeypatch, installer):
    root = local_env.package_dir(tmp_path, "alice")
    monkeypatch.setattr(local_env, "sandbox_status", lambda: ("ok", ""))
    monkeypatch.setattr(local_env.shutil, "which", lambda cmd: installer)

    from contextlib import nullcontext
    monkeypatch.setattr(local_env, "outlet", lambda env: nullcontext("proxy"))

    def sandbox(cmd, **policy):
        assert policy["writable"][0] == root and policy["outlet"] == "proxy"
        assert "--only-binary" not in cmd
        return ["sandbox", *cmd]

    monkeypatch.setattr(local_env, "sandbox_command", sandbox)

    def install(cmd, **kwargs):
        assert cmd[0] == "sandbox" and cmd[-3:] == ["--target", str(root), "httpx==0.1"]
        assert kwargs["env"]["HOME"] == kwargs["cwd"]
        info = root / "httpx-0.1.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Name: httpx\nVersion: 0.1\n")
        return local_env.subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(local_env.subprocess, "run", install)
    result = local_env.install_python_packages(tmp_path, ["httpx==0.1"], "alice")
    assert [p for p in result["packages"] if p["name"] == "httpx"] == [
        {"name": "httpx", "version": "0.1", "user": True}
    ]
    assert local_env.python_packages(tmp_path, "bob")["user_count"] == 0
    assert str(root) not in local_env.sys.path


def test_local_readyz_and_startup_require_bundled_cli(tmp_path, monkeypatch):
    import pulla.harness.factory as factory_mod
    from pulla.server.__main__ import main as server_main

    monkeypatch.setattr(factory_mod, "sdk_cli_available", lambda: False)
    client, _ = _login_client(tmp_path, monkeypatch)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["sdk_cli"] == "missing"

    with pytest.raises(SystemExit) as exc:
        server_main(["--runtime", "local", "--data", str(tmp_path)])
    assert "缺少 claude-agent-sdk 内置 CLI" in str(exc.value)


def test_sdkhost_env_preserves_git_bash_path_and_blocks_secrets():
    from pulla.sdkhost.env import curated_environ

    cleaned = curated_environ({
        "PATH": "/usr/bin",
        "CLAUDE_CODE_GIT_BASH_PATH": r"C:\Program Files\Git\bin\bash.exe",
        "ANTHROPIC_API_KEY": "sk-secret",
        "MY_SECRET_TOKEN": "hidden",
    })
    assert cleaned["CLAUDE_CODE_GIT_BASH_PATH"] == r"C:\Program Files\Git\bin\bash.exe"
    assert "ANTHROPIC_API_KEY" not in cleaned
    assert "MY_SECRET_TOKEN" not in cleaned


def test_find_playwright_discovers_pulla_home_browser(tmp_path):
    from pulla.browser.local import find_playwright, probe

    pw_dir = tmp_path / "browser" / "node_modules" / "playwright-core"
    pw_dir.mkdir(parents=True)
    (pw_dir / "package.json").write_text('{"name":"playwright-core","version":"1.65.1"}', encoding="utf-8")
    found = find_playwright({"PULLA_HOME": str(tmp_path)})
    assert found == str(pw_dir)

    missing_info = probe({"PULLA_HOME": str(tmp_path / "empty"), "PATH": "", "PULLA_CHROME": str(tmp_path / "nope")})
    assert any("pulla setup-browser" in item for item in missing_info["missing"])


def test_starter_packs_seed_two_5_step_templates(tmp_path, monkeypatch):
    monkeypatch.setenv("PULLA_RUNTIME", "local")
    monkeypatch.setenv("PULLA_ALLOW_INSECURE_HEADER_AUTH", "1")
    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        environ={"PULLA_RUNTIME": "local"},
        include_issue_triage=False,
        include_starter_packs=True,
    )
    client = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    catalogue = client.get("/api/work/templates").json()["templates"]
    kinds = {item["kind"]: item for item in catalogue}
    assert set(kinds) == {"finance_reconciliation", "contract_review"}
    for kind, item in kinds.items():
        assert len(item["lamps"]) == 5, kind
        assert item["route_count"] == 2
        assert item["lamps"][0]["kind"] == "capture"
        assert item["lamps"][-1]["kind"] == "action"
        assert any(l.get("confirm") for l in item["lamps"])
        assert any(l.get("optional") for l in item["lamps"])
        assert not item.get("connector_unverified")

    # End-to-end finance_reconciliation: capture -> delivery -> confirm -> action -> next period sees prior close!
    work = app.state.work
    opened = work.open(
        "admin",
        "finance_reconciliation",
        "2026-12 月结",
        {"period": "2026-12", "entity": "总部", "need_close_voucher": True, "goal": "post_close"},
        approved_goal="post_close",
    )
    oid = opened["order_id"]
    snap = adopt(work, "admin", work.capture("admin", "finance_reconciliation", oid, "source_snapshot"))
    assert snap["steps"][0]["state"] == "done"

    work.put(
        "admin",
        "finance_reconciliation",
        oid,
        "reconciliation",
        uploads={"reconciliation_diff.xlsx": b"d1", "diff_items.md": b"none"},
    )
    work.put(
        "admin",
        "finance_reconciliation",
        oid,
        "adjustments",
        uploads={"adjustment_entries.xlsx": b"adj1", "adjustment_notes.md": b"ok"},
    )
    work.put(
        "admin",
        "finance_reconciliation",
        oid,
        "close_report",
        uploads={"trial_balance.xlsx": b"tb1", "month_end_report.md": b"balanced"},
    )
    rev = work.read("admin", "finance_reconciliation", oid)["revision"]
    work.confirm("admin", "finance_reconciliation", oid, "close_report", rev)
    prep = work.prepare_action("admin", "finance_reconciliation", oid, "post_close", {"summary": "2026-12 试算平衡"})
    done = adopt(work, "admin", work.submit_action("admin", "finance_reconciliation", oid, "post_close", token=prep["token"], user_confirmed=True))
    assert done["goal_met"] is True

    # Next month's capture automatically picks up 2026-12 as previous closed baseline!
    next_open = work.open(
        "admin",
        "finance_reconciliation",
        "2027-01 月结",
        {"period": "2027-01", "entity": "总部", "need_close_voucher": True, "goal": "post_close"},
        approved_goal="post_close",
    )
    next_view = adopt(work, "admin", work.capture("admin", "finance_reconciliation", next_open["order_id"], "source_snapshot"))
    snap_data = next_view["steps"][0]["evidence"]
    assert "is_first_period" not in snap_data
    assert snap_data["previous_closes"][0]["period"] == "2026-12"


def test_sandboxed_sdist_build(tmp_path, monkeypatch):
    """A real offline PEP 517 build, without trusting the host's pip configuration."""
    import shutil
    import tarfile
    from pathlib import Path

    if not shutil.which("uv") or local_env.sandbox_status()[0] != "ok":
        pytest.skip("needs uv and a working native sandbox")
    hidden = tmp_path / "host-secret"
    hidden.write_text("host-only")
    source = tmp_path / "samplepulla-1.0"
    source.mkdir()
    (source / "pyproject.toml").write_text(
        '[build-system]\nrequires=[]\nbuild-backend="backend"\nbackend-path=["."]\n')
    (source / "backend.py").write_text(f"""
from pathlib import Path
import zipfile, os
def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    assert 'HOST_ONLY_PROBE' not in os.environ
    try:
        Path({str(hidden)!r}).read_bytes()
    except OSError:
        pass
    else:
        raise AssertionError('source build read private host data')
    name = 'samplepulla-1.0-py3-none-any.whl'
    with zipfile.ZipFile(Path(wheel_directory) / name, 'w') as z:
        z.writestr('samplepulla.py', 'sample = 123')
        info = 'samplepulla-1.0.dist-info/'
        z.writestr(info+'METADATA', 'Metadata-Version: 2.1\\nName: samplepulla\\nVersion: 1.0\\n')
        z.writestr(info+'WHEEL', 'Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n')
        z.writestr(info+'RECORD', 'samplepulla.py,,\\n')
    return name
""")
    monkeypatch.setenv("HOST_ONLY_PROBE", "not-a-build-input")
    env = local_env.tool_env

    def offline(work):
        with tarfile.open(Path(work) / "samplepulla-1.0.tar.gz", "w:gz") as archive:
            archive.add(source, arcname=source.name)
        return {**env(work), "UV_OFFLINE": "1", "UV_FIND_LINKS": work}

    monkeypatch.setattr(local_env, "tool_env", offline)
    local_env.install_python_packages(tmp_path, ["samplepulla==1.0"], "alice")
    assert (local_env.package_dir(tmp_path, "alice") / "samplepulla.py").is_file()
    assert not (local_env.package_dir(tmp_path, "bob") / "samplepulla.py").exists()
