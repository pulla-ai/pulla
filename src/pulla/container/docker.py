"""One container per account (云电脑), managed from the host with the docker CLI.

Account directories are mounted under virtual /pulla paths. The runtime
translates session paths and transcript roots at this boundary.

    accounts/<actor>/sessions/            rw   session working directories
    accounts/<actor>/shared/              rw   account library
    accounts/<actor>/browser/             rw   account browser profile (when mounted)
    sdk-state/docker/<actor>/home/        rw   $HOME (pip/npm caches, dotfiles)
    sdk-state/docker/<actor>/claude/      rw   CLAUDE_CONFIG_DIR for this account

Not mounted: accounts/<actor>/config (env.json), secrets/, other accounts, harness.sqlite.

Configuration (environment of the API process):

    PULLA_DOCKER_CONTEXT=<ctx>      docker context (default: current Docker context)
    PULLA_DOCKER_IMAGE=<image>      default pulla-runner:latest (docker/runner/build.sh builds it)
    PULLA_DOCKER_IDLE_SECONDS=1800  stop (休眠) a container after this long without a turn; 0 = never
    PULLA_DOCKER_NETWORK=bridge     docker network for the container
    PULLA_DOCKER_MEMORY=2g / PULLA_DOCKER_CPUS=2

"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

LOGGER = logging.getLogger("pulla.container")

CLI_IN_CONTAINER = "/opt/pulla/bin/claude"
BROWSER_WORKER_IN_CONTAINER = "/opt/pulla/browser/worker.mjs"
PLAYWRIGHT_IN_CONTAINER = "/opt/pulla/browser/node_modules/playwright-core"
CONTAINER_SESSIONS_DIR = "/pulla/sessions"
CONTAINER_SHARED_DIR = "/pulla/shared"
CONTAINER_HOME_DIR = "/pulla/home"
CONTAINER_CLAUDE_DIR = "/var/lib/pulla-runtime/claude"
CONTAINER_BROWSER_DIR = "/var/lib/pulla-runtime/browser"
MANAGED_LABEL = "pulla.managed"
STATE_LABELS = {
    "running": "运行中",
    "sleeping": "休眠",
    "restarting": "重启中",
    "missing": "未创建",
    "unavailable": "不可用",
}
# Host-path or host-only variables that must not leak into the container.
_NO_FORWARD = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "TMPDIR", "TMP", "TEMP",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "ALL_PROXY", "all_proxy", "TERM",
}
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WIN_ABS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def _normalize_host_data_dir(raw: str | Path) -> str:
    """Validate and normalize PULLA_HOST_DATA_DIR for POSIX and Windows Docker hosts."""
    text = str(raw).strip()
    if _WIN_ABS_PATH.match(text):
        normalized = text.replace("\\", "/").rstrip("/")
        if len(normalized) == 2 and normalized[1] == ":":
            normalized += "/"
        return normalized
    path = Path(text)
    if not path.is_absolute():
        raise ContainerError("PULLA_HOST_DATA_DIR 需要宿主机绝对路径")
    return path.as_posix().rstrip("/") or "/"


def _join_host_path(host_root: str, relative: Path) -> str:
    rel = relative.as_posix().lstrip("/")
    if not rel:
        return host_root
    return f"{host_root.rstrip('/')}/{rel}"
_PKG_SPEC = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}"
    r"(?:\[[A-Za-z0-9,._-]{1,60}\])?"
    r"(?:(?:==|>=|<=|!=|~=|>|<)[A-Za-z0-9.*+!-]{1,40}(?:,(?:==|>=|<=|!=|~=|>|<)[A-Za-z0-9.*+!-]{1,40})*)?$"
)
MAX_PYTHON_INSTALL_SPECS = 15


def validate_python_specs(packages) -> list[str]:
    """Validate PEP-508-like package specs; reject flags, URLs, paths, and shell metacharacters."""
    if isinstance(packages, str):
        raw = [part for part in re.split(r"[\s,，]+", packages) if part.strip()]
    elif isinstance(packages, (list, tuple)):
        raw = [str(item or "").strip() for item in packages if str(item or "").strip()]
    else:
        raise ValueError("packages 必须是包名列表")
    if not raw:
        raise ValueError("请填写至少一个 Python 包名")
    if len(raw) > MAX_PYTHON_INSTALL_SPECS:
        raise ValueError(f"单次最多安装 {MAX_PYTHON_INSTALL_SPECS} 个包")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if item.startswith("-") or "://" in item or "/" in item or "\\" in item or not _PKG_SPEC.fullmatch(item):
            raise ValueError(f"包名或版本约束不合法：{item}")
        low = item.lower()
        if low not in seen:
            seen.add(low)
            cleaned.append(item)
    return cleaned


class ContainerError(RuntimeError):
    pass


def runtime_mode(environ=None) -> str:
    """Return active runtime mode: 'local' (default, no Docker) or 'docker' (container isolation)."""
    env = os.environ if environ is None else environ
    value = (env.get("PULLA_RUNTIME") or "").strip().lower()
    if not value or value in {"local", "native", "host"}:
        return "local"
    if value in {"docker", "container", "cloud"}:
        return "docker"
    raise ContainerError(f"不支持的运行模式 PULLA_RUNTIME={value}，请使用 local 或 docker")


def _docker_bin(environ) -> str | None:
    explicit = environ.get("PULLA_DOCKER_BIN")
    if explicit:
        return explicit
    found = shutil.which("docker")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/docker", "/usr/local/bin/docker", "/usr/bin/docker"):
        if Path(candidate).is_file():
            return candidate
    return None


@dataclass
class DockerConfig:
    bin: str | None
    context: str | None
    image: str = "pulla-runner:latest"
    idle_seconds: int = 1800
    max_age_seconds: int = 0
    pids_limit: int = 256
    allow_host_gateway: bool = False
    network: str = "bridge"
    memory: str = "2g"
    cpus: str = "2"
    shm_size: str = "512m"
    mount_browser: bool = True

    @classmethod
    def from_env(cls, environ=None) -> "DockerConfig":
        env = dict(os.environ if environ is None else environ)
        bin_path = _docker_bin(env)
        context = (env.get("PULLA_DOCKER_CONTEXT") or "").strip() or None
        try:
            idle = int(env.get("PULLA_DOCKER_IDLE_SECONDS") or 1800)
        except ValueError:
            idle = 1800
        try:
            max_age = int(env.get("PULLA_DOCKER_MAX_AGE_SECONDS") or 0)
        except ValueError:
            max_age = 0
        try:
            pids_limit = int(env.get("PULLA_DOCKER_PIDS_LIMIT") or 256)
        except ValueError:
            pids_limit = 256
        mount_browser = str(env.get("PULLA_DOCKER_MOUNT_BROWSER", "1")).strip().lower() not in {"0", "false", "off", "no"}
        allow_host_gateway = str(env.get("PULLA_RUNNER_ALLOW_HOST_GATEWAY", "0")).strip().lower() not in {"0", "false", "off", "no"}
        return cls(
            bin=bin_path,
            context=context,
            image=(env.get("PULLA_DOCKER_IMAGE") or "pulla-runner:latest").strip(),
            idle_seconds=max(0, idle),
            max_age_seconds=max(0, max_age),
            pids_limit=max(0, pids_limit),
            allow_host_gateway=allow_host_gateway,
            network=(env.get("PULLA_RUNNER_NETWORK") or env.get("PULLA_DOCKER_NETWORK") or "bridge").strip(),
            memory=(env.get("PULLA_DOCKER_MEMORY") or "2g").strip(),
            cpus=(env.get("PULLA_DOCKER_CPUS") or "2").strip(),
            shm_size=(env.get("PULLA_DOCKER_SHM_SIZE") or "512m").strip(),
            mount_browser=mount_browser,
        )


def rewrite_proxy_url(url: str) -> str:
    """Rewrite localhost proxy URLs so they resolve to the host from inside Docker."""
    text = (url or "").strip()
    if not text:
        return ""
    return re.sub(
        r"(?i)(^|[/@])(127\.0\.0\.1|localhost|\[::1\])(?=[/:]|$)",
        r"\1host.docker.internal",
        text,
    )


def _proxy_env_args(environ=None) -> list[str]:
    env = os.environ if environ is None else environ
    args: list[str] = []
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        raw = (env.get(key) or "").strip()
        if raw:
            args += ["-e", f"{key}={rewrite_proxy_url(raw)}"]
    no_proxy = (env.get("NO_PROXY") or env.get("no_proxy") or "").strip()
    if no_proxy:
        args += ["-e", f"NO_PROXY={no_proxy}", "-e", f"no_proxy={no_proxy}"]
    return args


def _paths(data_dir: Path, actor: str) -> dict[str, Path]:
    from pulla.accounts.paths import (
        account_browser_dir,
        account_root,
        account_sessions_dir,
        account_shared_dir,
        actor_dirname,
    )

    dirname = actor_dirname(actor)
    state = data_dir / "sdk-state" / "docker" / dirname
    return {
        "dirname": Path(dirname),
        "account": account_root(data_dir, actor),
        "sessions": account_sessions_dir(data_dir, actor),
        "shared": account_shared_dir(data_dir, actor),
        "browser": account_browser_dir(data_dir, actor),
        "projects": account_root(data_dir, actor) / "projects",
        "downloads": account_root(data_dir, actor) / "downloads",
        "trash": account_root(data_dir, actor) / ".trash",
        "drive": account_root(data_dir, actor) / "drive",
        "state": state,
        "home": state / "home",
        "claude": state / "claude",
        "bin": state / "bin",
    }


@dataclass
class _Usage:
    last_used: float = 0.0
    created_at: float = 0.0
    busy: int = 0


class ContainerManager:
    def __init__(self, data_dir, config: DockerConfig | None = None, *, runner=None):
        self.data_dir = Path(data_dir).resolve()
        host_dir = os.environ.get("PULLA_HOST_DATA_DIR")
        self.host_data_str = _normalize_host_data_dir(host_dir) if host_dir else self.data_dir.as_posix()
        self.host_data = Path(self.host_data_str)
        self.config = config or DockerConfig.from_env()
        self._run = runner or subprocess.run
        self._usage: dict[str, _Usage] = {}
        self._verified_mounts = set()
        self._reaper_stop = threading.Event()
        self._lock = threading.RLock()
        self._ensure_locks: dict[str, threading.Lock] = {}
        self._available: tuple[float, bool, str] | None = None
        self._reaper: threading.Thread | None = None
        self._activity_hooks: list = []
        self._data_tag = hashlib.sha256(self.host_data_str.encode()).hexdigest()[:6]

    def register_activity_hook(self, hook) -> None:
        with self._lock:
            if hook not in self._activity_hooks:
                self._activity_hooks.append(hook)

    def _externally_busy(self, actor: str) -> bool:
        with self._lock:
            hooks = list(self._activity_hooks)
        for hook in hooks:
            try:
                if hook(actor):
                    return True
            except Exception:
                continue
        return False

    # -- docker CLI ---------------------------------------------------------
    def _base(self) -> list[str]:
        if not self.config.bin:
            raise ContainerError("本机没有找到 docker 命令")
        cmd = [self.config.bin]
        if self.config.context:
            cmd += ["--context", self.config.context]
        return cmd

    def _docker(self, *args: str, timeout: float = 30, check: bool = True) -> subprocess.CompletedProcess:
        try:
            from pulla.execution import CURRENT, check_active, register_abort
            scope = CURRENT.get()
            if scope is None or self._run is not subprocess.run:
                result = self._run(self._base() + list(args), capture_output=True, text=True, timeout=timeout)
            else:
                check_active()
                process = subprocess.Popen(self._base() + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                register_abort(lambda: process.kill() if process.poll() is None else None)
                deadline = time.monotonic() + timeout
                try:
                    while True:
                        check_active()
                        try:
                            stdout, stderr = process.communicate(timeout=0.1)
                            break
                        except subprocess.TimeoutExpired:
                            if time.monotonic() >= deadline: raise
                    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()
        except subprocess.TimeoutExpired as exc:
            raise ContainerError(f"docker {args[0]} 超时") from exc
        except OSError as exc:
            raise ContainerError(f"无法运行 docker：{exc}") from exc
        if check and result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip().splitlines()
            raise ContainerError(message[-1][:300] if message else f"docker {args[0]} 失败")
        return result

    def available(self, *, refresh: bool = False) -> tuple[bool, str]:
        cached = self._available
        if cached and not refresh and time.monotonic() - cached[0] < 30:
            return cached[1], cached[2]
        try:
            out = self._docker("version", "--format", "{{.Server.Version}}", timeout=8)
            result = (True, out.stdout.strip())
        except ContainerError as exc:
            result = (False, str(exc))
        self._available = (time.monotonic(), *result)
        return result

    def image_present(self) -> bool:
        try:
            self._docker("image", "inspect", "--format", "{{.Id}}", self.config.image, timeout=10)
            return True
        except ContainerError:
            return False

    # -- naming -------------------------------------------------------------
    def container_name(self, actor: str) -> str:
        from pulla.accounts.paths import actor_dirname

        # Preserve account identity for long names and leading/trailing separators.
        slug = actor_dirname(actor)
        name = f"pulla-{self._data_tag}-{slug}"
        if len(name) > 63:
            return f"pulla-{self._data_tag}-_{hashlib.sha256(slug.encode()).hexdigest()[:32]}"
        return name

    def paths(self, actor: str) -> dict[str, Path]:
        return _paths(self.data_dir, actor)

    # -- eligibility --------------------------------------------------------
    def ineligible(self, request) -> str | None:
        """Why this turn cannot run in the account container (None = it can)."""
        try:
            from pulla.container.layout import work_mounts
            roots = work_mounts(self.data_dir, request.actor).values()
            workspace = Path(request.workspace).resolve()
        except (OSError, ValueError) as exc:
            return f"工作目录不可用：{exc}"
        if not any(workspace.is_relative_to(root) for root in roots):
            return "这个会话的工作目录还在旧布局里，迁到账号目录后才能进云电脑"
        return None

    # -- lifecycle ----------------------------------------------------------
    def inspect(self, actor: str) -> dict | None:
        name = self.container_name(actor)
        result = self._docker(
            "container", "inspect", "--size", "--format",
            "{{.State.Status}}|{{.State.StartedAt}}|{{.State.FinishedAt}}|{{.SizeRw}}|{{.Config.Image}}|{{.State.Restarting}}",
            name, timeout=15, check=False,
        )
        if result.returncode != 0:
            return None
        parts = (result.stdout.strip().split("|") + [""] * 6)[:6]
        status, started, finished, size_rw, image, restarting = parts
        try:
            size = int(size_rw)
        except ValueError:
            size = 0
        return {
            "name": name,
            "docker_status": status,
            "started_at": started,
            "finished_at": finished,
            "size_rw": size,
            "image": image,
            "restarting": restarting == "true",
        }

    def _lock_for(self, actor: str) -> threading.Lock:
        with self._lock:
            return self._ensure_locks.setdefault(actor, threading.Lock())

    def _prepare_dirs(self, actor: str) -> dict[str, Path]:
        from pulla.accounts.paths import ensure_account

        ensure_account(self.data_dir, actor)
        paths = self.paths(actor)
        for key in ("state", "home", "claude", "bin", "projects", "downloads", "trash", "drive", "browser"):
            if paths[key].resolve() != paths[key]:
                raise ContainerError("云电脑挂载目录不能是链接")
            paths[key].mkdir(parents=True, exist_ok=True)
            try:
                paths[key].chmod(0o700)
            except OSError:
                pass
        return paths

    def _account_binds(self, paths):
        from pulla.container import layout

        targets = {
            layout.ROOT: "drive", layout.SESSIONS: "sessions", CONTAINER_SHARED_DIR: "shared",
            layout.FILES: "shared", layout.PROJECTS: "projects", layout.DOWNLOADS: "downloads",
            layout.TRASH: "trash", CONTAINER_HOME_DIR: "home", CONTAINER_CLAUDE_DIR: "claude",
        }
        if self.config.mount_browser:
            targets[CONTAINER_BROWSER_DIR] = "browser"
        return [f"{_join_host_path(self.host_data_str, paths[key].relative_to(self.data_dir))}:{target}"
                for target, key in targets.items()]

    def _has_virtual_mounts(self, actor: str) -> bool:
        # Docker retains the requested bind paths here, including Desktop host paths.
        # Checking just the destinations would accept a different account's disk.
        import json

        result = self._docker(
            "container", "inspect", "--format", "{{json .HostConfig.Binds}}",
            self.container_name(actor), timeout=10,
        )
        try:
            binds = json.loads(result.stdout) or []
            return {entry.removesuffix(":rw") for entry in binds} == set(self._account_binds(self.paths(actor)))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ContainerError("无法核对云电脑挂载目录") from exc

    def ensure(self, actor: str) -> str:
        """Return the name of a running container for this account."""
        ok, detail = self.available()
        if not ok:
            raise ContainerError(f"Docker 不可用：{detail}")
        with self._lock_for(actor):
            info = self.inspect(actor)
            name = self.container_name(actor)
            if info is not None and not self._has_virtual_mounts(actor):
                with self._lock:
                    if self._usage.get(actor) and self._usage[actor].busy:
                        raise ContainerError('当前账号仍有任务运行，任务结束后再升级文件目录')
                if not self.image_present():
                    raise ContainerError(f'目录升级需要镜像 {self.config.image}，请运行 docker pull {self.config.image}')
                # Keep the old writable layer as a stopped, named backup. All
                # persistent mounts are reused without copying or deleting data.
                backup = name + "-layout-backup-" + str(time.time_ns())
                self._docker("stop", "-t", "5", name, timeout=15)
                self._docker("rename", name, backup)
                LOGGER.info("preserved old container as %s", backup)
                info = None
            if info is None:
                self._verified_mounts.discard(name)
                if not self.image_present():
                    raise ContainerError(f"还没有镜像 {self.config.image}，请运行 docker pull {self.config.image}")
                self._create(actor)
            elif info["docker_status"] != "running":
                self._docker("start", name, timeout=60)
                self.ensure_desktop(actor)
            if name not in self._verified_mounts:
                from uuid import uuid4
                marker = self._prepare_dirs(actor)["claude"] / (".mount-check-" + uuid4().hex)
                marker.write_text("pulla")
                try:
                    result = self._docker("exec", name, "test", "-f", f"{CONTAINER_CLAUDE_DIR}/{marker.name}", check=False)
                    if result.returncode:
                        raise ContainerError("容器无法读取数据目录，请把数据放在 Docker 已共享的目录内（macOS 默认用户目录）")
                    self._verified_mounts.add(name)
                finally:
                    marker.unlink(missing_ok=True)
            self._start_reaper()
            self.touch(actor)
            return name

    def _create(self, actor: str) -> None:
        paths = self._prepare_dirs(actor)
        name = self.container_name(actor)
        default_uid = getattr(os, "getuid", lambda: 1000)()
        default_gid = getattr(os, "getgid", lambda: 1000)()
        uid = int(os.environ.get("PULLA_RUNNER_UID", default_uid))
        gid = int(os.environ.get("PULLA_RUNNER_GID", default_gid))
        args = [
            "run", "-d", "--init",
            "--name", name,
            "--hostname", "pulla",
            "--label", f"{MANAGED_LABEL}=1",
            "--label", f"pulla.account={paths['dirname']}",
            "--label", f"pulla.data={self._data_tag}",
            "--user", f"{uid}:{gid}",
            "--network", self.config.network,
            "--memory", self.config.memory,
            "--cpus", self.config.cpus,
            "--shm-size", self.config.shm_size,
            *(["--pids-limit", str(self.config.pids_limit)] if self.config.pids_limit > 0 else []),
            *(["--add-host", "host.docker.internal:host-gateway"] if self.config.allow_host_gateway else []),
            "--security-opt", "no-new-privileges",
            "--cap-drop", "ALL",
            "-e", f"HOME={CONTAINER_HOME_DIR}",
            "-e", "LANG=C.UTF-8",
            "-e", "DISPLAY=:99",
            "-e", "TZ=Asia/Shanghai",
            "-e", "PULLA_IN_CONTAINER=1",
            *_proxy_env_args(),
            *(arg for bind in self._account_binds(paths) for arg in ("-v", bind)),
        ]
        args += [
            "-w", CONTAINER_SESSIONS_DIR,
            self.config.image,
            "sleep", "infinity",
        ]
        self._docker(*args, timeout=120)
        LOGGER.info("created account container %s", name)

    def has_browser_worker(self, actor: str) -> bool:
        """Check whether the running account container includes the built-in browser worker."""
        name = self.container_name(actor)
        result = self._docker(
            "exec", name, "test", "-f", BROWSER_WORKER_IN_CONTAINER,
            timeout=10, check=False,
        )
        return result.returncode == 0

    def ensure_desktop(self, actor: str) -> bool:
        """Ensure Xvfb :99 (1280x720x24), session D-Bus, Openbox, and x11vnc are alive.

        Self-heals containers woken via `docker start` whose stale /tmp/.X11-unix/X99
        or /tmp/pulla/bus sockets survived across container stop/start.
        """
        name = self.container_name(actor)
        script = (
            "set -e; export DISPLAY=:99; mkdir -p /tmp/pulla; "
            "if ! pgrep -x Xvfb >/dev/null 2>&1 || ! xdpyinfo -display :99 >/dev/null 2>&1; then "
            "  pkill -x Xvfb >/dev/null 2>&1 || true; "
            "  rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true; "
            "  nohup Xvfb :99 -screen 0 1280x720x24 -nolisten tcp >/tmp/pulla/xvfb.log 2>&1 </dev/null & "
            "  i=0; while ! xdpyinfo -display :99 >/dev/null 2>&1 && [ $i -lt 50 ]; do i=$((i+1)); sleep 0.1; done; "
            "fi; "
            "if ! pgrep -x dbus-daemon >/dev/null 2>&1 || [ ! -S /tmp/pulla/bus ]; then "
            "  rm -f /tmp/pulla/bus /tmp/pulla/dbus-session.address 2>/dev/null || true; "
            "  uid=$(id -u); gid=$(id -g); nss=''; "
            "  if ! getent passwd \"$uid\" >/dev/null 2>&1; then "
            "    nss=$(find /usr/lib -name libnss_wrapper.so 2>/dev/null | head -n 1 || true); "
            "    if [ -n \"$nss\" ]; then "
            "      grep -v '^pulla:' /etc/passwd > /tmp/pulla/passwd || true; "
            "      printf 'pulla:x:%s:%s:Pulla User:%s:/bin/sh\\n' \"$uid\" \"$gid\" \"$HOME\" >> /tmp/pulla/passwd; "
            "      grep -v '^pulla:' /etc/group > /tmp/pulla/group || true; "
            "      printf 'pulla:x:%s:pulla\\n' \"$gid\" >> /tmp/pulla/group; "
            "    fi; "
            "  fi; "
            "  if [ -n \"$nss\" ]; then "
            "    NSS_WRAPPER_PASSWD=/tmp/pulla/passwd NSS_WRAPPER_GROUP=/tmp/pulla/group LD_PRELOAD=\"$nss\" "
            "      dbus-daemon --session --fork --nopidfile --address=unix:path=/tmp/pulla/bus >/tmp/pulla/dbus.log 2>&1 && "
            "      echo 'unix:path=/tmp/pulla/bus' > /tmp/pulla/dbus-session.address || true; "
            "  else "
            "    dbus-daemon --session --fork --nopidfile --address=unix:path=/tmp/pulla/bus >/tmp/pulla/dbus.log 2>&1 && "
            "      echo 'unix:path=/tmp/pulla/bus' > /tmp/pulla/dbus-session.address || true; "
            "  fi; "
            "fi; "
            "if xdpyinfo -display :99 >/dev/null 2>&1 && ! pgrep -x openbox >/dev/null 2>&1; then "
            "  nohup openbox --config-file /opt/pulla/openbox/rc.xml >/tmp/pulla/openbox.log 2>&1 </dev/null & "
            "  i=0; while [ $i -lt 30 ]; do i=$((i+1)); xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id' && break; sleep 0.1; done; "
            "fi; "
            "if xdpyinfo -display :99 >/dev/null 2>&1 && ! pgrep -x x11vnc >/dev/null 2>&1 && command -v x11vnc >/dev/null 2>&1; then "
            "  x11vnc -display :99 -localhost -rfbport 5900 -nopw -forever -shared -noshm -quiet -bg -o /tmp/pulla/x11vnc.log >/dev/null 2>&1 || true; "
            "fi; "
            "xdpyinfo -display :99 >/dev/null 2>&1"
        )
        result = self._docker("exec", name, "sh", "-c", script, timeout=20, check=False)
        return result.returncode == 0

    def managed_command(self, actor: str, argv: list[str], env: dict | None = None):
        """Run registered executables in the account container with a control lease."""
        from pulla.container.control import ControlLease
        self.ensure(actor)
        paths = self._prepare_dirs(actor)
        supervisor = self._supervisor(paths)
        lease = ControlLease(paths["claude"])
        command = [*self._base(), "exec", "-i", "-e", f"CLAUDE_CONFIG_DIR={CONTAINER_CLAUDE_DIR}",
                   "-e", f"PULLA_RUN_ID={lease.id}"]
        for key in sorted(env or {}):
            if not _ENV_NAME.fullmatch(key):
                lease.close()
                raise ContainerError("无效的环境变量名")
            command += ["-e", key]  # values stay off argv
        command += [self.container_name(actor), "python3", supervisor, *argv]
        return command, lease

    def _supervisor(self, paths):
        source = Path(__file__).with_name("supervisor.py").read_bytes()
        name = f"pulla-supervisor-{hashlib.sha256(source).hexdigest()[:16]}.py"
        target = paths["claude"] / name
        # Immutable, content-addressed scripts avoid replacement visibility gaps
        # on shared mounts and cannot change underneath a running process.
        with self._lock:
            if not target.exists():
                target.write_bytes(source)
        return f"{CONTAINER_CLAUDE_DIR}/{name}"

    def managed_browser_command(self, actor: str):
        self.ensure(actor)
        if not self.ensure_desktop(actor):
            raise ContainerError("云电脑容器虚拟桌面（Xvfb :99）启动失败，请重启云电脑容器后重试")
        return self.managed_command(actor, ["node", self._browser_worker(actor)], {
            "DISPLAY": ":99", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/pulla/bus",
            "PULLA_PLAYWRIGHT_MODULE": PLAYWRIGHT_IN_CONTAINER,
        })

    def _browser_worker(self, actor):
        """Ship permission hooks with this gateway release, including warm containers."""
        import tempfile
        source = Path(__file__).parents[1] / 'browser' / 'worker'
        files = {p.name: p.read_bytes() for p in sorted(source.glob('*.mjs'))}
        digest = hashlib.sha256(b''.join(name.encode() + body for name, body in files.items())).hexdigest()[:16]
        name = 'pulla-browser-' + digest
        parent = self._prepare_dirs(actor)['claude']
        target = parent / name
        with self._lock:
            if not target.exists():
                temporary = Path(tempfile.mkdtemp(prefix='.browser-code-', dir=parent))
                try:
                    for filename, body in files.items():
                        (temporary / filename).write_bytes(body)
                    temporary.rename(target)
                finally:
                    if temporary.exists(): shutil.rmtree(temporary)
        return f'{CONTAINER_CLAUDE_DIR}/{name}/worker.mjs'

    def browser_exec_command(self, actor: str) -> list[str]:
        """Command to launch the JSON-RPC browser worker inside the account container."""
        return [
            *self._base(),
            "exec", "-i",
            "-e", "DISPLAY=:99",
            "-e", "DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/pulla/bus",
            "-e", f"PULLA_PLAYWRIGHT_MODULE={PLAYWRIGHT_IN_CONTAINER}",
            self.container_name(actor),
            "node", self._browser_worker(actor),
        ]

    def vnc_bridge_command(self, actor: str) -> list[str]:
        """Command bridging stdio directly to x11vnc (127.0.0.1:5900) inside the account container."""
        bridge = Path(__file__).with_name("vnc_bridge.py").read_text(encoding="utf-8")
        return [
            *self._base(),
            "exec", "-i",
            self.container_name(actor),
            "python3", "-u", "-c", bridge,
        ]

    def sleep(self, actor: str) -> dict:
        name = self.container_name(actor)
        if self.inspect(actor) is None:
            raise ContainerError("云电脑还没有创建")
        self._docker("stop", "-t", "5", name, timeout=40)
        return self.status(actor)

    def start(self, actor: str) -> dict:
        self.ensure(actor)
        return self.status(actor)

    def restart(self, actor: str) -> dict:
        name = self.container_name(actor)
        if self.inspect(actor) is None:
            self.ensure(actor)
        else:
            self._docker("restart", "-t", "5", name, timeout=60)
            self.ensure_desktop(actor)
            self.touch(actor)
        return self.status(actor)

    # -- python environment (per-account --user site-packages) --------------
    def python_packages(self, actor: str) -> dict:
        import json as _json

        ok, detail = self.available()
        if not ok:
            return {
                "mode": "docker",
                "available": False,
                "running": False,
                "reason": f"Docker 不可用：{detail}",
                "python_version": "",
                "packages": [],
                "user_count": 0,
                "total_count": 0,
            }
        info = self.inspect(actor)
        if info is None or info["docker_status"] != "running":
            return {
                "mode": "docker",
                "available": True,
                "running": False,
                "state": "missing" if info is None else "sleeping",
                "reason": "云电脑尚未启动，唤醒或安装依赖时会自动启动容器。",
                "python_version": "",
                "packages": [],
                "user_count": 0,
                "total_count": 0,
            }
        probe = (
            "import importlib.metadata as m, json, os, sys\n"
            "home_local = os.path.realpath(os.path.join(os.environ.get('HOME', ''), '.local'))\n"
            "seen = {}\n"
            "for d in m.distributions():\n"
            "    name = (d.metadata.get('Name') or getattr(d, 'name', '') or '').strip()\n"
            "    if not name:\n"
            "        continue\n"
            "    loc = os.path.realpath(str(getattr(d, '_path', '') or ''))\n"
            "    is_user = bool(home_local and (loc == home_local or loc.startswith(home_local + os.sep)))\n"
            "    key = name.lower()\n"
            "    prev = seen.get(key)\n"
            "    if prev is None or (is_user and not prev['user']):\n"
            "        seen[key] = {'name': name, 'version': str(d.version or ''), 'user': is_user}\n"
            "items = sorted(seen.values(), key=lambda x: (not x['user'], x['name'].lower()))\n"
            "print(json.dumps({'python_version': sys.version.split()[0], 'packages': items}))\n"
        )
        out = self._docker("exec", self.container_name(actor), "python3", "-c", probe, timeout=20)
        try:
            parsed = _json.loads(out.stdout.strip() or "{}")
        except ValueError as exc:
            raise ContainerError("无法解析容器 Python 环境信息") from exc
        packages = parsed.get("packages") or []
        user_count = sum(1 for item in packages if item.get("user"))
        return {
            "mode": "docker",
            "available": True,
            "running": True,
            "python_version": parsed.get("python_version") or "",
            "packages": packages,
            "user_count": user_count,
            "total_count": len(packages),
        }

    def install_python_packages(self, actor: str, packages) -> dict:
        specs = validate_python_specs(packages)
        name = self.ensure(actor)
        self._docker(
            "exec",
            name,
            "python3",
            "-m",
            "pip",
            "install",
            "--user",
            "--no-warn-script-location",
            *specs,
            timeout=300,
        )
        result = self.python_packages(actor)
        result["installed"] = specs
        return result

    def reset_python_packages(self, actor: str) -> dict:
        paths = self.paths(actor)
        local_dir = paths["home"] / ".local"
        if local_dir.is_dir():
            for sub in ("lib", "bin", "include", "share"):
                target = local_dir / sub
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
        result = self.python_packages(actor)
        result["reset"] = True
        return result

    # -- usage / idle -------------------------------------------------------
    def touch(self, actor: str) -> None:
        now = time.monotonic()
        with self._lock:
            usage = self._usage.setdefault(actor, _Usage())
            usage.last_used = now
            if not getattr(usage, "created_at", 0.0):
                usage.created_at = now

    def begin(self, actor: str) -> None:
        now = time.monotonic()
        with self._lock:
            usage = self._usage.setdefault(actor, _Usage())
            usage.busy += 1
            usage.last_used = now
            if not getattr(usage, "created_at", 0.0):
                usage.created_at = now

    def end(self, actor: str) -> None:
        now = time.monotonic()
        with self._lock:
            usage = self._usage.setdefault(actor, _Usage())
            usage.busy = max(0, usage.busy - 1)
            usage.last_used = now

    def reap_idle(self) -> list[str]:
        if self.config.idle_seconds <= 0 and self.config.max_age_seconds <= 0:
            return []
        stopped = []
        now = time.monotonic()
        with self._lock:
            expired = [
                a for a, u in self._usage.items()
                if u.busy == 0 and (
                    (self.config.idle_seconds > 0 and u.last_used and now - u.last_used > self.config.idle_seconds)
                    or (self.config.max_age_seconds > 0 and getattr(u, "created_at", 0.0) and now - u.created_at > self.config.max_age_seconds)
                )
            ]
        for actor in expired:
            with self._lock_for(actor):
                with self._lock:
                    latest = self._usage.get(actor)
                    now = time.monotonic()
                    idle_hit = bool(latest and self.config.idle_seconds > 0 and latest.last_used and now - latest.last_used > self.config.idle_seconds)
                    age_hit = bool(latest and self.config.max_age_seconds > 0 and getattr(latest, "created_at", 0.0) and now - latest.created_at > self.config.max_age_seconds)
                    if not latest or latest.busy or (not idle_hit and not age_hit):
                        continue
                if self._externally_busy(actor) and not age_hit:
                    self.touch(actor)
                    continue
                try:
                    info = self.inspect(actor)
                    if info and info["docker_status"] == "running":
                        self._docker("stop", "-t", "5", self.container_name(actor), timeout=40)
                        stopped.append(actor)
                except ContainerError:
                    LOGGER.info("idle stop failed", exc_info=True)
                with self._lock:
                    self._usage.pop(actor, None)
        return stopped

    def _start_reaper(self) -> None:
        if (self.config.idle_seconds <= 0 and self.config.max_age_seconds <= 0) or (self._reaper and self._reaper.is_alive()):
            return
        self._reaper_stop.clear()

        def loop():
            windows = [v for v in (self.config.idle_seconds, self.config.max_age_seconds) if v > 0]
            interval = min(60, max(5, min(windows) // 4))
            while not self._reaper_stop.wait(interval):
                try:
                    self.reap_idle()
                except Exception:  # pragma: no cover
                    LOGGER.info("reaper error", exc_info=True)

        self._reaper = threading.Thread(target=loop, name="pulla-container-reaper", daemon=True)
        self._reaper.start()

    # -- status -------------------------------------------------------------
    def status(self, actor: str, *, sessions=None) -> dict:
        from pulla.accounts.usage import disk_breakdown, with_container_bytes

        usage = disk_breakdown(self.data_dir, actor, sessions=sessions)
        out = {
            "name": self.container_name(actor),
            "image": self.config.image,
            "context": self.config.context or "(当前 docker context)",
            "idle_seconds": self.config.idle_seconds,
            "disk": usage,
        }
        ok, detail = self.available()
        out["docker_available"] = ok
        out["docker_version" if ok else "docker_error"] = detail
        container_bytes = 0
        if not ok:
            out["state"] = "unavailable"
        else:
            info = self.inspect(actor)
            if info is None:
                out["state"] = "missing"
                out["image_present"] = self.image_present()
            else:
                ds = info["docker_status"]
                out["state"] = "running" if ds == "running" else ("restarting" if ds == "restarting" or info["restarting"] else "sleeping")
                out["started_at"] = info["started_at"]
                container_bytes = int(info.get("size_rw") or 0)
                out["image_present"] = True
        out["disk"] = with_container_bytes(usage, container_bytes)
        out["state_label"] = STATE_LABELS.get(out["state"], out["state"])
        with self._lock:
            usage = self._usage.get(actor)
            out["busy"] = bool(usage and usage.busy)
        return out

    # -- exec wrapper -------------------------------------------------------
    def shutdown(self):
        self._reaper_stop.set()
        if self._reaper:
            self._reaper.join(timeout=1)
        with self._lock:
            for usage in self._usage.values():
                usage.busy = 0
                usage.last_used = time.monotonic()

    def validate_cli(self):
        from pulla.sdkhost.cli import bundled_version
        expected = bundled_version()
        result = self._docker("run", "--rm", "--network", "none", "--entrypoint", CLI_IN_CONTAINER,
                              self.config.image, "--version", timeout=30)
        actual = result.stdout.strip()
        if not expected or actual != expected:
            raise ContainerError(f"SDK 与镜像 CLI 版本不一致（宿主 {expected or '缺失'} / 镜像 {actual}），请拉取与服务版本匹配的 runner 镜像，或从当前源码重新构建")
        return actual

    def revoke_turns(self):
        for path in (self.data_dir / "sdk-state" / "docker").glob("*/claude/pulla-runs/*"):
            path.unlink(missing_ok=True)

    def exec_wrapper(self, actor: str, env: dict[str, str]) -> Path:
        """Write the CLI wrapper the SDK launches instead of the host binary.

        The script contains only variable *names*; `docker exec -e NAME` takes
        each value from the wrapper's own environment, so no secret reaches
        argv or disk.
        """
        paths = self._prepare_dirs(actor)
        names = sorted(n for n in env if _ENV_NAME.fullmatch(n) and n not in _NO_FORWARD)
        names = sorted(set(names) | {"CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"})
        fixed = " ".join(f"-e {n}" for n in names)
        supervisor = self._supervisor(paths)
        base = " ".join(shlex.quote(part) for part in self._base())
        from pulla.container.layout import work_mounts
        cases = []
        for target, host in work_mounts(self.data_dir, actor).items():
            quoted = shlex.quote(str(host))
            cases.append(f'  {quoted}|{quoted}/*) WORK_DIR="{target}${{PWD#{quoted}}}" ;;')
        script = f"""#!/bin/sh
