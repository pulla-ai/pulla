"""Unified cross-platform CLI for Pulla (local mode & Docker Compose mode).

State & configuration live in ``~/.pulla`` (override with ``PULLA_HOME``):
    ~/.pulla/config.json   mode, host, port, data_dir, compose_dir, mirror
    ~/.pulla/data/         default local data directory (SQLite + account files)
    ~/.pulla/logs/pulla.log
    ~/.pulla/pulla.pid
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_REPO = "pulla-ai/pulla"
CN_PYPI_INDEX = "https://mirrors.aliyun.com/pypi/simple/"
CN_NPM_REGISTRY = "https://registry.npmmirror.com"
CN_GH_PROXY = "https://ghfast.top/"
GITHUB_API_LATEST = "https://api.github.com/repos/{repo}/releases/latest"


def pulla_home() -> Path:
    raw = os.environ.get("PULLA_HOME")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".pulla").resolve()


def config_path(home: Path | None = None) -> Path:
    return (home or pulla_home()) / "config.json"


def pid_path(home: Path | None = None) -> Path:
    return (home or pulla_home()) / "pulla.pid"


def log_path(home: Path | None = None) -> Path:
    return (home or pulla_home()) / "logs" / "pulla.log"


def default_config(home: Path | None = None) -> dict:
    root = home or pulla_home()
    return {
        "mode": "local",
        "host": "127.0.0.1",
        "port": 8780,
        "data_dir": str(root / "data"),
        "compose_dir": "",
        "browser": "auto",
        "mirror": "auto",
        "repo": DEFAULT_REPO,
    }


def load_config(home: Path | None = None) -> dict:
    root = home or pulla_home()
    cfg = default_config(root)
    path = config_path(root)
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                cfg.update({k: v for k, v in loaded.items() if v is not None})
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict, home: Path | None = None) -> Path:
    root = home or pulla_home()
    root.mkdir(parents=True, exist_ok=True)
    path = config_path(root)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def installed_version() -> str:
    from pulla import __version__

    return __version__


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_pid(home: Path) -> int | None:
    path = pid_path(home)
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8").strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None


def _http_get_json(url: str, timeout: float = 2.0) -> tuple[int, dict | None]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body)
            except ValueError:
                return resp.status, None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, None
    except (OSError, urllib.error.URLError):
        return 0, None


def _probe_host(host: str) -> str:
    if host in {"0.0.0.0", "::", ""}:
        return "127.0.0.1"
    return host


def _display_url(host: str, port: int) -> str:
    shown = "localhost" if host in {"127.0.0.1", "0.0.0.0", "::", ""} else host
    return f"http://{shown}:{port}"


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((_probe_host(host), port), timeout=0.6):
            return True
    except OSError:
        return False


def _tail_lines(path: Path, count: int = 30) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-count:])
    except OSError:
        return ""


def _wait_ready(host: str, port: int, *, proc: subprocess.Popen | None = None, timeout: float = 30.0) -> bool:
    url = f"http://{_probe_host(host)}:{port}/readyz"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        code, payload = _http_get_json(url, timeout=1.5)
        if code == 200 and isinstance(payload, dict) and payload.get("status") == "ok":
            sandbox = (payload.get("checks") or {}).get("sandbox")
            if sandbox == "preparing":
                print("正在后台准备 Git Bash，完成后自动启用本地执行。")
            elif sandbox == "unavailable":
                print("本地执行已暂停，工单和台账仍可用。请运行 pulla doctor 查看原因。", file=sys.stderr)
            return True
        time.sleep(0.4)
    return False


def _reap_if_child(pid: int) -> None:
    if os.name == "nt":
        return
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    except OSError:
        pass


def _stop_pid(pid: int, timeout: float = 8.0) -> bool:
    _reap_if_child(pid)
    if not _pid_alive(pid):
        return True
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True)
        # Detached consoleless processes on Windows do not receive WM_CLOSE; cap graceful wait to 1.5s.
        grace = min(timeout, 1.5)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        grace = timeout
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        _reap_if_child(pid)
        if not _pid_alive(pid):
            return True
        time.sleep(0.2)
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return True
    kill_deadline = time.monotonic() + 2.0
    while time.monotonic() < kill_deadline:
        _reap_if_child(pid)
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid)


def _docker_compose_cmd(cfg: dict, *extra: str) -> tuple[list[str], Path]:
    compose_dir = Path(cfg.get("compose_dir") or ".").expanduser().resolve()
    if not (compose_dir / "docker-compose.yml").is_file():
        raise SystemExit(
            f"未找到 Docker Compose 目录：{compose_dir}/docker-compose.yml\n"
            "请先用安装脚本的 --docker 模式安装，或检查 ~/.pulla/config.json 中的 compose_dir。"
        )
    return ["docker", "compose", *extra], compose_dir


def _resolve_static_dir() -> Path | None:
    import pulla.server.app as server_app

    dev_dist = Path(server_app.__file__).resolve().parents[3] / "web" / "dist"
    if dev_dist.is_dir():
        return dev_dist
    pkg_dist = Path(server_app.__file__).resolve().parent / "static_dist"
    if pkg_dist.is_dir():
        return pkg_dist
    return None


def _find_git_bash() -> str | None:
    from pulla.sdkhost.env import _detect_windows_git_bash
    return _detect_windows_git_bash(os.environ)


# -- Subcommands -------------------------------------------------------------


def cmd_start(args, home: Path) -> int:
    cfg = load_config(home)
    mode = args.mode or cfg.get("mode") or "local"
    host = args.host or cfg.get("host") or "127.0.0.1"
    port = int(args.port or cfg.get("port") or 8780)
    data_dir = str(Path(args.data or cfg.get("data_dir") or (home / "data")).expanduser().resolve())

    if mode == "docker":
        cmd, cwd = _docker_compose_cmd(cfg, "up", "-d")
        res = subprocess.run(cmd, cwd=cwd)
        if res.returncode != 0:
            return res.returncode
        print(f"正在等待 Docker 服务就绪（{_display_url(host, port)}）…")
        if not _wait_ready(host, port, timeout=60.0):
            print("服务尚未就绪，请运行 `pulla logs` 查看详细日志。", file=sys.stderr)
            return 1
        url = _display_url(host, port)
        print(f"Pulla is ready at {url} (mode=docker)")
        if args.open:
            webbrowser.open(url)
        return 0

    # Local mode
    existing_pid = _read_pid(home)
    if existing_pid and _pid_alive(existing_pid):
        url = _display_url(host, port)
        print(f"Pulla 已在运行（PID {existing_pid}）：{url}")
        if args.open:
            webbrowser.open(url)
        return 0
    if _port_open(host, port):
        code, _ = _http_get_json(f"http://{_probe_host(host)}:{port}/healthz", timeout=1.0)
        if code == 200:
            print(f"端口 {port} 上已有 Pulla 服务在运行：{_display_url(host, port)}")
            return 0
        print(f"启动失败：端口 {port} 已被其他程序占用，可使用 `pulla start --port 8781` 指定其他端口。", file=sys.stderr)
        return 1

    # Persist updated defaults if user passed explicit options or config didn't exist yet.
    if not config_path(home).is_file() or args.port or args.host or args.data or args.mode:
        cfg.update({"mode": mode, "host": host, "port": port, "data_dir": data_dir})
        save_config(cfg, home)

    Path(data_dir).mkdir(parents=True, exist_ok=True)
    server_cmd = [
        sys.executable,
        "-m",
        "pulla.server",
        "--runtime",
        "local",
        "--host",
        host,
        "--port",
        str(port),
        "--data",
        data_dir,
    ]
    for admin in args.admin or []:
        server_cmd.extend(["--admin", admin])
    env = dict(os.environ)
    env["PULLA_RUNTIME"] = "local"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    no_browser = bool(getattr(args, "no_browser", False))
    browser_disabled = (
        no_browser
        or cfg.get("browser") == "off"
        or str(env.get("PULLA_BROWSER", "")).strip().lower() in {"off", "0", "false", "none"}
    )
    if browser_disabled:
        env["PULLA_BROWSER"] = "off"
    else:
        from pulla.browser.install import ensure_browser_env

        ensure_browser_env(home, mirror=cfg.get("mirror") or "auto", environ=env)
    if os.name == "nt" and not env.get("CLAUDE_CODE_GIT_BASH_PATH"):
        git_bash = _find_git_bash()
        if git_bash:
            env["CLAUDE_CODE_GIT_BASH_PATH"] = git_bash

    if args.foreground:
        from pulla.server.__main__ import main as server_main

        os.environ["PULLA_RUNTIME"] = "local"
        if browser_disabled:
            os.environ["PULLA_BROWSER"] = "off"
        if env.get("CLAUDE_CODE_GIT_BASH_PATH"):
            os.environ["CLAUDE_CODE_GIT_BASH_PATH"] = env["CLAUDE_CODE_GIT_BASH_PATH"]
        argv = ["--runtime", "local", "--host", host, "--port", str(port), "--data", data_dir]
        for admin in args.admin or []:
            argv.extend(["--admin", admin])
        server_main(argv)
        return 0

    logfile = log_path(home)
    logfile.parent.mkdir(parents=True, exist_ok=True)
    log_fh = logfile.open("a", encoding="utf-8")
    popen_kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": log_fh,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(server_cmd, **popen_kwargs)
    finally:
        log_fh.close()

    pid_path(home).write_text(str(proc.pid), encoding="utf-8")
    if not _wait_ready(host, port, proc=proc, timeout=30.0):
        if proc.poll() is not None:
            pid_path(home).unlink(missing_ok=True)
        tail = _tail_lines(logfile, 20)
        print("Pulla 启动未能就绪。最近日志：", file=sys.stderr)
        if tail:
            print(tail, file=sys.stderr)
        return 1

    url = _display_url(host, port)
    print(f"Pulla is ready at {url}")
    print(f"Mode: local (PID {proc.pid})  |  Data: {data_dir}")
    print("Commands: pulla status · pulla logs -f · pulla stop · pulla open")
    if args.open:
        webbrowser.open(url)
    return 0


def _pid_looks_like_pulla(pid: int) -> bool:
    """Best-effort check to avoid killing an unrelated recycled PID on POSIX."""
    if os.name == "nt":
        return True
    try:
        proc = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return True
    if proc.returncode != 0:
        return True
    cmdline = (proc.stdout or "").lower()
    if not cmdline.strip():
        return True
    return "pulla" in cmdline


def cmd_stop(args, home: Path) -> int:
    cfg = load_config(home)
    if cfg.get("mode") == "docker":
        cmd, cwd = _docker_compose_cmd(cfg, "stop")
        return subprocess.run(cmd, cwd=cwd).returncode

    pid = _read_pid(home)
    if not pid:
        print("Pulla 当前未运行。")
        return 0
    if not _pid_alive(pid):
        pid_path(home).unlink(missing_ok=True)
        print("Pulla 已停止（已清理过期 PID 文件）。")
        return 0
    if not _pid_looks_like_pulla(pid):
        pid_path(home).unlink(missing_ok=True)
        print(f"已跳过 PID {pid}（该进程似乎不是 Pulla，可能为过期 PID 复用），已清理 PID 文件。")
        return 0
    ok = _stop_pid(pid)
    pid_path(home).unlink(missing_ok=True)
    if ok:
        print(f"已停止 Pulla（PID {pid}）。")
        return 0
    print(f"未能停止进程 {pid}，请手动检查。", file=sys.stderr)
    return 1


def cmd_restart(args, home: Path) -> int:
    cmd_stop(args, home)
    return cmd_start(args, home)


def cmd_status(args, home: Path) -> int:
    cfg = load_config(home)
    mode = cfg.get("mode") or "local"
    host = cfg.get("host") or "127.0.0.1"
    port = int(cfg.get("port") or 8780)
    url = _display_url(host, port)
    code, payload = _http_get_json(f"http://{_probe_host(host)}:{port}/readyz", timeout=1.5)
    pid = _read_pid(home) if mode == "local" else None
    running = (pid is not None and _pid_alive(pid)) if mode == "local" else (code in {200, 503})
    if mode == "local" and not running and code in {200, 503}:
        running = True

    print(f"Pulla v{installed_version()}")
    print(f"  Mode:    {mode}")
    print(f"  Status:  {'running' if running else 'stopped'}" + (f" (PID {pid})" if pid and _pid_alive(pid) else ""))
    print(f"  URL:     {url}")
    if mode == "docker":
        print(f"  Compose: {cfg.get('compose_dir') or '(not set)'}")
    else:
        print(f"  Data:    {cfg.get('data_dir')}")
        print(f"  Log:     {log_path(home)}")
    if isinstance(payload, dict) and payload.get("checks"):
        checks = ", ".join(f"{k}={v}" for k, v in payload["checks"].items())
        print(f"  Readyz:  {payload.get('status')} ({checks})")
    return 0 if running else 3


def cmd_logs(args, home: Path) -> int:
    cfg = load_config(home)
    if cfg.get("mode") == "docker":
        extra = ["logs", "--tail", str(args.lines)]
        if args.follow:
            extra.append("-f")
        cmd, cwd = _docker_compose_cmd(cfg, *extra)
        try:
            return subprocess.run(cmd, cwd=cwd).returncode
        except KeyboardInterrupt:
            return 0

    logfile = log_path(home)
    if not logfile.is_file():
        print(f"暂无日志文件：{logfile}")
        return 0
    initial = _tail_lines(logfile, args.lines)
    if initial:
        print(initial)
    if not args.follow:
        return 0
    try:
        with logfile.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(0, os.SEEK_END)
            while True:
                line = fh.readline()
                if line:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                else:
                    time.sleep(0.25)
    except KeyboardInterrupt:
        return 0


def cmd_open(args, home: Path) -> int:
    cfg = load_config(home)
    url = _display_url(cfg.get("host") or "127.0.0.1", int(cfg.get("port") or 8780))
    print(f"Opening {url}")
    webbrowser.open(url)
    return 0


def cmd_doctor(args, home: Path) -> int:
    from pulla.browser.local import probe as probe_browser
    from pulla.harness.factory import sdk_available, sdk_cli_available
    from pulla.sdkhost import bundled_cli

    cfg = load_config(home)
    mode = cfg.get("mode") or "local"
    host = cfg.get("host") or "127.0.0.1"
    port = int(cfg.get("port") or 8780)
    ok_all = True

    def row(status: str, label: str, detail: str) -> None:
        print(f"  [{status:<4}] {label:<18} {detail}")

    print(f"Pulla Doctor — v{installed_version()} ({platform.system()} {platform.machine()})")
    row("OK", "Python", f"{platform.python_version()} ({sys.executable})")
    row("OK", "Mode", f"{mode} (home={home})")

    uv_bin = shutil.which("uv")
    row("OK" if uv_bin else "WARN", "uv", uv_bin or "未安装（建议安装以支持 pulla upgrade 与快速装包）")

    if mode == "local":
        has_sdk = sdk_available()
        row("OK" if has_sdk else "FAIL", "Claude Agent SDK", "已就绪" if has_sdk else "缺失（需安装 pulla[server,harness]）")
        if not has_sdk:
            ok_all = False

        cli_path = bundled_cli() if has_sdk else None
        has_cli = bool(cli_path) and sdk_cli_available()
        row(
            "OK" if has_cli else "FAIL",
            "Claude Code CLI",
            str(cli_path)
            if has_cli
            else "缺少 SDK 内置 CLI，请检查平台兼容性。Windows 11 ARM64 请通过 install.ps1 -Local 安装 x64 版 Python。",
        )
        if not has_cli:
            ok_all = False

        static_dir = _resolve_static_dir()
        row("OK" if static_dir else "WARN", "Web UI Bundle", str(static_dir) if static_dir else "未找到前端构建目录（web/dist 或 static_dist）")

        if os.name == "nt":
            git_bash = _find_git_bash()
            if git_bash:
                row("OK", "Git Bash", git_bash)
            else:
                row("WARN", "Git Bash", "本地服务启动时会自动准备便携 Git Bash")

        b_info = probe_browser({**os.environ, "PULLA_HOME": str(home)})
        if cfg.get("browser") == "off" or str(os.environ.get("PULLA_BROWSER", "")).strip().lower() in {"off", "0", "false", "none"}:
            row("INFO", "Local Browser", "已关闭（browser=off / PULLA_BROWSER=off）")
        elif not b_info["missing"]:
            from pulla.browser.install import verify_executable

            node_ok, node_ver = verify_executable(b_info["node"])
            chrome_ok = True
            if os.name != "nt" and b_info.get("chrome"):
                chrome_ok, _ = verify_executable(b_info["chrome"])
            if not node_ok or not chrome_ok:
                row("WARN", "Local Browser", "可执行文件校验失败（建议运行 pulla setup-browser --force 修复）")
            else:
                ver_bits = [f"Node {node_ver}"]
                if b_info.get("playwright_version"):
                    ver_bits.append(f"playwright-core {b_info['playwright_version']}")
                prefix = f"{', '.join(ver_bits)} · "
                row("OK", "Local Browser", f"可用（{prefix}{b_info.get('chrome_source') or 'chrome'}={b_info['chrome']}）")
        else:
            row("WARN", "Local Browser", f"未就绪（缺少：{'、'.join(b_info['missing'])}）")

        from pulla.container.local_sandbox import validate_local_sandbox
        from pulla.work.sealed_runner import host_python_isolated_allowed

        try:
            data = Path(cfg.get("data_dir") or (home / "data")).expanduser()
            validate_local_sandbox(data if data.is_dir() else None)
            row("OK", "Account sandbox", "本地账号文件隔离自检通过")
        except RuntimeError as exc:
            row("FAIL", "Account sandbox", str(exc))
            ok_all = False

        py_iso = host_python_isolated_allowed({**os.environ, "PULLA_HOME": str(home)})
        row(
            "INFO",
            "Host python_iso",
            "enabled (OS sandbox, disable with PULLA_ALLOW_HOST_PYTHON_ISOLATED=0)"
            if py_iso
            else "disabled (python_isolated requires Docker mode)",
        )
    else:
        compose_dir = Path(cfg.get("compose_dir") or "").expanduser()
        has_compose_file = bool(cfg.get("compose_dir")) and (compose_dir / "docker-compose.yml").is_file()
        row(
            "OK" if has_compose_file else "FAIL",
            "Compose Dir",
            str(compose_dir.resolve()) if has_compose_file else "未找到 docker-compose.yml（请检查 ~/.pulla/config.json 中的 compose_dir）",
        )
        if not has_compose_file:
            ok_all = False
        row("INFO", "Runtime Stack", "SDK、Web UI 与浏览器均运行在 Docker 容器中")

    docker_bin = shutil.which("docker")
    if docker_bin:
        docker_ok = subprocess.run([docker_bin, "info"], capture_output=True).returncode == 0
        compose_ok = subprocess.run([docker_bin, "compose", "version"], capture_output=True).returncode == 0 if docker_ok else False
        detail = "守护进程与 Compose 就绪" if (docker_ok and compose_ok) else ("守护进程运行中，但缺少 docker compose 插件" if docker_ok else "已安装但守护进程未启动或当前用户无权限")
        docker_healthy = docker_ok and (compose_ok if mode == "docker" else True)
        row("OK" if docker_healthy else ("FAIL" if mode == "docker" else "INFO"), "Docker", detail)
        if mode == "docker" and not docker_healthy:
            ok_all = False
    else:
        row("FAIL" if mode == "docker" else "INFO", "Docker", "未安装（本地模式无需 Docker）" if mode == "local" else "未安装（Docker 模式必需）")
        if mode == "docker":
            ok_all = False

    code, payload = _http_get_json(f"http://{_probe_host(host)}:{port}/readyz", timeout=1.5)
    if code == 200:
        row("OK", "Service", f"运行中：{_display_url(host, port)}")
    elif code == 503 and isinstance(payload, dict):
        checks = ", ".join(f"{k}={v}" for k, v in (payload.get("checks") or {}).items())
        row("WARN", "Service", f"已启动但未就绪（{checks}）")
    elif _port_open(host, port):
        row("WARN", "Port", f"端口 {port} 已被非 Pulla 进程占用")
    else:
        row("INFO", "Service", f"未运行（端口 {port} 空闲，运行 `pulla start` 启动）")

    return 0 if ok_all else 1


def _resolve_wheel_url(repo: str, version: str | None, *, mirror: str = "auto") -> tuple[str, str]:
    tag = version
    raw_url = None
    if not tag:
        code, data = _http_get_json(GITHUB_API_LATEST.format(repo=repo), timeout=8.0)
        if code != 200 or not isinstance(data, dict) or not data.get("tag_name"):
            raise SystemExit("无法从 GitHub Releases 获取最新版本，请通过 --version vX.Y.Z 指定版本号。")
        tag = str(data["tag_name"])
        for asset in data.get("assets") or []:
            name = str(asset.get("name") or "")
            if name.startswith("pulla-") and name.endswith(".whl") and asset.get("browser_download_url"):
                raw_url = str(asset["browser_download_url"])
                break
    if not raw_url:
        ver_num = tag.lstrip("v")
        raw_url = f"https://github.com/{repo}/releases/download/{tag}/pulla-{ver_num}-py3-none-any.whl"
    gh_proxy = os.environ.get("PULLA_GH_PROXY")
    if not gh_proxy and mirror == "cn":
        gh_proxy = CN_GH_PROXY
    if gh_proxy and raw_url.startswith("https://github.com/"):
        raw_url = gh_proxy.rstrip("/") + "/" + raw_url
    return tag, raw_url


def _saved_user_packages(data_dir: Path) -> list[str]:
    path = data_dir / "local-user-packages.json"
    if not path.is_file():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    return [str(x).strip() for x in items if isinstance(x, str) and x.strip()]


def cmd_setup_browser(args, home: Path) -> int:
    from pulla.browser.install import ensure_browser_env, verify_executable

    cfg = load_config(home)
    mirror = args.mirror or cfg.get("mirror") or "auto"
    env = {k: v for k, v in os.environ.items() if k != "PULLA_BROWSER"}
    env["PULLA_HOME"] = str(home)
    result = ensure_browser_env(home, mirror=mirror, force=bool(getattr(args, "force", False)), environ=env)
    if result.get("ok"):
        state = result.get("state") or {}
        node_ok, node_ver = verify_executable(state.get("node_path") or "")
        if not node_ok:
            print(f"警告：Node 可执行校验失败（{node_ver}），可尝试 pulla setup-browser --force。", file=sys.stderr)
            return 1
        if cfg.get("browser") == "off":
            cfg["browser"] = "auto"
            save_config(cfg, home)
        print(f"Node:       {state.get('node_path')} ({node_ver})")
        print(f"Playwright: {state.get('playwright_path')}")
        print(f"Browser:    {state.get('chrome_path')} ({state.get('chrome_source') or 'system'})")
        print("如 Pulla 服务正在运行，请执行 `pulla restart` 使新浏览器环境生效。")
        return 0
    return 1


def _resolve_tool_python(pulla_bin: str | None) -> Path | None:
    """Locate the Python interpreter inside the installed pulla tool venv."""
    exe_name = "python.exe" if os.name == "nt" else "python"
    if pulla_bin:
        resolved = Path(pulla_bin).resolve()
        candidate = resolved.parent / exe_name
        if candidate.is_file():
            return candidate
    current = Path(sys.executable)
    return current if current.is_file() else None


def _windows_safe_upgrade_ps1(
    *,
    uv_bin: str,
    python_spec: str,
    install_spec: str,
    mirror: str,
    saved_pkgs: list[str],
    was_running: bool,
    caller_pid: int,
) -> str:
    def _ps_quote(val: str) -> str:
        return "'" + val.replace("'", "''") + "'"

    index_args = f", '--default-index', {_ps_quote(CN_PYPI_INDEX)}" if mirror == "cn" else ""
    pkgs_literal = ", ".join(_ps_quote(p) for p in saved_pkgs)
    return "\r\n".join([
        "$ErrorActionPreference = 'Continue'",
        f"$callerPid = {caller_pid}",
        "for ($i = 0; $i -lt 40; $i++) { if (-not (Get-Process -Id $callerPid -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 250 }",
        f"$uv = {_ps_quote(uv_bin)}",
        f"$pySpec = {_ps_quote(python_spec)}",
        f"$spec = {_ps_quote(install_spec)}",
        "$toolRoot = (& $uv tool dir 2>$null | Select-Object -First 1)",
        "if (-not $toolRoot -and $env:UV_TOOL_DIR) { $toolRoot = $env:UV_TOOL_DIR }",
        r"if (-not $toolRoot -and $env:APPDATA) { $toolRoot = Join-Path $env:APPDATA 'uv\tools' }",
        "$toolDir = if ($toolRoot) { Join-Path $toolRoot.Trim() 'pulla' } else { '' }",
        r"$toolPy = if ($toolDir) { Join-Path $toolDir 'Scripts\python.exe' } else { '' }",
        "$hasExisting = ($toolDir -and (Test-Path $toolDir) -and $toolPy -and (Test-Path $toolPy))",
        "$ok = $false",
        "if (-not $hasExisting) {",
        f"  & $uv tool install --force --python $pySpec $spec{index_args.replace(', ', ' ')}",
        "  $ok = ($LASTEXITCODE -eq 0)",
        "} else {",
        '  $backupDir = "$toolDir.bak.$(Get-Date -Format \'yyyyMMddHHmmss\').$PID"',
        "  $moved = $false",
        '  try { [System.IO.Directory]::Move($toolDir, $backupDir); $moved = $true } catch { Write-Output "Tool dir locked ($toolDir): $($_.Exception.Message)" }',
        "  if ($moved) {",
        f"    & $uv tool install --force --python $pySpec $spec{index_args.replace(', ', ' ')}",
        "    if ($LASTEXITCODE -eq 0) {",
        "      $ok = $true",
        "      Remove-Item -Recurse -Force $backupDir -ErrorAction SilentlyContinue",
        "    } else {",
        "      Remove-Item -Recurse -Force $toolDir -ErrorAction SilentlyContinue",
        "      if (-not (Test-Path $toolDir) -and (Test-Path $backupDir)) { try { [System.IO.Directory]::Move($backupDir, $toolDir) } catch {} }",
        "      Write-Output 'Upgrade failed; restored previous installation.'",
        "    }",
        "  } else {",
        '    Write-Output "Cannot upgrade Pulla because $toolDir is in use by another process. Existing installation was left intact."',
        "    $ok = $false",
        *(["    & pulla start"] if was_running else []),
        "  }",
        "}",
        *(
            [
                f"if ($ok -and $toolPy -and (Test-Path $toolPy)) {{ & $uv pip install --no-upgrade --python $toolPy{index_args.replace(', ', ' ')} {pkgs_literal.replace(', ', ' ')} }}",
            ]
            if saved_pkgs
            else []
        ),
        *(["if ($ok) { & pulla start }"] if was_running else []),
        "Remove-Item -Force $PSCommandPath -ErrorAction SilentlyContinue",
    ]) + "\r\n"


def _spawn_windows_safe_upgrade(
    *,
    uv_bin: str,
    python_spec: str,
    install_spec: str,
    mirror: str,
    saved_pkgs: list[str],
    was_running: bool,
    log_file: Path,
    env: dict[str, str] | None = None,
) -> Path:
    import tempfile

    log_file.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_script = tempfile.mkstemp(prefix="pulla-upgrade-", suffix=".ps1")
    script_path = Path(raw_script)
    body = _windows_safe_upgrade_ps1(
        uv_bin=uv_bin,
        python_spec=python_spec,
        install_spec=install_spec,
        mirror=mirror,
        saved_pkgs=saved_pkgs,
        was_running=was_running,
        caller_pid=os.getpid(),
    )
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    run_env = dict(os.environ if env is None else env)
    ps_cmd = subprocess.list2cmdline([
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ])
    return _spawn_windows_deferred([ps_cmd], log_file=log_file, env=run_env)


def _spawn_windows_deferred(lines: list[str], *, log_file: Path, env: dict[str, str] | None = None) -> Path:
    """Run deferred commands via a temp .cmd script using ping delay and UTF-8 codepage (safe for non-ASCII paths)."""
    import tempfile

    log_file.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_script = tempfile.mkstemp(prefix="pulla-deferred-", suffix=".cmd")
    script_path = Path(raw_script)
    run_env = dict(os.environ if env is None else env)
    run_env["PULLA_DEFERRED_LOG"] = str(log_file)
    body = [
        "@echo off",
        "chcp 65001 >nul",
        "ping -n 3 127.0.0.1 >nul",
        f"({ ' & '.join(lines) }) >> \"%PULLA_DEFERRED_LOG%\" 2>&1",
        "(goto) 2>nul & del \"%~f0\"",
    ]
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\r\n".join(body) + "\r\n")
    subprocess.Popen(
        ["cmd", "/c", str(script_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=run_env,
        creationflags=(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        ),
    )
    return script_path


def cmd_upgrade(args, home: Path) -> int:
    cfg = load_config(home)
    mode = cfg.get("mode") or "local"
    if mode == "docker":
        pull_cmd, cwd = _docker_compose_cmd(cfg, "pull")
        up_cmd, _ = _docker_compose_cmd(cfg, "up", "-d")
        if subprocess.run(pull_cmd, cwd=cwd).returncode != 0:
            return 1
        return subprocess.run(up_cmd, cwd=cwd).returncode

    was_running = bool((pid := _read_pid(home)) and _pid_alive(pid))
    data_dir = Path(cfg.get("data_dir") or (home / "data")).expanduser().resolve()
    saved_pkgs = _saved_user_packages(data_dir)
    repo = cfg.get("repo") or DEFAULT_REPO
    mirror = args.mirror or cfg.get("mirror") or "auto"
    tag, wheel_url = _resolve_wheel_url(repo, args.version, mirror=mirror)
    uv_bin = shutil.which("uv")
    spec = f"pulla[server,harness] @ {wheel_url}"
    env = dict(os.environ)
    if mirror == "cn":
        env.setdefault("UV_PYTHON_INSTALL_MIRROR", f"{CN_GH_PROXY}https://github.com/astral-sh/python-build-standalone/releases/download")
    if uv_bin:
        python = "3.12"
        if os.name == "nt" and os.environ.get("PROCESSOR_ARCHITEW6432", platform.machine()).upper() == "ARM64":
            python = "cpython-3.12-windows-x86_64-none"
        cmd = [uv_bin, "tool", "install", "--force", "--python", python, spec]
        if mirror == "cn":
            cmd.extend(["--default-index", CN_PYPI_INDEX])
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", spec]
        if mirror == "cn":
            cmd.extend(["-i", CN_PYPI_INDEX])

    print(f"正在升级 Pulla 到 {tag}…")
    if was_running:
        cmd_stop(args, home)

    if os.name == "nt" and uv_bin:
        # Windows locks running pulla.exe / python.exe and fails uv --force halfway if
        # another process has its CWD inside the tool directory. Hand off to a deferred
        # PowerShell script that atomically backs up, rolls back on failure, and falls
        # back to safe in-place uv pip upgrade when the tool directory is externally locked.
        upgrade_log = home / "logs" / "upgrade.log"
        _spawn_windows_safe_upgrade(
            uv_bin=uv_bin,
            python_spec=python,
            install_spec=spec,
            mirror=mirror,
            saved_pkgs=saved_pkgs,
            was_running=was_running,
            log_file=upgrade_log,
            env=env,
        )
        print(f"已将升级任务交由后台执行（Windows 需先释放当前 pulla.exe 文件锁），日志输出到：{upgrade_log}")
        if saved_pkgs:
            print(f"升级后将自动尝试恢复自定义 Python 包：{', '.join(saved_pkgs)}")
        return 0

    res = subprocess.run(cmd, env=env)
    if res.returncode != 0:
        print("升级失败，请检查网络连接或使用 --mirror cn 重试。", file=sys.stderr)
        return res.returncode
    print(f"已升级到 {tag}。")
    if saved_pkgs:
        print(f"正在恢复此前通过设置页安装的自定义 Python 包：{', '.join(saved_pkgs)}…")
        restore_py = _resolve_tool_python(shutil.which("pulla"))
        if uv_bin and restore_py:
            r_cmd = [uv_bin, "pip", "install", "--no-upgrade", "--python", str(restore_py), *saved_pkgs]
            if mirror == "cn":
                r_cmd.extend(["--default-index", CN_PYPI_INDEX])
            if subprocess.run(r_cmd, env=env).returncode != 0:
                print(f"提示：部分自定义包恢复失败，可在启动后通过设置页重新安装：{', '.join(saved_pkgs)}", file=sys.stderr)
        else:
            print(f"提示：升级已重建独立环境，可在设置页重新安装自定义包：{', '.join(saved_pkgs)}")
    if was_running:
        start_args = argparse.Namespace(
            mode=None, host=None, port=None, data=None, foreground=False, open=False, admin=[]
        )
        return cmd_start(start_args, home)
    return 0


def cmd_uninstall(args, home: Path) -> int:
    cfg = load_config(home)
    mode = cfg.get("mode") or "local"
    if mode == "docker":
        compose_raw = cfg.get("compose_dir") or ""
        compose_dir = Path(compose_raw).expanduser().resolve() if compose_raw else None
        has_compose = bool(compose_dir and (compose_dir / "docker-compose.yml").is_file())
        if args.purge:
            target_desc = f"{compose_dir}（含容器、PostgreSQL 数据卷与 data/）以及配置目录 {home}" if has_compose else str(home)
            if not args.yes:
                confirm = input(f"确认彻底销毁 Docker 部署 {target_desc}？输入 yes 确认：").strip().lower()
                if confirm != "yes":
                    print("已取消清理 Docker 数据。")
                    return 0
            if has_compose and compose_dir is not None:
                try:
                    subprocess.run(["docker", "compose", "down", "-v"], cwd=compose_dir)
                except OSError as exc:
                    print(f"提示：跳过 docker compose down（{exc}），继续清理本地文件。", file=sys.stderr)
                shutil.rmtree(compose_dir / "data", ignore_errors=True)
                (compose_dir / ".env").unlink(missing_ok=True)
            if home.exists():
                shutil.rmtree(home, ignore_errors=True)
            print(f"已销毁 Docker 容器、卷并清理配置与密钥：{target_desc}")
        else:
            if has_compose and compose_dir is not None:
                try:
                    subprocess.run(["docker", "compose", "stop"], cwd=compose_dir)
                except OSError as exc:
                    print(f"提示：未能调用 docker compose stop（{exc}）。", file=sys.stderr)
                print(f"已停止 Docker 服务，保留部署目录与数据：{compose_dir}（如需同时销毁容器与数据卷请加 --purge）")
            else:
                print(f"已保留配置目录：{home}")
    else:
        cmd_stop(args, home)
        data_dir = Path(cfg.get("data_dir") or (home / "data")).expanduser().resolve()
        if args.purge:
            if not args.yes:
                confirm = input(f"确认删除所有 Pulla 数据目录（{home} 与 {data_dir}）？输入 yes 确认：").strip().lower()
                if confirm != "yes":
                    print("已取消删除数据目录。")
                    return 0
            shutil.rmtree(data_dir, ignore_errors=True)
            if home.exists():
                shutil.rmtree(home, ignore_errors=True)
            print(f"已清理数据与配置目录：{home}")
        else:
            print(f"已保留数据目录：{data_dir}（如需彻底清理可加 --purge）")

    uv_bin = shutil.which("uv")
    if uv_bin:
        if os.name == "nt":
            uninstall_log = Path(os.environ.get("TEMP") or home) / "pulla-uninstall.log"
            _spawn_windows_deferred([subprocess.list2cmdline([uv_bin, "tool", "uninstall", "pulla"])], log_file=uninstall_log)
            print("已触发后台卸载 pulla 工具（等待释放 pulla.exe 文件锁）。")
        else:
            print("正在卸载 pulla 工具…")
            subprocess.run([uv_bin, "tool", "uninstall", "pulla"])
    else:
        print("如需移除 Python 包，请运行：pip uninstall pulla")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pulla",
        description="Pulla CLI — 管理本地运行或 Docker 容器模式的 Pulla 服务",
    )
    parser.add_argument("-V", "--version", dest="show_version", action="store_true", help="显示当前版本号")
    sub = parser.add_subparsers(dest="command")

    p_start = sub.add_parser("start", help="启动 Pulla 服务")
    p_start.add_argument("-f", "--foreground", action="store_true", help="在前台运行（默认后台守护运行）")
    p_start.add_argument("--mode", choices=["local", "docker"], default=None, help="运行模式")
    p_start.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1）")
    p_start.add_argument("--port", type=int, default=None, help="监听端口（默认 8780）")
    p_start.add_argument("--data", default=None, help="本地数据目录（默认 ~/.pulla/data）")
    p_start.add_argument("--open", action="store_true", help="就绪后自动打开浏览器")
    p_start.add_argument("--no-browser", action="store_true", help="跳过本地浏览器自动安装并禁用浏览器工具")
    p_start.add_argument("--admin", action="append", default=[], help="初始管理员账号（可重复）")

    sub.add_parser("stop", help="停止 Pulla 服务")

    p_restart = sub.add_parser("restart", help="重启 Pulla 服务")
    p_restart.add_argument("-f", "--foreground", action="store_true", help="在前台运行")
    p_restart.add_argument("--mode", choices=["local", "docker"], default=None)
    p_restart.add_argument("--host", default=None)
    p_restart.add_argument("--port", type=int, default=None)
    p_restart.add_argument("--data", default=None)
    p_restart.add_argument("--open", action="store_true")
    p_restart.add_argument("--no-browser", action="store_true")
    p_restart.add_argument("--admin", action="append", default=[])

    sub.add_parser("status", help="查看服务运行状态与健康检查")

    p_logs = sub.add_parser("logs", help="查看服务日志")
    p_logs.add_argument("-f", "--follow", action="store_true", help="持续跟踪输出")
    p_logs.add_argument("-n", "--lines", type=int, default=50, help="初始显示行数（默认 50）")

    sub.add_parser("open", help="在默认浏览器中打开 Pulla")
    sub.add_parser("doctor", help="环境与依赖自检")

    p_browser = sub.add_parser("setup-browser", help="修复或强制重装本地浏览器环境（便携 Node + playwright-core + Chromium）")
    p_browser.add_argument("--force", action="store_true", help="强制重新下载安装")
    p_browser.add_argument("--mirror", choices=["auto", "cn", "global"], default=None, help="下载镜像源")

    p_up = sub.add_parser("upgrade", help="升级 Pulla 到最新版本")
    p_up.add_argument("--version", default=None, help="指定发布版本 tag（如 v0.2.0）")
    p_up.add_argument("--mirror", choices=["auto", "cn", "global"], default=None, help="PyPI 镜像源")

    p_un = sub.add_parser("uninstall", help="停止并卸载 Pulla（默认保留数据目录）")
    p_un.add_argument("--purge", action="store_true", help="同时删除数据与配置目录")
    p_un.add_argument("-y", "--yes", action="store_true", help="跳过确认提示")

    sub.add_parser("version", help="显示当前版本号")
    return parser


def _ensure_utf8_stdio() -> None:
    """Force UTF-8 on non-UTF-8 stdio streams (notably redirected Windows handles)."""
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", None) or "").lower()
        if enc not in {"utf-8", "utf8"} and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.show_version or args.command == "version":
        print(f"pulla {installed_version()}")
        return 0
    if not args.command:
        parser.print_help()
        return 0
    home = pulla_home()
    handlers = {
        "start": cmd_start,
        "stop": cmd_stop,
        "restart": cmd_restart,
        "status": cmd_status,
        "logs": cmd_logs,
        "open": cmd_open,
        "doctor": cmd_doctor,
        "setup-browser": cmd_setup_browser,
        "upgrade": cmd_upgrade,
        "uninstall": cmd_uninstall,
    }
    return handlers[args.command](args, home)


if __name__ == "__main__":
    raise SystemExit(main())
