"""Local-mode runtime environment inspection and safe Python package management."""

from __future__ import annotations

import importlib.metadata
import logging
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pulla.container.docker import ContainerError, validate_python_specs
from pulla.container.egress import outlet
from pulla.container.local_sandbox import sandbox_command, sandbox_status, tool_env


def package_dir(data_dir, actor):
    from pulla.accounts.paths import actor_dirname
    root = Path(data_dir).resolve() / "sdk-state" / "local" / actor_dirname(actor) / "packages"
    if root.resolve() != root:
        raise ContainerError("账号依赖目录不能是链接")
    return root


def status(data_dir: Path | str, actor: str, *, sessions=None) -> dict:
    """Return local host runtime metadata and per-account disk usage."""
    root = Path(data_dir).resolve()
    from pulla.accounts.usage import disk_breakdown
    disk = disk_breakdown(root, actor, sessions=sessions)
    return {
        "mode": "local",
        "state": "running",
        "state_label": "本地运行中",
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": f"{platform.system()} {platform.machine()}".strip(),
        "data_dir": str(root),
        "uv_available": bool(shutil.which("uv")),
        "disk": disk,
    }


def python_packages(data_dir: Path | str, actor: str) -> dict:
    """The account overlay takes precedence over read-only runtime packages."""
    from itertools import chain
    root = package_dir(data_dir, actor)
    seen: dict[str, dict] = {}
    overlay = importlib.metadata.distributions(path=[str(root)])
    for dist in chain(overlay, importlib.metadata.distributions()):
        name = (dist.metadata.get("Name") or getattr(dist, "name", "") or "").strip()
        if not name:
            continue
        norm = re.sub(r"[-_.]+", "-", name).lower()
        if norm in seen:
            continue
        seen[norm] = {
            "name": name,
            "version": str(dist.version or ""),
            "user": Path(dist.locate_file("")).resolve() == root,
        }
    packages = sorted(seen.values(), key=lambda item: item["name"].lower())
    user_count = sum(1 for item in packages if item["user"])
    state, reason = sandbox_status()
    return {
        "mode": "local",
        "available": state == "ok",
        "running": state == "ok",
        "reason": reason,
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "packages": packages,
        "user_count": user_count,
        "total_count": len(packages),
    }


def install_python_packages(data_dir: Path | str, packages, actor: str) -> dict:
    """Install validated PEP-508 packages into this account’s library."""
    specs = validate_python_specs(packages)
    # Only the account's shell loads this overlay. The service never adds
    # it to sys.path, so the same dependency can safely have another version.
    root = package_dir(data_dir, actor)
    state, reason = sandbox_status()
    if state != "ok":
        raise ContainerError(reason)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    uv_bin = shutil.which("uv")
    cmd = ([str(Path(uv_bin).resolve()), "pip", "install", "--python", sys.executable] if uv_bin
           else [sys.executable, "-m", "pip", "install", "--upgrade"])
    cmd.extend(["--target", str(root), *specs])
    # Source builds execute third-party code. Give them only the package target
    # and a fresh build directory, never the account home or server credentials.
    try:
        with tempfile.TemporaryDirectory(dir=root.parent) as work:
            import certifi
            env = tool_env(work)
            env.update(SSL_CERT_FILE=certifi.where(), PIP_CERT=certifi.where(), UV_CACHE_DIR=work + "/cache",
                       UV_NO_CONFIG="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
            read = [Path(cmd[0]).resolve(), Path(certifi.where())]
            if sys.platform == "win32":
                read.extend([Path(sys.prefix), Path(sys.base_prefix)])
            with outlet(env) as endpoint:
                argv = sandbox_command(cmd, writable=[root, Path(work)], read=read, network=True,
                                       allow_lan=True, outlet=endpoint)
                proc = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, errors="replace", timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise ContainerError("安装 Python 包超时（300 秒），请检查网络连接或镜像配置") from exc
    except OSError as exc:
        raise ContainerError(f"无法启动包安装工具：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        logging.getLogger(__name__).warning("install_python_packages failed (%s): %s", proc.returncode, " | ".join(detail[-12:]))
        text = " ".join(detail).lower()
        if any(x in text for x in ("compiler", "gcc", "clang", "visual c++", "rustc")):
            raise ContainerError("安装 Python 包失败，缺少编译工具，请选择提供预编译包的版本或安装对应工具链")
        if any(x in text for x in ("connect", "timed out", "certificate", "dns", "network")):
            raise ContainerError("无法连接 Python 包源，请检查网络、证书和镜像配置")
        tail = detail[-1][:220] if detail else f"exit {proc.returncode}"
        raise ContainerError(f"安装 Python 包失败，请检查包名和版本是否适配当前 Python。{tail}")
    result = python_packages(data_dir, actor)
    result["installed"] = specs
    return result
