"""Self-contained local browser environment installer (portable Node + playwright-core + Chromium).

Everything lives under ``~/.pulla/browser`` (override via ``PULLA_HOME``) so it
survives ``pulla upgrade`` and never touches global system packages.
Decision logic (``plan_install``, ``node_archive_spec``, ``is_state_valid``) is
kept pure and side-effect free for unit testing.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

NODE_VERSION = "v22.14.0"
# The Win32 worker uses connectOverCDP(transport) over inherited anonymous pipes.
WINDOWS_PLAYWRIGHT_VERSION = "1.65.1"
PLAYWRIGHT_VERSION = WINDOWS_PLAYWRIGHT_VERSION if sys.platform == "win32" else "1.57.0"
STATE_SCHEMA = 1

NODE_OFFICIAL_BASE = f"https://nodejs.org/dist/{NODE_VERSION}"
NODE_CN_BASE = f"https://npmmirror.com/mirrors/node/{NODE_VERSION}"
CN_NPM_REGISTRY = "https://registry.npmmirror.com"
CN_PLAYWRIGHT_HOST = "https://npmmirror.com/mirrors/playwright"

# Official SHA256 checksums from https://nodejs.org/dist/v22.14.0/SHASUMS256.txt
NODE_ARCHIVES: dict[tuple[str, str], tuple[str, str]] = {
    ("darwin", "arm64"): (
        f"node-{NODE_VERSION}-darwin-arm64.tar.gz",
        "e9404633bc02a5162c5c573b1e2490f5fb44648345d64a958b17e325729a5e42",
    ),
    ("darwin", "x64"): (
        f"node-{NODE_VERSION}-darwin-x64.tar.gz",
        "6698587713ab565a94a360e091df9f6d91c8fadda6d00f0cf6526e9b40bed250",
    ),
    ("linux", "arm64"): (
        f"node-{NODE_VERSION}-linux-arm64.tar.gz",
        "8cf30ff7250f9463b53c18f89c6c606dfda70378215b2c905d0a9a8b08bd45e0",
    ),
    ("linux", "x64"): (
        f"node-{NODE_VERSION}-linux-x64.tar.gz",
        "9d942932535988091034dc94cc5f42b6dc8784d6366df3a36c4c9ccb3996f0c2",
    ),
    ("windows", "x64"): (
        f"node-{NODE_VERSION}-win-x64.zip",
        "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217",
    ),
}


class BrowserInstallError(RuntimeError):
    pass


def browser_root(home: Path | str | None = None, environ=None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve() / "browser"
    env = os.environ if environ is None else environ
    raw = env.get("PULLA_HOME")
    base = Path(raw).expanduser().resolve() if raw else (Path.home() / ".pulla").resolve()
    return base / "browser"


def state_path(home: Path | str | None = None, environ=None) -> Path:
    return browser_root(home, environ) / "state.json"


def portable_node_path(root: Path, *, is_win: bool | None = None) -> Path:
    win = (os.name == "nt") if is_win is None else is_win
    return root / "node" / ("node.exe" if win else "bin/node")


def portable_npm_path(root: Path, *, is_win: bool | None = None) -> Path:
    win = (os.name == "nt") if is_win is None else is_win
    return root / "node" / ("npm.cmd" if win else "bin/npm")


def platform_target(system: str | None = None, machine: str | None = None) -> tuple[str, str] | None:
    sys_raw = (system or platform.system()).strip().lower()
    mach_raw = (machine or platform.machine()).strip().lower()
    if sys_raw.startswith("darwin"):
        os_key = "darwin"
    elif sys_raw.startswith("linux"):
        os_key = "linux"
    elif sys_raw.startswith("win") or sys_raw in {"nt", "msys", "mingw"}:
        os_key = "windows"
    else:
        return None
    if mach_raw in {"arm64", "aarch64"}:
        arch_key = "arm64"
    elif mach_raw in {"x86_64", "amd64", "x64"}:
        arch_key = "x64"
    else:
        return None
    key = (os_key, arch_key)
    return key if key in NODE_ARCHIVES else None


def node_archive_spec(
    system: str | None = None,
    machine: str | None = None,
    *,
    mirror: str = "auto",
) -> dict | None:
    target = platform_target(system, machine)
    if target is None:
        return None
    filename, sha256 = NODE_ARCHIVES[target]
    official_url = f"{NODE_OFFICIAL_BASE}/{filename}"
    cn_url = f"{NODE_CN_BASE}/{filename}"
    use_cn = mirror == "cn"
    return {
        "version": NODE_VERSION,
        "target": target,
        "filename": filename,
        "sha256": sha256,
        "url": cn_url if use_cn else official_url,
        "fallback_url": official_url if use_cn else cn_url,
    }


def read_state(home: Path | str | None = None, environ=None) -> dict:
    path = state_path(home, environ)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(state: dict, home: Path | str | None = None, environ=None) -> Path:
    path = state_path(home, environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": STATE_SCHEMA, **state}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def usable_playwright(path) -> bool:
    package = Path(path) / "package.json"
    if sys.platform != "win32":
        return package.is_file()
    # Inspect the installed module, since a previous setup may have cached
    # a working browser alongside an older Playwright without pipe transport.
    try:
        version = json.loads(package.read_text(encoding="utf-8-sig"))["version"]
        return tuple(map(int, version.split("."))) >= tuple(map(int, WINDOWS_PLAYWRIGHT_VERSION.split(".")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def is_state_valid(state: dict) -> bool:
    if not isinstance(state, dict):
        return False
    node = state.get("node_path")
    pw = state.get("playwright_path")
    chrome = state.get("chrome_path")
    if not (node and pw and chrome):
        return False
    return Path(node).is_file() and usable_playwright(pw) and Path(chrome).is_file()


def find_bundled_chromium(browsers_dir: Path) -> str | None:
    """Locate a Playwright-downloaded Chromium binary under browsers_dir."""
    if not browsers_dir.is_dir():
        return None
    patterns = (
        "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium-*/chrome-linux64/chrome",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-win64/chrome.exe",
        "chromium-*/chrome-win/chrome.exe",
        "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
        "chromium_headless_shell-*/chrome-linux/headless_shell",
        "chromium_headless_shell-*/chrome-headless-shell-mac*/chrome-headless-shell",
        "chromium_headless_shell-*/chrome-mac*/headless_shell",
        "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
    )
    for pattern in patterns:
        matches = sorted(browsers_dir.glob(pattern), reverse=True)
        for match in matches:
            if match.is_file():
                return str(match)
    return None


def plan_install(home: Path | str | None = None, *, environ=None, force: bool = False) -> dict:
    """Pure decision step: inspect state and host environment, return what needs installation."""
    from pulla.browser.local import find_chrome, find_node, find_playwright

    env = dict(os.environ if environ is None else environ)
    if home is not None:
        env["PULLA_HOME"] = str(Path(home).expanduser().resolve())
    root = browser_root(home, env)
    state = read_state(home, env)
    if not force and is_state_valid(state):
        return {
            "ready": True,
            "need_node": False,
            "need_playwright": False,
            "need_chromium": False,
            "node": state["node_path"],
            "playwright": state["playwright_path"],
            "chrome": state["chrome_path"],
            "chrome_source": state.get("chrome_source") or "system",
            "root": str(root),
            "state": state,
        }

    node = None if force else find_node(env)
    pw = None if force else find_playwright(env)
    # Check system Chrome/Edge or previously bundled Chromium.
    chrome = find_chrome(env)
    chrome_source = "system"
    bundled = find_bundled_chromium(root / "browsers")
    if chrome and bundled and Path(chrome).resolve() == Path(bundled).resolve():
        chrome_source = "bundled"
    elif not chrome and bundled:
        chrome = bundled
        chrome_source = "bundled"

    ready = bool(node and pw and chrome)
    return {
        "ready": ready and not force,
        "need_node": force or not node,
        "need_playwright": force or not pw,
        "need_chromium": (not chrome) or (force and chrome_source == "bundled"),
        "node": node,
        "playwright": pw,
        "chrome": chrome,
        "chrome_source": chrome_source,
        "root": str(root),
        "state": state,
    }


def _download_with_sha256(url: str, dest: Path, expected_sha256: str, *, timeout: float = 25.0) -> None:
    hasher = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "pulla-installer"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
            out.write(chunk)
    actual = hasher.hexdigest().lower()
    if actual != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise BrowserInstallError(f"SHA256 校验失败（期望 {expected_sha256[:12]}…，实际 {actual[:12]}…）")


def _extract_stripped_archive(archive: Path, target_dir: Path) -> None:
    """Extract .tar.gz / .tar.xz / .zip stripping the single top-level directory safely."""
    staging = target_dir.parent / (target_dir.name + ".tmp")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    staging_resolved = staging.resolve()

    def _safe_dest(rel_parts: list[str]) -> Path:
        dest = (staging / Path(*rel_parts)).resolve()
        try:
            dest.relative_to(staging_resolved)
        except ValueError as exc:
            raise BrowserInstallError("压缩包包含非法路径") from exc
        return dest

    try:
        name = archive.name.lower()
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
                    if len(parts) <= 1:
                        continue
                    dest = _safe_dest(parts[1:])
                    if info.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as src, dest.open("wb") as out:
                            shutil.copyfileobj(src, out, 256 * 1024)
        else:
            mode = "r:xz" if name.endswith(".tar.xz") else "r:gz"
            with tarfile.open(archive, mode) as tf:
                for member in tf.getmembers():
                    parts = [p for p in member.name.split("/") if p]
                    if len(parts) <= 1:
                        continue
                    dest = _safe_dest(parts[1:])
                    if member.isdir():
                        dest.mkdir(parents=True, exist_ok=True)
                    elif member.issym():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if dest.exists() or dest.is_symlink():
                            dest.unlink()
                        os.symlink(member.linkname, dest)
                    elif member.isfile():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        src = tf.extractfile(member)
                        if src is not None:
                            with src, dest.open("wb") as out:
                                shutil.copyfileobj(src, out, 256 * 1024)
                            try:
                                os.chmod(dest, member.mode & 0o777)
                            except OSError:
                                pass
        if target_dir.exists():
            shutil.rmtree(target_dir)
        staging.rename(target_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _host_reachable(url: str, *, timeout: float = 3.0) -> bool:
    """Quick 3s reachability check: any HTTP status (including 4xx) means network is up."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "pulla-installer"})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, urllib.error.URLError):
        return False


