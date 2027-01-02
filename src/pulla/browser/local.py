"""Local-process browser runtime: one Chrome + worker per account.

``LocalBrowser`` implements the ``BrowserRuntime`` protocol from
``pulla.browser.runtime``. It owns a private asyncio loop on a daemon thread;
the synchronous ``call`` used by the turn handlers blocks until the worker
answers. The SDK host runs these tools in a worker thread, so a long page
action never freezes the turn loop.

Profile / login state: ``accounts/<actor>/browser`` (from
``pulla.accounts.account_browser_dir``), shared by every conversation of the
account. Downloads and screenshots: the calling conversation's folder.

Desktop launch configuration:
official desktop Chrome with a window (``headless: False``,
``--window-size=1280,720``), its own user-data-dir and CDP over inherited pipes.
Windows retains ``--enable-automation`` for Edge startup. Headless mode is
available via ``PULLA_BROWSER_HEADLESS=1``.
The work pane shows frames of the same page and forwards input on takeover;
the person can also use the real Chrome window directly.
"""

from __future__ import annotations

import asyncio
import math
import os
import shutil
import sys
import threading
import time
from pathlib import Path


from pulla.execution import ToolFailure
from pulla.browser.runtime import BROWSER_ACTIONS, BROWSER_TOOLS, BrowserNotReady
from pulla.browser.session import WORKER, WORKER_DIR, BrowserRuntimeError, BrowserWorker

IDLE_CLOSE_S = 30 * 60
# Agent calls that only look at state: they never reclaim a human takeover.
PASSIVE_OPS = frozenset({"status", "tabs", "help", "downloads", "network", "console", "response"})


def _active_url(state) -> str:
    for tab in (state or {}).get("tabs") or []:
        if tab.get("active"):
            return tab.get("url") or ""
    return ""


