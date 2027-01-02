"""Share executable installations, leaving login PATHs, dotfiles and credentials behind."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading


_BUSYBOX_FRP = "FRP-6354-g5f09fb446"
_BUSYBOX_RELEASE = "busybox-w32-FRP-6354"
_BUSYBOX_ARCHIVES = {
    "amd64": (
        f"busybox-w64u-{_BUSYBOX_FRP}.exe",
        "36b266923fc5765b42f5f981319f39568498fba60b53ccf26e8fc1e575e2a9a9",
    ),
    "arm64": (
        f"busybox-w64a-{_BUSYBOX_FRP}.exe",
        "ef426a4967f0a4657343242e85c290a8fb3272c6145c230439c587a0a97f9969",
    ),
    "x86": (
        f"busybox-w32-{_BUSYBOX_FRP}.exe",
        "1aa736a5334eb74a3342b74a5cd6e66297cdba6ca6d890e83e7b46afa5b9ce5c",
    ),
}


def linux_bwrap():
    # A distribution install may have a required AppArmor profile. On other
    # hosts the harness wheel supplies the binary, including on upgrades.
    if os.access("/usr/bin/bwrap", os.X_OK):
        return "/usr/bin/bwrap"
    try:
        from bubblewrap_bin import bwrap_path
        return str(bwrap_path())
    except (ImportError, OSError, RuntimeError) as exc:
        raise RuntimeError("缺少 Linux bubblewrap，请安装发行版软件包（Ubuntu/Debian 可运行 sudo apt-get install -y bubblewrap）。") from exc


def ensure_windows_git(home: Path, mirror: str):
    """Use installed Git first. Publish a verified portable copy only after extraction."""
    from pulla.sdkhost.env import _detect_windows_git_bash
    if _detect_windows_git_bash({**os.environ, "PULLA_HOME": str(home)}):
        return
    from pulla.browser.install import _download_with_sha256
    from pulla.cli import CN_GH_PROXY

    url = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/PortableGit-2.56.1.2-64-bit.7z.exe"
    sha = "61c3b2828a05e801c8b0f70abfd6df3d8af8c25dfd117d96aadb28f6f326f391"
    tools = home / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tools) as tmp:
        archive = Path(tmp) / "PortableGit.7z.exe"
        staged = Path(tmp) / "git"
        if mirror == "cn":
            try:
                _download_with_sha256(CN_GH_PROXY + url, archive, sha)
            except (OSError, RuntimeError):
                _download_with_sha256(url, archive, sha)
        else:
            _download_with_sha256(url, archive, sha)
        subprocess.run([str(archive), "-y", f"-o{staged}"], check=True, timeout=120,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        if not (staged / "bin/bash.exe").is_file() or not (staged / "usr/bin/msys-2.0.dll").is_file():
            raise RuntimeError("便携 Git 解压不完整")
        staged.rename(tools / "git")


def detect_windows_busybox(env: dict | None = None) -> str | None:
    env = os.environ if env is None else env
    explicit = env.get("PULLA_WINDOWS_SANDBOX_SHELL")
    if explicit and Path(explicit).is_file():
        return explicit
    candidates = []
    if env.get("PULLA_HOME"):
        candidates.append(Path(env["PULLA_HOME"]).expanduser() / "tools/busybox/busybox.exe")
    candidates.append(Path.home() / ".pulla/tools/busybox/busybox.exe")
    local_app = env.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
    candidates.append(Path(local_app) / "pulla/tools/busybox/busybox.exe")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    for name in ("busybox", "busybox64u"):
        found = shutil.which(name, path=env.get("PATH") or env.get("Path"))
        if found and Path(found).is_file():
            return found
    return None


def ensure_windows_busybox(home: Path | None = None) -> Path:
    """Provide a native Win32 POSIX shell so Windows AppContainers avoid MSYS2."""
    existing = detect_windows_busybox(os.environ)
    if existing:
        return Path(existing).resolve()
    from pulla.browser.install import _download_with_sha256

    mach = platform.machine().strip().lower()
    if mach in {"arm64", "aarch64"}:
        arch = "arm64"
    elif mach in {"x86", "i386", "i686"}:
        arch = "x86"
    else:
        arch = "amd64"
    filename, sha = _BUSYBOX_ARCHIVES[arch]
    gh_url = f"https://github.com/pulla-ai/pulla/releases/download/{_BUSYBOX_RELEASE}/{filename}"
    upstream_url = f"https://frippery.org/files/busybox/{filename}"
    urls = [gh_url, upstream_url]
    mirror = str(os.environ.get("PULLA_MIRROR") or "").strip().lower()
    if not mirror:
        try:
            from pulla.cli import CN_GH_PROXY, load_config
            mirror = str(load_config().get("mirror") or "").strip().lower()
        except Exception:
            CN_GH_PROXY = "https://gh-proxy.com/"
    else:
        from pulla.cli import CN_GH_PROXY
    if mirror == "cn":
        urls.insert(0, CN_GH_PROXY + gh_url)

    base = Path(home) if home is not None else (Path.home() / ".pulla")
    target_dir = base / "tools/busybox"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "busybox.exe"
    if target.is_file():
        return target.resolve()
    staged = target_dir / f".busybox-{os.getpid()}-{threading.get_ident()}.tmp"
    last_exc = None
    try:
        for url in urls:
            try:
                _download_with_sha256(url, staged, sha)
                break
            except (OSError, RuntimeError) as exc:
                last_exc = exc
        else:
            raise last_exc
        if not target.is_file():
            try:
                staged.replace(target)
            except OSError:
                if not target.is_file():
                    raise
    finally:
        staged.unlink(missing_ok=True)
    return target.resolve()


def windows_bash():
    from pulla.sdkhost.env import _detect_windows_git_bash

    bash = _detect_windows_git_bash(os.environ)
    if not bash:
        raise RuntimeError("Git Bash 未就绪，请检查网络后重启 Pulla 自动重试。")
    return Path(bash).resolve()


def windows_env(home):
    root = Path(os.environ["SYSTEMROOT"])
    paths = [Path(sys.executable).parent, Path(sys.base_prefix), root / "System32", root,
             root / "System32/WindowsPowerShell/v1.0"]
    env = {k: os.environ[k] for k in ("PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ}
    env.update(SYSTEMROOT=str(root), SystemRoot=str(root), WINDIR=str(root),
               COMSPEC=str(root / "System32/cmd.exe"),
               PATHEXT=".COM;.EXE;.BAT;.CMD", PATH=os.pathsep.join(map(str, paths)), USERPROFILE=str(home),
               LOCALAPPDATA=str(home / "AppData/Local"), APPDATA=str(home / "AppData/Roaming"),
               HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):])
    return env


def software_paths(env):
    """Only recognize known distribution layouts. Never grant the parent of an arbitrary PATH entry."""
    roots = []
    paths = env["PATH"].split(os.pathsep)

    def include(root, folder, binary):
        directory = root / folder
        if root.resolve() == root and (directory / binary).is_file():
            roots.append(root)
            paths.append(str(directory))

    # uv's default per-user install sits next to unrelated personal scripts.
    # Grant the binary alone, never the entire .local/bin directory.
    uv = Path.home() / ".local/bin" / ("uv.exe" if os.name == "nt" else "uv")
    if uv.is_file() and uv.resolve() == uv:
        roots.append(uv)
        paths.append(str(uv.parent))

    if os.name == "nt":
        bash = windows_bash()
        git = bash.parents[1]
        if git.name.lower() == "usr":
            git = git.parent
        if not (git / "usr/bin/msys-2.0.dll").is_file() or git == Path.home() or git == git.parent:
            raise RuntimeError("未识别 Git for Windows 安装目录，请重新运行 install.ps1")
        busybox = ensure_windows_busybox()
        roots.extend((busybox, busybox.parent, git))
        paths[:0] = [str(busybox.parent), str(git / "cmd"), str(git / "mingw64/bin"), str(git / "usr/bin")]
        env["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash)
        env["PULLA_WINDOWS_SANDBOX_SHELL"] = str(busybox)
        # Program Files software is readable by standard AppContainers without changing its ACL.
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
            if key not in env:
                continue
            base = Path(env[key])
            for item in os.environ.get("PATH", "").split(os.pathsep):
                entry = Path(item)
                if entry.is_relative_to(base) and entry.resolve().is_relative_to(base) and entry.is_dir():
                    paths.append(str(entry))
            for pattern, exe in (("nodejs", "node"), ("Go/bin", "go"), ("Java/*/bin", "java"),
                                 ("dotnet", "dotnet"), ("LibreOffice/program", "soffice")):
                for directory in base.glob(pattern):
                    if (directory / (exe + ".exe")).is_file():
                        paths.append(str(directory))
    else:
        for root, exe in (("/usr/local/go", "go"), ("/opt/go", "go"), ("/opt/gradle", "gradle"),
                          ("/opt/node", "node"), ("/opt/libreoffice", "soffice")):
            include(Path(root), "bin", exe)
        if sys.platform == "darwin":
            include(Path("/Applications/LibreOffice.app"), "Contents/MacOS", "soffice")
            for jdk in Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home"):
                include(jdk, "bin", "java")
        # NVM installations live under the login home. Expose only the active version.
        versions = Path.home() / ".nvm/versions/node"
        for item in os.environ.get("PATH", "").split(os.pathsep):
            folder = Path(item)
            if folder.name == "bin" and folder.parent.parent == versions and re.fullmatch(r"v\d+\.\d+\.\d+", folder.parent.name):
                include(folder.parent, "bin", "node")
                break
    env["PATH"] = os.pathsep.join(dict.fromkeys(paths))
    return roots
