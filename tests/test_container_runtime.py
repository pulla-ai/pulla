"""需求 12：单账号云电脑（DockerRuntime）。不依赖真实 Docker。"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from pulla.container.docker import ContainerError, ContainerManager, DockerConfig, runtime_mode, sync_transcript
from pulla.container.env import AccountEnv, EnvError
from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest


class FakeDocker:
    """Records docker CLI calls and simulates one daemon."""

    def __init__(self, *, up=True, image=True):
        self.calls: list[list[str]] = []
        self.up = up
        self.image = image
        self.containers: dict[str, str] = {}
        self.old_layouts: set[str] = set()
        self.binds = {}

    def __call__(self, cmd, capture_output=True, text=True, timeout=None):
        args = cmd[1:]
        if args[:1] == ["--context"]:
            args = args[2:]
        self.calls.append(args)

        def done(code=0, out="", err=""):
            return subprocess.CompletedProcess(cmd, code, out, err)

        if not self.up:
            return done(1, err="Cannot connect to the Docker daemon")
        verb = args[0]
        if verb == "version":
            return done(out="29.5.2\n")
        if verb == "image":
            return done(0 if self.image else 1, out="sha256:x")
        if verb == "container" and args[1] == "inspect":
            name = args[-1]
            if name not in self.containers:
                return done(1, err="No such container")
            fmt = ""
            if "--format" in args:
                fmt = args[args.index("--format") + 1]
            elif "-f" in args:
                fmt = args[args.index("-f") + 1]
            if ".HostConfig.Binds" in fmt:
                import json
                return done(out=json.dumps([] if name in self.old_layouts else self.binds[name]))
            return done(out=f"{self.containers[name]}|2026-11-30T06:00:00Z||4096|pulla-runner:latest|false\n")
        if verb == "rm":
            name = args[-1]
            self.containers.pop(name, None)
            return done()
        if verb == "rename":
            old, new = args[1:]
            self.containers[new] = self.containers.pop(old)
            if old in self.old_layouts:
                self.old_layouts.remove(old)
                self.old_layouts.add(new)
            return done()
        if verb == "run":
            name = args[args.index("--name") + 1]
            self.binds[name] = [args[i+1] for i, opt in enumerate(args) if opt == "-v"]
            self.containers[name] = "running"
            return done(out="cid\n")
        if verb in {"start", "restart"}:
            self.containers[args[-1]] = "running"
            return done()
        if verb == "stop":
            self.containers[args[-1]] = "exited"
            return done()
        if verb == "exec":
            return done()
        return done(1, err="unexpected")


def _manager(tmp_path, fake, idle=1800):
    config = DockerConfig(bin="/usr/bin/docker", context="test-context", idle_seconds=idle)
    return ContainerManager(tmp_path, config, runner=fake)


def _request(tmp_path, actor="alice", workspace=None, **kw):
    from pulla.accounts.paths import account_session_dir

    ws = workspace or account_session_dir(tmp_path, actor, "s1", create=True)
    return TurnRequest(
        session_id="s1", actor=actor, text="hi", workspace=Path(ws), profile="chat", system_prompt="",
        data_root=tmp_path, config_root=tmp_path / "sdk-config", **kw,
    )


def test_runtime_mode_supports_local_default_and_docker():
    assert runtime_mode({}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "local"}) == "local"
    assert runtime_mode({"PULLA_RUNTIME": "docker"}) == "docker"
    with pytest.raises(ContainerError):
        runtime_mode({"PULLA_RUNTIME": "invalid-mode"})


def test_factory_selects_sdk_or_docker_runtime(monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from pulla.harness.factory import build_runtime
    from pulla.sdkhost.docker_runtime import DockerRuntime
    from pulla.sdkhost.runtime import SdkRuntime

    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    monkeypatch.delenv("PULLA_RUNTIME", raising=False)
    local_rt = build_runtime(credential=cred)
    assert isinstance(local_rt, SdkRuntime)
    assert not isinstance(local_rt, DockerRuntime)
    monkeypatch.setenv("PULLA_RUNTIME", "docker")
    docker_rt = build_runtime(credential=cred)
    assert isinstance(docker_rt, DockerRuntime)


def test_account_env_values_are_write_only(tmp_path):
    store = AccountEnv(tmp_path)
    store.put("alice", "ERP_TOKEN", "s3cret-value")
    listed = store.names("alice")
    assert listed[0]["name"] == "ERP_TOKEN" and listed[0]["set"] is True
    assert "s3cret-value" not in str(listed)
    from pulla.accounts.paths import account_env_path

    path = account_env_path(tmp_path, "alice")
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.values("alice") == {"ERP_TOKEN": "s3cret-value"}
    assert store.values("bob") == {}
    for bad in ("PATH", "ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR", "1ABC", "A-B", "PULLA_X"):
        with pytest.raises(EnvError):
            store.put("alice", bad, "x")
    store.delete("alice", "ERP_TOKEN")
    assert store.names("alice") == []


def test_ensure_creates_one_container_per_account_with_same_path_mounts(tmp_path):
    fake = FakeDocker()
    mgr = _manager(tmp_path, fake)
    name = mgr.ensure("alice")
    assert name == mgr.container_name("alice") and name.startswith("pulla-")
    run = next(c for c in fake.calls if c[0] == "run")
    mounts = [run[i + 1] for i, a in enumerate(run) if a == "-v"]
    paths = mgr.paths("alice")
    assert f"{paths['sessions'].as_posix()}:/pulla/sessions" in mounts
    assert f"{paths['shared'].as_posix()}:/pulla/shared" in mounts
    assert f"{paths['browser'].as_posix()}:/var/lib/pulla-runtime/browser" in mounts
    assert "--shm-size" in run
    joined = " ".join(mounts)
    assert "/config" not in joined and "secrets" not in joined
    assert "harness.sqlite" not in joined
    # Second call reuses it, a different account gets its own container.
    mgr.ensure("alice")
    assert sum(1 for c in fake.calls if c[0] == "run") == 1
    assert mgr.container_name("王小明") != name
    mgr.ensure("王小明")
    assert sum(1 for c in fake.calls if c[0] == "run") == 2



def test_container_identity_and_actual_account_binds(tmp_path):
    fake = FakeDocker()
    mgr = _manager(tmp_path, fake)
    assert mgr.container_name("a" * 62 + "1") != mgr.container_name("a" * 62 + "2")
    assert mgr.container_name("bob-") != mgr.container_name("bob")
    alice, bob = mgr.ensure("alice"), mgr.ensure("bob")
    assert mgr._has_virtual_mounts("alice")
    fake.binds[alice] = list(fake.binds[bob])
    assert not mgr._has_virtual_mounts("alice")
    mgr.shutdown()


def test_directory_upgrade_preserves_old_layer_and_persistent_files(tmp_path):
    fake = FakeDocker()
    mgr = _manager(tmp_path, fake)
    name = mgr.container_name("alice")
    fake.containers[name] = "exited"
    fake.old_layouts.add(name)
    paths = mgr._prepare_dirs("alice")
    (paths["shared"] / "report.md").write_text("keep my file")
    (paths["home"] / "settings.txt").write_text("keep my settings")
    mgr.ensure("alice")
    backups = [key for key in fake.containers if "-layout-backup-" in key]
    assert len(backups) == 1 and fake.containers[backups[0]] == "exited"
    assert fake.containers[name] == "running"
    assert not any(c[0] == "rm" for c in fake.calls)
    assert (paths["shared"] / "report.md").read_text() == "keep my file"
    assert (paths["home"] / "settings.txt").read_text() == "keep my settings"
    run = next(c for c in fake.calls if c[0] == "run")
    assert f"{paths['shared'].as_posix()}:/pulla/files" in run
    assert f"{paths['drive'].as_posix()}:/pulla" in run
    mgr.shutdown()


def test_directory_upgrade_waits_for_active_turn_and_image(tmp_path):
    fake = FakeDocker()
    mgr = _manager(tmp_path, fake)
    name = mgr.container_name("alice")
    fake.containers[name] = "running"
    fake.old_layouts.add(name)
    mgr.begin("alice")
    with pytest.raises(ContainerError, match="任务运行"):
        mgr.ensure("alice")
    assert not any(c[0] == "stop" for c in fake.calls)
    mgr.end("alice")
    fake.image = False
    with pytest.raises(ContainerError, match="镜像"):
        mgr.ensure("alice")
    assert not any(c[0] == "stop" for c in fake.calls)
    mgr.shutdown()


def test_browser_hooks_are_staged_for_warm_containers(tmp_path):
    from pulla.container import layout
    mgr = _manager(tmp_path, FakeDocker())
    path = mgr._browser_worker("alice")
    assert path.startswith(layout.CLAUDE + "/pulla-browser-")
    staged = mgr.paths("alice")["claude"] / Path(path).parent.name
    assert (staged / "file_access.mjs").is_file()
    assert (staged / "worker.mjs").read_bytes() == (Path(__file__).parents[1] / "src/pulla/browser/worker/worker.mjs").read_bytes()
    assert mgr._browser_worker("alice") == path
    assert len(list(staged.parent.glob("pulla-browser-*"))) == 1
    mgr.shutdown()


def test_status_sleep_restart_and_idle_reaper(tmp_path):
    fake = FakeDocker()
    mgr = _manager(tmp_path, fake, idle=1)
    assert mgr.status("alice")["state"] == "missing"
    mgr.ensure("alice")
    status = mgr.status("alice")
    assert status["state"] == "running" and status["state_label"] == "运行中"
    assert status["disk"]["container_bytes"] == 4096
    assert mgr.sleep("alice")["state_label"] == "休眠"
    assert mgr.restart("alice")["state"] == "running"
    mgr.begin("alice")
    mgr._usage["alice"].last_used -= 10
    assert mgr.reap_idle() == []  # busy turn is never stopped
    mgr.end("alice")
    mgr._usage["alice"].last_used -= 10
    assert mgr.reap_idle() == ["alice"]
    assert mgr.status("alice")["state"] == "sleeping"


def test_docker_unavailable_is_reported_not_raised(tmp_path):
    mgr = _manager(tmp_path, FakeDocker(up=False))
    status = mgr.status("alice")
    assert status["state"] == "unavailable" and status["state_label"] == "不可用"


def test_exec_wrapper_holds_names_not_values(tmp_path):
    mgr = _manager(tmp_path, FakeDocker())
    env = {"ANTHROPIC_AUTH_TOKEN": "tok-should-not-be-on-disk", "ERP_TOKEN": "erp-val", "PATH": "/usr/local/bin"}
    script = mgr.exec_wrapper("alice", env).read_text()
    assert "tok-should-not-be-on-disk" not in script and "erp-val" not in script
    assert "-e ANTHROPIC_AUTH_TOKEN" in script and "-e ERP_TOKEN" in script
    assert "-e PATH" not in script
    assert 'exec -i -w "$WORK_DIR"' in script and "--context test-context" in script


def test_legacy_workspace_is_ineligible(tmp_path):
    mgr = _manager(tmp_path, FakeDocker())
    legacy = tmp_path / "sessions" / "s1"
    legacy.mkdir(parents=True)
    assert mgr.ineligible(_request(tmp_path, workspace=legacy))
    assert mgr.ineligible(_request(tmp_path)) is None


def test_docker_runtime_refuses_host_fallback_when_docker_is_down(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    from pulla.sdkhost.docker_runtime import DockerRuntime

    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    runtime = DockerRuntime(credential=cred, manager=_manager(tmp_path, FakeDocker(up=False)))
    seen = []
    result = runtime.run(_request(tmp_path), TurnController(emit=seen.append))
    assert result["status"] == "error" and result["error_code"] == "container"
    assert result["runtime"] == "docker"
    assert any(e.type == "error" and e.data.get("code") == "container" for e in seen)


def test_docker_runtime_moves_cli_into_container(tmp_path, monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from pulla.sdkhost.docker_runtime import DockerRuntime

    AccountEnv(tmp_path).put("alice", "ERP_TOKEN", "erp-val")
    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m", auth="auth_token")
    mgr = _manager(tmp_path, FakeDocker())
    runtime = DockerRuntime(credential=cred, manager=mgr)
    request = _request(tmp_path)
    runtime._plans[request.session_id] = {"actor": "alice", "manager": mgr, "container": "x", "run_id": "12345678-1234-1234-1234-123456789abc"}
    options = runtime._build_options(request, credential=cred, mcp_servers={}, hooks={}, can_use_tool=None)
    assert str(options.cli_path).endswith(".sh")
    assert options.env["CLAUDE_CONFIG_DIR"] == "/var/lib/pulla-runtime/claude"
    assert options.env["ERP_TOKEN"] == "erp-val"
    assert options.cwd == str(request.workspace.resolve())


def test_local_runtime_keeps_account_secrets_out_of_cli(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    from pulla.sdkhost.runtime import SdkRuntime

    AccountEnv(tmp_path).put("alice", "ERP_TOKEN", "erp-val")
    cred = ModelCredential(api_key="k", base_url="https://example.invalid", model="m")
    options = SdkRuntime(credential=cred)._build_options(_request(tmp_path), credential=cred, mcp_servers={}, hooks={}, can_use_tool=None)
    assert "ERP_TOKEN" not in options.env
    assert "claude-exec" not in str(options.cli_path or "")


def test_transcript_sync_newer_wins(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    sid = "3e785636-69fe-46b0-a78a-0c50b40d697c"
    f = src / "projects" / "-x-y" / f"{sid}.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("{}\n")
    assert sync_transcript(src, dst, sid) is True
    assert (dst / "projects" / "-x-y" / f"{sid}.jsonl").read_text() == "{}\n"
    assert sync_transcript(src, dst, sid) is False
    assert sync_transcript(src, dst, "../etc") is False


def test_container_api_never_returns_env_values(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    import pulla.container.docker as docker_mod
    from pulla.server.app import create_app
    from pulla.templates.access import Access

    app = create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={"PULLA_RUNTIME": "docker"},
    )
    data_dir = app.state.harness.data_dir
    monkeypatch.setitem(docker_mod._MANAGERS, str(Path(data_dir).resolve()), _manager(Path(data_dir).resolve(), FakeDocker()))
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    status = alice.get("/api/runtime/container").json()
    assert status["mode"] == "docker" and status["enabled"] is True and status["container"]["state"] == "missing"
    put = alice.put("/api/runtime/env/ERP_TOKEN", json={"value": "erp-secret-123"})
    assert put.status_code == 200 and "erp-secret-123" not in put.text
    assert "erp-secret-123" not in alice.get("/api/runtime/container").text
    assert "erp-secret-123" not in alice.get("/api/runtime/env").text
    assert alice.put("/api/runtime/env/PATH", json={"value": "x"}).status_code == 400
    assert alice.post("/api/runtime/container/start").json()["container"]["state"] == "running"
    assert alice.post("/api/runtime/container/sleep").json()["container"]["state_label"] == "休眠"
    assert alice.post("/api/runtime/container/nope").status_code == 400
    assert alice.delete("/api/runtime/env/ERP_TOKEN").json()["env"] == []


def test_server_main_requires_docker_and_image_in_docker_mode(tmp_path, monkeypatch):
    import pulla.container.docker as docker_mod
    from pulla.server.__main__ import main

    monkeypatch.setenv("PULLA_RUNTIME", "docker")
    monkeypatch.setitem(docker_mod._MANAGERS, str(tmp_path.resolve()), _manager(tmp_path, FakeDocker(up=False)))
    with pytest.raises(SystemExit) as exc:
        main(["--data", str(tmp_path)])
    assert "Docker 不可用" in str(exc.value)

    monkeypatch.setitem(docker_mod._MANAGERS, str(tmp_path.resolve()), _manager(tmp_path, FakeDocker(up=True, image=False)))
    with pytest.raises(SystemExit) as exc:
        main(["--data", str(tmp_path)])
    assert "缺少云电脑容器镜像" in str(exc.value)

    monkeypatch.setenv("PULLA_RUNTIME", "unknown-mode")
    with pytest.raises(SystemExit) as exc:
        main(["--data", str(tmp_path)])
    assert "不支持的运行模式" in str(exc.value)


def test_entrypoint_and_restart_self_heal_stale_display_sockets(tmp_path):
    entrypoint = Path(__file__).resolve().parents[1] / "docker" / "runner" / "entrypoint.sh"
    script = entrypoint.read_text(encoding="utf-8")
    assert "pgrep -x Xvfb" in script and "xdpyinfo -display" in script
    assert "pgrep -x dbus-daemon" in script
    assert "if [ ! -S \"$x_socket\" ]" not in script

    fake = FakeDocker()
    mgr = _manager(tmp_path, fake)
    mgr.ensure("alice")
    mgr.sleep("alice")
    fake.calls.clear()
    mgr.ensure("alice")
    assert any(c[0] == "start" for c in fake.calls)
    assert any(c[0] == "exec" and "Xvfb :99" in " ".join(c) for c in fake.calls)
    fake.calls.clear()
    mgr.restart("alice")
    assert any(c[0] == "restart" for c in fake.calls)
    assert any(c[0] == "exec" and "Xvfb :99" in " ".join(c) for c in fake.calls)


def test_hardening_defaults_pids_limit_host_gateway_and_max_age(tmp_path):
    cfg = DockerConfig.from_env({
        "PULLA_DOCKER_PIDS_LIMIT": "128",
        "PULLA_DOCKER_MAX_AGE_SECONDS": "60",
        "PULLA_RUNNER_ALLOW_HOST_GATEWAY": "0",
    })
    assert cfg.pids_limit == 128 and cfg.max_age_seconds == 60 and cfg.allow_host_gateway is False
    fake = FakeDocker()
    cfg.bin = "/usr/bin/docker"
    mgr = ContainerManager(tmp_path, cfg, runner=fake)
    mgr.ensure("alice")
    run_cmd = next(c for c in fake.calls if c[0] == "run")
    assert "--pids-limit" in run_cmd and "128" in run_cmd
    assert "host.docker.internal:host-gateway" not in run_cmd
    mgr._usage["alice"].created_at -= 120
    assert mgr.reap_idle() == ["alice"]
