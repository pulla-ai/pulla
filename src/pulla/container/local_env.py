"""Local-mode runtime environment inspection and safe Python package management."""

from __future__ import annotations

import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from pulla.container.docker import ContainerError, validate_python_specs

_PKG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")

_CORE_PROTECTED_PACKAGES = frozenset({
    "pulla",
    "starlette",
    "uvicorn",
    "cryptography",
    "pyyaml",
    "python-multipart",
    "websockets",
    "claude-agent-sdk",
    "anyio",
    "httpx",
    "httpcore",
    "h11",
    "pydantic",
    "pydantic-core",
    "psycopg",
    "psycopg-binary",
    "psycopg-pool",
    "pip",
    "setuptools",
    "wheel",
    "uv",
    "cffi",
    "sniffio",
    "idna",
    "certifi",
    "click",
    "typing-extensions",
})


def _protected_packages() -> set[str]:
    protected = set(_CORE_PROTECTED_PACKAGES)
    try:
        reqs = importlib.metadata.requires("pulla") or []
    except importlib.metadata.PackageNotFoundError:
        reqs = []
    for req in reqs:
        head = req.split(";", 1)[0].strip()
        if head:
            protected.add(_normalize_pkg_name(head))
    return protected


def _normalize_pkg_name(spec: str) -> str:
    match = _PKG_NAME_RE.match(spec.strip())
    if not match:
        return spec.strip().lower()
    return re.sub(r"[-_.]+", "-", match.group(0)).lower()


def _user_pkgs_file(data_dir: Path) -> Path:
    return Path(data_dir) / "local-user-packages.json"


def _load_user_pkgs(data_dir: Path) -> set[str]:
    path = _user_pkgs_file(data_dir)
    if not path.is_file():
        return set()
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(items, list):
        return set()
    return {_normalize_pkg_name(str(item)) for item in items if isinstance(item, str) and item.strip()}


def _save_user_pkgs(data_dir: Path, names: set[str]) -> None:
    path = _user_pkgs_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(names), ensure_ascii=False, indent=2), encoding="utf-8")


def status(data_dir: Path | str, actor: str, *, sessions=None) -> dict:
    """Return local host runtime metadata and per-account disk usage."""
    root = Path(data_dir).resolve()
    disk = None
    try:
        from pulla.accounts.usage import account_usage

        disk = account_usage(root, actor, sessions=sessions)
    except Exception:
        disk = None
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


def python_packages(data_dir: Path | str) -> dict:
    """List installed packages in the active Pulla Python environment."""
    user_set = _load_user_pkgs(Path(data_dir))
    seen: dict[str, dict] = {}
    for dist in importlib.metadata.distributions():
        name = (dist.metadata.get("Name") or getattr(dist, "name", "") or "").strip()
        if not name:
            continue
        norm = _normalize_pkg_name(name)
        if norm in seen:
            continue
        seen[norm] = {
            "name": name,
            "version": str(dist.version or ""),
            "user": norm in user_set,
        }
    packages = sorted(seen.values(), key=lambda item: item["name"].lower())
    user_count = sum(1 for item in packages if item["user"])
    return {
        "mode": "local",
        "available": True,
        "running": True,
        "reason": "",
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "packages": packages,
        "user_count": user_count,
        "total_count": len(packages),
    }


def install_python_packages(data_dir: Path | str, packages) -> dict:
    """Install validated PEP-508 packages into the active local Pulla environment."""
    specs = validate_python_specs(packages)
    protected = _protected_packages()
    for spec in specs:
        norm = _normalize_pkg_name(spec)
        if norm in protected:
            raise ValueError(
                f"不允许在本地模式修改 Pulla 核心依赖（{spec}）；如需自定义系统级依赖请切换到 Docker 模式"
            )
    uv_bin = shutil.which("uv")
    if uv_bin:
        cmd = [uv_bin, "pip", "install", "--no-upgrade", "--python", sys.executable, *specs]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade-strategy", "only-if-needed", *specs]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise ContainerError("安装 Python 包超时（300 秒），请检查网络连接或镜像配置") from exc
    except OSError as exc:
        raise ContainerError(f"无法启动包安装工具：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit {proc.returncode}"
        raise ContainerError(f"安装 Python 包失败：{tail}")
    root = Path(data_dir)
    user_set = _load_user_pkgs(root)
    for spec in specs:
        user_set.add(_normalize_pkg_name(spec))
    _save_user_pkgs(root, user_set)
    result = python_packages(root)
    result["installed"] = specs
    return result