def _windows_has_loopback_system_proxy() -> bool:
    """Return True when Windows WinINET has a loopback proxy enabled (unreachable inside AppContainer)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        from pulla.container.windows_sandbox import _local_proxy
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return False
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except (ImportError, OSError):
        return False
    raw = str(server or "").strip()
    if not raw:
        return False
    for entry in raw.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        val = entry.split("=", 1)[1].strip() if "=" in entry else entry
        if _local_proxy(val):
            return True
    return False
MAC_CHROME = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
LINUX_CHROME = ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome", "/opt/google/chrome/chrome")


def _windows_chrome_candidates(environ) -> tuple[str, ...]:
    program_files = environ.get("PROGRAMFILES", r"C:\Program Files")
    program_files_x86 = environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local_app_data = environ.get("LOCALAPPDATA", "")
    candidates = [
        rf"{program_files}\Google\Chrome\Application\chrome.exe",
        rf"{program_files_x86}\Google\Chrome\Application\chrome.exe",
        rf"{program_files}\Microsoft\Edge\Application\msedge.exe",
        rf"{program_files_x86}\Microsoft\Edge\Application\msedge.exe",
    ]
    if local_app_data:
        candidates.extend([
            rf"{local_app_data}\Google\Chrome\Application\chrome.exe",
            rf"{local_app_data}\Microsoft\Edge\Application\msedge.exe",
        ])
    return tuple(candidates)



def secure_login_snapshot(state_dir) -> None:
    """Keep storage.json (cookies / login state) owner-only, including older files."""
    path = Path(state_dir) / "storage.json"
    if path.is_file():
        try:
            path.chmod(0o600)
        except OSError:
            pass


def secure_existing_snapshots(data_dir) -> None:
    root = Path(data_dir) / "accounts"
    if not root.is_dir():
        return
    for path in root.glob("*/browser/storage.json"):
        secure_login_snapshot(path.parent)


def _browser_dir(data_dir: Path, actor: str) -> Path:
    try:
        from pulla.accounts import account_browser_dir
    except ImportError:  # Item 9 not present: same layout, plain fallback.
        import hashlib

        safe = actor if actor.isascii() and actor.replace("-", "").replace("_", "").isalnum() else hashlib.sha256(actor.encode()).hexdigest()[:16]
        path = Path(data_dir).resolve() / "accounts" / safe / "browser"
        path.mkdir(parents=True, exist_ok=True)
    else:
        path = account_browser_dir(data_dir, actor, create=True)
    secure_login_snapshot(path)
    return path


def worker_command(node, script):
    # On Windows Node's module loader otherwise lstats every ancestor of
    # the entry point and its dependencies. The worker resolves file links
    # separately using the native filesystem API before checking account scope.
    flags = ["--preserve-symlinks-main", "--preserve-symlinks"] if sys.platform == "win32" else []
    return [node, *flags, script]


def find_node(environ=None) -> str | None:
    from pulla.browser.install import browser_root, portable_node_path, read_state

    environ = os.environ if environ is None else environ
    configured = environ.get("PULLA_NODE")
    if configured:
        return configured if Path(configured).is_file() else None
    p_node = portable_node_path(browser_root(environ=environ))
    if p_node.is_file():
        return str(p_node)
    state_node = read_state(environ=environ).get("node_path")
    if state_node and Path(state_node).is_file():
        return str(state_node)
    return shutil.which("node", path=environ.get("PATH"))


def find_chrome(environ=None) -> str | None:
    from pulla.browser.install import browser_root, find_bundled_chromium, read_state

    environ = os.environ if environ is None else environ
    configured = environ.get("PULLA_CHROME")
    if configured:
        return configured if Path(configured).exists() else None
    candidates = _windows_chrome_candidates(environ) if os.name == "nt" else (*MAC_CHROME, *LINUX_CHROME)
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    for exe in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(exe, path=environ.get("PATH"))
        if found:
            return found
    state_chrome = read_state(environ=environ).get("chrome_path")
    if state_chrome and Path(state_chrome).is_file():
        return str(state_chrome)
    return find_bundled_chromium(browser_root(environ=environ) / "browsers")


def find_playwright(environ=None) -> str | None:
    from pulla.browser.install import read_state, usable_playwright

    environ = os.environ if environ is None else environ
    configured = environ.get("PULLA_PLAYWRIGHT_MODULE")
    if configured and Path(configured).exists() and (sys.platform != "win32" or usable_playwright(configured)):
        return configured
    pulla_home = Path(environ.get("PULLA_HOME") or (Path.home() / ".pulla")).expanduser()
    search_roots = (pulla_home / "browser" / "node_modules", WORKER_DIR / "node_modules")
    for root in search_roots:
        for name in ("playwright-core", "playwright"):
            path = root / name
            if usable_playwright(path):
                return str(path)
    state_pw = read_state(environ=environ).get("playwright_path")
    if state_pw and usable_playwright(state_pw):
        return str(state_pw)
    return None


def probe(environ=None) -> dict:
    """What the local host has. No process is started."""
    from pulla.browser.install import read_state

    environ = os.environ if environ is None else environ
    node = find_node(environ)
    playwright = find_playwright(environ)
    chrome = find_chrome(environ)
    missing = []
    if not node:
        missing.append("node（运行 pulla setup-browser 自动安装）")
    if not playwright:
        missing.append("playwright-core（运行 pulla setup-browser 自动安装）")
    if not chrome:
        missing.append("Google Chrome / Edge / 内置 Chromium（运行 pulla setup-browser 自动安装）")
    state = read_state(environ=environ)
    return {
        "node": node,
        "chrome": chrome,
        "playwright": playwright,
        "missing": missing,
        "node_version": state.get("node_version") or "",
        "playwright_version": state.get("playwright_version") or "",
        "chrome_source": state.get("chrome_source") or ("system" if chrome else ""),
    }


class _Loop:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="pulla-browser-loop", daemon=True)
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


def _timeout(value, default=120.0) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 1 <= value <= 900:
        raise ValueError("timeout_s 必须是 1 到 900 之间的秒数")
    return float(value)


class LocalBrowser:
    kind = "local"

    def __init__(self, data_dir, *, environ=None, headless: bool | None = None, worker: Path = WORKER, node: str | None = None):
        self.data_dir = Path(data_dir)
        self.environ = dict(os.environ if environ is None else environ)
        info = probe(self.environ)
        self.node = node or info["node"]
        self.chrome = info["chrome"]
        self.playwright = info["playwright"]
        self.missing = [] if node else info["missing"]
        if headless is None:
            raw_headless = self.environ.get("PULLA_BROWSER_HEADLESS")
            if raw_headless is not None and raw_headless.strip() != "":
                headless = raw_headless.strip().lower() in {"1", "true", "on"}
            elif sys.platform == "win32":
                # Windows local mode runs Edge inside an AppContainer with CREATE_NO_WINDOW;
                # headed mode cannot commit navigations there, while headless renders frames
                # cleanly for Pulla's built-in browser pane.
                headless = True
            elif sys.platform.startswith("linux") and not self.environ.get("DISPLAY") and not self.environ.get("WAYLAND_DISPLAY"):
                headless = True
            else:
                headless = False
        self.headless = headless
        self.worker = Path(worker)
        self._workers: dict[str, BrowserWorker] = {}
        self._agent_calls: dict[str, object] = {}
        self._agent_activity: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._actor_locks: dict[str, threading.Lock] = {}
        self._loop: _Loop | None = None
        self._reaper: threading.Timer | None = None
        secure_existing_snapshots(self.data_dir)

    def _actor_lock(self, actor: str) -> threading.Lock:
        with self._lock:
            return self._actor_locks.setdefault(actor, threading.Lock())

    # -- protocol ---------------------------------------------------------
    def available(self) -> bool:
        from pulla.container.local_sandbox import sandbox_status
        return not self.missing and sandbox_status()[0] == "ok"

    def status(self, actor: str | None = None) -> dict:
        base = {
            "available": self.available(),
            "runtime": "local",
            "tools": [item["name"] for item in BROWSER_TOOLS],
            "actions": list(BROWSER_ACTIONS),
            "headless": self.headless,
            "view": "frames",
        }
        if not base["available"]:
            if isinstance(self.missing, str):
                base["reason"] = self.missing
            elif self.missing:
                base["reason"] = "浏览器暂时不可用：缺少 " + "、".join(self.missing) + "。"
            else:
                from pulla.container.local_sandbox import sandbox_status
                base["reason"] = sandbox_status()[1]
            return base
        if actor:
            worker = self._workers.get(actor)
            state = dict(worker.state) if worker and worker.running else {"started": False, "tabs": [], "control": "agent"}
            state.pop("downloads", None)
            if worker is not None:
                base["runtime"] = getattr(worker, "runtime_kind", base["runtime"])
            base.update(
                started=bool(worker and worker.running and state.get("started")),
                control=state.get("control") or "agent",
                reason_for_human=state.get("reason") or "",
                tabs=state.get("tabs") or [],
                active_tab=state.get("active_tab"),
                busy=actor in self._agent_calls,
                activity=self._agent_activity.get(actor),
                last_error=state.get("last_error") or "",
            )
        return base

    def call(self, name: str, arguments: dict | None = None, *, actor: str | None = None, workspace=None):
        if not actor or workspace is None:
            raise BrowserNotReady("浏览器调用缺少账号或会话目录。")
        arguments = dict(arguments or {})
        if name == "Browser":
            op = arguments.get("action") or ""
            if op not in BROWSER_ACTIONS:
                return ToolFailure({"error": f"不支持的浏览器动作：{op}"})
            params = arguments.get("params") or {}
        elif name == "BrowserExecute":
            op, params = "execute", {"code": arguments.get("code") or ""}
        else:
            raise BrowserNotReady(f"未知浏览器工具：{name}")
        from pulla.container import layout
        if isinstance(self, DockerBrowser):
            policy = {"write": [layout.ROOT]}
        else:
            mounts = layout.work_mounts(self.data_dir, actor)
            # Resolve the shared-files alias before the generic /pulla drive.
            aliases = {layout.SHARED: mounts[layout.FILES], **mounts}
            policy = {"write": list(map(str, mounts.values())), "aliases": {k: str(v) for k, v in aliases.items()}}
        params = {**params, "_file_policy": policy}
        try:
            timeout = _timeout(arguments.get("timeout_s"))
        except ValueError as exc:
            return ToolFailure({"error": str(exc)})
        workspace = str(workspace)
        from pulla.execution import check_active, register_abort
        check_active()
        if op in PASSIVE_OPS:
            return self._dispatch(actor, op, params, workspace, timeout)
        owner = object()
        wait_deadline = time.monotonic() + min(15.0, max(1.0, timeout / 2))
        while True:
            check_active()
            with self._lock:
                if actor not in self._agent_calls:
                    self._agent_calls[actor] = owner
                    self._agent_activity[actor] = {"action": op, "started_at": time.time()}
                    break
                active_op = (self._agent_activity.get(actor) or {}).get("action") or "操作"
            if time.monotonic() >= wait_deadline:
                raise BrowserRuntimeError(f"另一场对话正在操作本账号浏览器（{active_op}），请稍后重试")
            time.sleep(0.15)
        def abort_owned():
            with self._lock:
                owned = self._agent_calls.get(actor) is owner
            if owned: self.cancel(actor, workspace)
        register_abort(abort_owned)
        try:
            return self._dispatch(actor, op, params, workspace, timeout)
        finally:
            with self._lock:
                if self._agent_calls.get(actor) is owner:
                    self._agent_calls.pop(actor, None)
                    self._agent_activity.pop(actor, None)

    # -- agent-side control ---------------------------------------------------
    def cancel(self, actor: str, workspace: str):
        worker = self._workers.get(actor)
        if worker and worker.running:
            self._submit(worker.abort())

    def for_session(self, *, actor: str, workspace) -> "BoundBrowser":
        return BoundBrowser(self, actor, workspace)

    # -- view / takeover (HTTP) -------------------------------------------
    def view(self, actor: str, op: str, params: dict | None = None, *, workspace=None) -> dict:
        if not self.available():
            raise BrowserNotReady(self.status()["reason"])
        params = dict(params or {})
        workspace = str(workspace or self._scratch(actor))
        if op == "preview":
            return self._run(actor, "preview", params, workspace, 60 if params.get("start") else 15)
        if op == "ensure_view":
            return self._run(actor, "ensure_view", {}, workspace, 60)
        if op == "takeover":
            ready = self._run(actor, "ensure_view", {}, workspace, 60)
            if ready.get("error"):
                return ready
            return self._run(actor, "takeover", {}, workspace, 10)
        if op == "release":
            result = self._run(actor, "release", {}, workspace, 10)
            return result
        if op == "input":
            return self._run(actor, "human", params, workspace, 45)
        if op == "close":
            worker = self._workers.pop(actor, None)
            if worker:
                self._submit(worker.close()).result(15)
            return {"closed": True}
        raise BrowserRuntimeError(f"不支持的浏览器视图操作：{op}")

    def shutdown(self) -> None:
        if self._loop is None:
            return
        for actor in list(self._workers):
            worker = self._workers.pop(actor)
            try:
                self._submit(worker.close()).result(10)
            except Exception:
                pass

    # -- internals ----------------------------------------------------------
    def _scratch(self, actor: str) -> Path:
        path = _browser_dir(self.data_dir, actor) / "scratch"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _submit(self, coro):
        with self._lock:
            if self._loop is None:
                self._loop = _Loop()
                self._schedule_reaper()
        return self._loop.submit(coro)

    def _worker(self, actor: str) -> BrowserWorker:
        with self._lock:
            worker = self._workers.get(actor)
            if worker is None:
                from pulla.container.layout import work_mounts
                from pulla.container.local_sandbox import sandbox_command, tool_env
                from pulla.browser.install import browser_root
                state = _browser_dir(self.data_dir, actor)
                env = tool_env(state)
                if sys.platform == "win32":
                    # AppContainer Edge does not complete Chromium's inherited-pipe CDP
                    # handshake, so the Windows worker uses loopback DevTools (port 0)
                    # inside the account AppContainer + PRIVATE_NETWORK capability.
                    env.pop("PULLA_CDP_PIPES", None)
                    # outlet() injects HTTP(S)_PROXY; undici would proxy 127.0.0.1 and
                    # Playwright's CDP websocket discovery then times out.
                    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
                    env["no_proxy"] = env["NO_PROXY"]
                deps = [self.worker.parent, Path(self.node)]
                env["OPENSSL_CONF"] = os.devnull
                if self.playwright:
                    env["PULLA_PLAYWRIGHT_MODULE"] = self.playwright
                    deps.append(Path(self.playwright))
                if self.chrome:
                    chrome = Path(self.chrome).resolve()
                    deps.append(next((p for p in chrome.parents if p.suffix == ".app"), chrome.parent))
                env["PLAYWRIGHT_BROWSERS_PATH"] = self.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(
                    browser_root(environ=self.environ) / "browsers")
                def launch():
                    from contextlib import ExitStack
                    from pulla.container.egress import outlet
                    with ExitStack() as resources:
                        endpoint = resources.enter_context(outlet(worker.env, browser=True))
                        command = sandbox_command(
                            worker_command(self.node, self.worker), network=True, allow_lan=True, browser=True, outlet=endpoint,
                            writable=[state, *work_mounts(self.data_dir, actor).values()], read=deps,
                        )
                        return command, resources.pop_all()

                args = ["--window-size=1280,720"]
                if sys.platform == "win32":
                    # Windows cannot nest Chromium's renderer sandbox inside the
                    # outer account AppContainer. Keep the account AppContainer
                    # and disable the inner renderer sandbox, matching macOS Seatbelt.
                    # Use --disable-gpu instead of --in-process-gpu: in-process GPU
                    # crashes Edge pages on setViewportSize during preview.
                    args.extend([
                        "--disable-background-networking",
                        "--disable-breakpad",
                        "--disable-crash-reporter",
                        "--disable-gpu",
                        "--edge-skip-compat-layer-relaunch",
                        "--do-not-de-elevate",
                        "--no-sandbox",
                    ])
                    if _windows_has_loopback_system_proxy():
                        # AppContainer cannot reach host loopback proxies (e.g. 127.0.0.1:7897);
                        # bypass the unreachable WinINET loopback proxy so pages load directly.
                        args.append("--no-proxy-server")
                if sys.platform == "darwin":
                    # macOS cannot nest Seatbelt. The default-deny account sandbox
                    # is inherited by Chrome and its children before Node starts.
                    args.extend(["--use-mock-keychain", "--disable-background-networking", "--no-sandbox"])
                worker = BrowserWorker(
                    node=self.node, launcher=launch, cwd=state, state_dir=state, env=env,
                    options={
                        # Windows AppContainer uses loopback DevTools (pipe=False). Other
                        # platforms keep Playwright pipe / launchPersistentContext attach.
                        "pipe": sys.platform != "win32",
                        "headless": self.headless,
                        "args": args,
                        **({"executable": self.chrome} if self.chrome else {}),
                    },
                    worker=self.worker,
                )
                self._workers[actor] = worker
            return worker

    def _run(self, actor, op, params, workspace, timeout):
        worker = self._worker(actor)
        future = self._submit(worker.request(op, params, workspace=workspace, timeout=timeout))
        try:
            return future.result(timeout + 10)
        except BrowserRuntimeError as exc:
            return ToolFailure({"error": str(exc), "state": dict(worker.state)})

    def _dispatch(self, actor, op, params, workspace, timeout):
        # Blocking by design: the SDK host runs browser/net tools in a worker
        # thread (sdkhost/tools.py OFFLOAD_TOOLS), so the turn loop stays live.
        return self._run(actor, op, params, workspace, timeout)

    def _schedule_reaper(self):
        def reap():
            now = time.monotonic()
            for actor, worker in list(self._workers.items()):
                if worker.running and now - worker.last_used > IDLE_CLOSE_S and worker.state.get("control") != "human":
                    try:
                        self._loop.submit(worker.close()).result(15)
                    except Exception:
                        pass
            self._reaper = threading.Timer(60, reap)
            self._reaper.daemon = True
            self._reaper.start()

        self._reaper = threading.Timer(60, reap)
        self._reaper.daemon = True
        self._reaper.start()


class BoundBrowser:
    """The runtime as one conversation sees it (actor + session folder)."""

    def __init__(self, runtime: LocalBrowser, actor: str, workspace):
        self.runtime = runtime
        self.actor = actor
        # A Workspace object exposes .root; a plain path is used as-is
        # (PurePath.root is "/", so do not getattr it).
        self.workspace = Path(workspace) if isinstance(workspace, (str, Path)) else Path(workspace.root)

    def available(self) -> bool:
        return self.runtime.available()

    def status(self) -> dict:
        return self.runtime.status(self.actor)

    def call(self, name: str, arguments: dict | None = None):
        return self.runtime.call(name, arguments, actor=self.actor, workspace=self.workspace)


class DockerBrowser(LocalBrowser):
    """Run the Playwright + official Chrome worker inside each account's container.

    Uses the container's Xvfb + Openbox desktop (headless=False, no host window
    pops up, official Chrome + stealth extension). Never falls back to launching
    host Chrome.
    """

    kind = "docker"

    def __init__(self, data_dir, *, environ=None, manager=None, **kwargs):
        super().__init__(data_dir, environ=environ, **kwargs)
        self._manager = manager
        self._container_ready: dict[str, bool] = {}
        self._hook_registered = False

    def _browser_active(self, actor: str) -> bool:
        worker = self._workers.get(actor)
        if worker is None or not worker.running:
            return False
        if actor in self._agent_calls or worker.state.get("control") == "human":
            return True
        return (time.monotonic() - worker.last_used) < 300

    def _manager_for(self):
        if self._manager is not None:
            mgr = self._manager
        else:
            from pulla.container.docker import manager_for
            mgr = manager_for(self.data_dir)
        if not self._hook_registered and hasattr(mgr, "register_activity_hook"):
            mgr.register_activity_hook(self._browser_active)
            self._hook_registered = True
        return mgr

    def available(self) -> bool:
        try:
            ok, detail = self._manager_for().available()
            if ok:
                self.missing = ""
                return True
            self.missing = f"云电脑容器不可用：{detail}"
            return False
        except Exception as exc:
            self.missing = f"云电脑容器不可用：{exc}"
            return False

    def status(self, actor: str | None = None) -> dict:
        out = super().status(actor)
        out["runtime"] = "docker"
        out["view"] = "vnc"
        return out

    def vnc_command(self, actor: str) -> list[str] | None:
        if not self._can_use_container(actor):
            return None
        manager = self._manager_for()
        manager.touch(actor)
        manager.ensure_desktop(actor)
        return manager.vnc_bridge_command(actor)

    def _can_use_container(self, actor: str) -> bool:
        manager = self._manager_for()
        try:
            name = manager.ensure(actor)
        except Exception:
            return False
        if self._container_ready.get(name):
            return True
        ready = manager.has_browser_worker(actor)
        if ready:
            self._container_ready[name] = True
        return ready

    def _container_workspace(self, actor: str, workspace: str) -> str:
        """Translate a host workspace/scratch path to the container's /pulla/* mount."""
        from pulla.container.docker import CONTAINER_BROWSER_DIR, CONTAINER_SESSIONS_DIR

        text = str(workspace or "").strip()
        if not text:
            return f"{CONTAINER_BROWSER_DIR}/scratch"
        if text.startswith("/pulla/"):
            return text
        from pulla.container.layout import container_path
        mounted = container_path(self.data_dir, actor, text)
        if mounted:
            return mounted
        paths = self._manager_for().paths(actor)
        try:
            resolved = Path(text).resolve()
        except OSError:
            return f"{CONTAINER_BROWSER_DIR}/scratch"
        for host_root, container_root in (
            (paths["sessions"].resolve(), CONTAINER_SESSIONS_DIR),
            (paths["browser"].resolve(), CONTAINER_BROWSER_DIR),
        ):
            try:
                rel = resolved.relative_to(host_root)
                return f"{container_root}/{rel.as_posix()}" if rel.parts else container_root
            except ValueError:
                continue
        return f"{CONTAINER_BROWSER_DIR}/scratch"

    def _host_path_for(self, actor: str, container_path: str) -> str | None:
        """Map a container /pulla/* or browser path back to the host path for vision image blocks."""
        from pulla.container.docker import CONTAINER_BROWSER_DIR, CONTAINER_SESSIONS_DIR, CONTAINER_SHARED_DIR

        text = str(container_path or "").strip()
        if not text:
            return None
        paths = self._manager_for().paths(actor)
        mappings = (
            (CONTAINER_SESSIONS_DIR, paths["sessions"].resolve()),
            (CONTAINER_BROWSER_DIR, paths["browser"].resolve()),
            (CONTAINER_SHARED_DIR, paths["shared"].resolve()),
            ("/pulla/files", paths["shared"].resolve()),
            ("/pulla/projects", paths["projects"].resolve()),
            ("/pulla/downloads", paths["downloads"].resolve()),
        )
        for prefix, host_root in mappings:
            if text == prefix or text.startswith(prefix + "/"):
                rel = text[len(prefix):].lstrip("/")
                candidate = (host_root / rel).resolve() if rel else host_root
                if candidate == host_root or host_root in candidate.parents:
                    return str(candidate)
        return None

    def _run(self, actor, op, params, workspace, timeout):
        self._manager_for().touch(actor)
        result = super()._run(actor, op, params, self._container_workspace(actor, workspace), timeout)
        if isinstance(result, dict) and str(result.get("mime") or "").startswith("image/") and result.get("path"):
            host_path = self._host_path_for(actor, str(result["path"]))
            if host_path:
                result = {**result, "_host_path": host_path}
        return result

    def _worker(self, actor: str) -> BrowserWorker:
        with self._lock:
            worker = self._workers.get(actor)
            if worker is not None:
                return worker
        with self._actor_lock(actor):
            with self._lock:
                worker = self._workers.get(actor)
                if worker is not None:
                    return worker
            if not self._can_use_container(actor):
                raise BrowserRuntimeError("云电脑容器浏览器不可用，请确认 Docker 与容器镜像正常运行")
            manager = self._manager_for()
            if not manager.ensure_desktop(actor):
                raise BrowserRuntimeError("云电脑容器虚拟桌面（Xvfb :99）启动失败，请重启云电脑容器后重试")
            from pulla.container.docker import CONTAINER_BROWSER_DIR

            host_browser_dir = _browser_dir(self.data_dir, actor)
            worker = BrowserWorker(
                command=manager.browser_exec_command(actor),
                launcher=lambda: manager.managed_browser_command(actor),
                state_dir=Path(CONTAINER_BROWSER_DIR),
                host_state_dir=host_browser_dir,
                env={**self.environ, "DISPLAY": ":99", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/pulla/bus",
                     "PULLA_PLAYWRIGHT_MODULE": "/opt/pulla/browser/node_modules/playwright-core"},
                options={
                    "headless": self.headless,
                    "args": ["--window-size=1280,720"],
                },
                runtime_kind="docker",
            )
            with self._lock:
                self._workers[actor] = worker
            return worker


def default_browser(data_dir, environ=None):
    """Server default: LocalBrowser in local mode (gracefully degraded if deps missing),
    DockerBrowser in docker mode. ``PULLA_BROWSER=off`` turns it off."""
    from pulla.browser.runtime import UnavailableBrowser
    from pulla.container.docker import runtime_mode

    environ = os.environ if environ is None else environ
    rt_mode = runtime_mode(environ)
    mode = str(environ.get("PULLA_BROWSER", "")).strip().lower()
    if mode in {"off", "0", "false", "none"}:
        return UnavailableBrowser()
    if rt_mode == "local":
        runtime = LocalBrowser(data_dir, environ=environ)
        # The sandbox can still be preparing when the web app is built.
        if not runtime.missing:
            return runtime
    else:
        runtime = DockerBrowser(data_dir, environ=environ)
        if runtime.available():
            return runtime
    fallback = UnavailableBrowser()
    fallback.missing = runtime.missing
    return fallback