def verify_executable(path: str | Path, *, args: tuple[str, ...] = ("--version",), timeout: float = 5.0) -> tuple[bool, str]:
    """Run a quick --version check to confirm a binary is executable and not corrupted."""
    target = Path(path)
    if not target.is_file():
        return False, "文件不存在"
    try:
        proc = subprocess.run([str(target), *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, f"exit {proc.returncode}"
    first_line = (proc.stdout or proc.stderr or "").strip().splitlines()
    return True, (first_line[0] if first_line else "ok")


def _install_portable_node(root: Path, *, mirror: str, log: Callable[[str], None]) -> Path:
    spec = node_archive_spec(mirror=mirror)
    if spec is None:
        raise BrowserInstallError(f"当前平台（{platform.system()} {platform.machine()}）无预编译便携 Node 包，请手动安装 Node.js")
    if not _host_reachable(spec["url"]) and not _host_reachable(spec["fallback_url"]):
        raise BrowserInstallError("当前网络不可达，无法下载便携 Node")
    log(f"  [1/3] 正在下载便携 Node {spec['version']}（{spec['filename']}）…")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pulla-node-dl-") as tmp:
        archive = Path(tmp) / spec["filename"]
        last_err: Exception | None = None
        for url in (spec["url"], spec["fallback_url"]):
            try:
                _download_with_sha256(url, archive, spec["sha256"])
                last_err = None
                break
            except Exception as exc:
                last_err = exc
        if last_err is not None:
            raise BrowserInstallError(f"下载便携 Node 失败：{last_err}") from last_err
        _extract_stripped_archive(archive, root / "node")
    node_bin = portable_node_path(root)
    if not node_bin.is_file():
        raise BrowserInstallError(f"解压便携 Node 后未找到可执行文件：{node_bin}")
    return node_bin


def _install_playwright_core(
    node_bin: Path,
    root: Path,
    *,
    mirror: str,
    log: Callable[[str], None],
) -> Path:
    p_npm = portable_npm_path(root)
    npm_bin = str(p_npm) if p_npm.is_file() else (shutil.which("npm") or "")
    if not npm_bin:
        # Try sibling npm next to detected node_bin
        sibling = node_bin.parent / ("npm.cmd" if os.name == "nt" else "npm")
        if sibling.is_file():
            npm_bin = str(sibling)
    if not npm_bin:
        raise BrowserInstallError("未找到 npm，无法安装 playwright-core")

    official_npm = "https://registry.npmjs.org"
    use_cn_npm = mirror == "cn"
    if use_cn_npm and not _host_reachable(CN_NPM_REGISTRY):
        if _host_reachable(official_npm):
            use_cn_npm = False
        else:
            raise BrowserInstallError(f"当前网络不可达（{CN_NPM_REGISTRY} / {official_npm}），无法安装 playwright-core")
    elif not use_cn_npm and not _host_reachable(official_npm):
        raise BrowserInstallError(f"当前网络不可达（{official_npm}），无法安装 playwright-core")
    log(f"  [2/3] 正在安装 playwright-core@{PLAYWRIGHT_VERSION} 到 {root}…")
    root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PATH"] = str(node_bin.parent) + os.pathsep + env.get("PATH", "")
    cmd = [
        npm_bin,
        "install",
        "--prefix",
        str(root),
        "--no-save",
        "--ignore-scripts",
        f"playwright-core@{PLAYWRIGHT_VERSION}",
    ]
    if use_cn_npm:
        cmd.extend(["--registry", CN_NPM_REGISTRY])
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=240)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise BrowserInstallError(f"安装 playwright-core 失败：{tail[-1] if tail else proc.returncode}")
    pw_dir = root / "node_modules" / "playwright-core"
    if not usable_playwright(pw_dir):
        raise BrowserInstallError(f"未找到可用的 playwright-core@{PLAYWRIGHT_VERSION}")
    return pw_dir


def _install_chromium(
    node_bin: Path,
    pw_dir: Path,
    root: Path,
    *,
    mirror: str,
    force: bool = False,
    log: Callable[[str], None],
) -> str:
    browsers_dir = root / "browsers"
    browsers_dir.mkdir(parents=True, exist_ok=True)
    cli_js = pw_dir / "cli.js"
    if not cli_js.is_file():
        raise BrowserInstallError(f"未找到 playwright CLI：{cli_js}")
    official_pw = "https://cdn.playwright.dev"
    use_cn_pw = mirror == "cn"
    if use_cn_pw and not _host_reachable(CN_PLAYWRIGHT_HOST):
        if _host_reachable(official_pw):
            use_cn_pw = False
        else:
            raise BrowserInstallError(f"当前网络不可达（{CN_PLAYWRIGHT_HOST} / {official_pw}），无法下载内置 Chromium")
    elif not use_cn_pw and not _host_reachable(official_pw):
        raise BrowserInstallError(f"当前网络不可达（{official_pw}），无法下载内置 Chromium")
    log(f"  [3/3] 未检测到系统 Chrome/Edge，正在下载内置 Chromium 到 {browsers_dir}（约 170 MB，请稍候）…")
    env = dict(os.environ)
    env["PATH"] = str(node_bin.parent) + os.pathsep + env.get("PATH", "")
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
    if use_cn_pw:
        env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST", CN_PLAYWRIGHT_HOST)
    cmd = [str(node_bin), str(cli_js), "install", "chromium", "--no-shell"]
    if force:
        cmd.append("--force")
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        hint = "（Linux 服务器可能需要运行 npx playwright install-deps chromium 安装系统共享库）" if sys.platform.startswith("linux") else ""
        raise BrowserInstallError(f"下载 Chromium 失败：{tail[-1] if tail else proc.returncode}{hint}")
    exe = find_bundled_chromium(browsers_dir)
    if not exe:
        raise BrowserInstallError(f"Chromium 下载完成但未在 {browsers_dir} 找到可执行文件")
    return exe


def ensure_browser_env(
    home: Path | str | None = None,
    *,
    mirror: str = "auto",
    force: bool = False,
    environ=None,
    log: Callable[[str], None] = print,
) -> dict:
    """Idempotently ensure Node + playwright-core + Chrome/Chromium are ready for local mode.

    Never raises on install errors when called by ``pulla start`` — returns
    ``{"ok": False, "error": "..."}`` so the server can still start with graceful degradation.
    """
    env = dict(os.environ if environ is None else environ)
    if str(env.get("PULLA_BROWSER", "")).strip().lower() in {"off", "0", "false", "none"}:
        return {"ok": False, "skipped": True, "reason": "disabled"}

    try:
        plan = plan_install(home, environ=env, force=force)
        root = Path(plan["root"])
        if plan["ready"] and not force:
            # Ensure state.json exists even when components were pre-installed on host.
            if not is_state_valid(plan.get("state") or {}):
                state = {
                    "node_path": plan["node"],
                    "node_version": NODE_VERSION if str(plan["node"]).startswith(str(root)) else "system",
                    "playwright_path": plan["playwright"],
                    "playwright_version": PLAYWRIGHT_VERSION,
                    "chrome_path": plan["chrome"],
                    "chrome_source": plan["chrome_source"],
                    "browsers_dir": str(root / "browsers"),
                }
                write_state(state, home, env)
            else:
                state = plan["state"]
            return {"ok": True, "skipped": True, "state": state}

        log("正在准备本地浏览器运行环境（仅首次启动耗时较长，后续启动毫秒级跳过；可用 --no-browser 跳过）…")
        node_path = plan["node"]
        if plan["need_node"]:
            node_path = str(_install_portable_node(root, mirror=mirror, log=log))
        else:
            log(f"  [1/3] 复用已有 Node：{node_path}")

        pw_path = plan["playwright"]
        if plan["need_playwright"]:
            pw_path = str(_install_playwright_core(Path(node_path), root, mirror=mirror, log=log))
        else:
            log(f"  [2/3] 复用已有 playwright-core：{pw_path}")

        chrome_path = plan["chrome"]
        chrome_source = plan["chrome_source"]
        if plan["need_chromium"] or not chrome_path:
            chrome_path = _install_chromium(Path(node_path), Path(pw_path), root, mirror=mirror, force=force, log=log)
            chrome_source = "bundled"
        else:
            log(f"  [3/3] 复用已有浏览器（{chrome_source}）：{chrome_path}")

        state = {
            "node_path": node_path,
            "node_version": NODE_VERSION if str(node_path).startswith(str(root)) else "system",
            "playwright_path": pw_path,
            "playwright_version": PLAYWRIGHT_VERSION,
            "chrome_path": chrome_path,
            "chrome_source": chrome_source,
            "browsers_dir": str(root / "browsers"),
        }
        write_state(state, home, env)
        log("本地浏览器运行环境已就绪。")
        return {"ok": True, "skipped": False, "state": state}
    except Exception as exc:
        log(f"提示：本地浏览器环境准备未完成（{exc}），Pulla 将继续启动（浏览器工具暂不可用，可稍后运行 pulla setup-browser 重试）。")
        return {"ok": False, "skipped": False, "error": str(exc)}