# Generated by Pulla DockerRuntime. Holds variable names only, never values.
case "$PWD" in
{chr(10).join(cases)}
  *) echo "Invalid account working directory" >&2; exit 126 ;;
esac
exec {base} exec -i -w "$WORK_DIR" {fixed} {shlex.quote(self.container_name(actor))} python3 {supervisor} {CLI_IN_CONTAINER} "$@"
"""
        run_id = env.get("PULLA_RUN_ID", "default")
        if not re.fullmatch(r"[a-zA-Z0-9-]+", run_id):
            raise ContainerError("无效的执行标识")
        target = paths["bin"] / f"claude-exec-{run_id}.sh"
        tmp = target.with_name(f".claude-exec.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(script, encoding="utf-8")
        tmp.chmod(0o700)
        os.replace(tmp, target)
        return target


_MANAGERS: dict[str, ContainerManager] = {}
_MANAGERS_LOCK = threading.Lock()


def manager_for(data_dir) -> ContainerManager:
    key = str(Path(data_dir).resolve())
    with _MANAGERS_LOCK:
        if key not in _MANAGERS:
            _MANAGERS[key] = ContainerManager(key)
        return _MANAGERS[key]


def sync_transcript(src_cfg: Path, dst_cfg: Path, sdk_session_id: str | None) -> bool:
    """Copy one Claude transcript between config dirs when the source is newer."""
    if not sdk_session_id or not re.fullmatch(r"[A-Za-z0-9-]{8,80}", sdk_session_id):
        return False
    copied = False
    projects = Path(src_cfg) / "projects"
    if not projects.is_dir():
        return False
    for path in projects.glob(f"*/{sdk_session_id}.jsonl"):
        target = Path(dst_cfg) / "projects" / path.parent.name / path.name
        try:
            if path.resolve() != path or target.resolve() != target:
                continue
            if target.exists() and target.stat().st_mtime >= path.stat().st_mtime:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            copied = True
        except OSError:
            LOGGER.info("transcript sync failed", exc_info=True)
    return copied
