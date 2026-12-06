"""Folder skills: SKILL.md plus references/ and helper files.

ZIP import/export and shallow Git import. Every path is normalised and checked
so nothing escapes the skill folder; sizes and counts are capped. Executable
scripts are skipped (skills are guidance documents, not code that runs).
"""

from __future__ import annotations

import io
import ipaddress
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

MAX_FILES = 200
MAX_FILE_BYTES = 1 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_BYTES = 10 * 1024 * 1024
MAX_CLONE_BYTES = 50 * 1024 * 1024
CLONE_TIMEOUT = 60

SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".exe", ".bin", ".ps1", ".bat", ".cmd", ".rb", ".pl", ".php", ".so", ".dylib", ".dll"}
IGNORED_PARTS = {".git", "__MACOSX", "node_modules", "__pycache__", ".DS_Store"}
SKILL_FILE = "SKILL.md"
TEXT_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".tsv", ".toml", ".ini", ".xml", ".html", ".htm", ".css", ".sql", ".rst", ".tex", ".svg"}


class BundleError(ValueError):
    pass


def clean_path(raw: str) -> str:
    """Return a safe relative posix path inside a skill folder or raise."""
    text = (raw or "").replace("\\", "/").strip()
    if not text or "\x00" in text:
        raise BundleError("文件路径为空或不合法")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise BundleError(f"不允许绝对路径：{raw}")
    parts = [p for p in text.split("/") if p not in {"", "."}]
    if not parts or any(p == ".." for p in parts):
        raise BundleError(f"不允许跳出技能目录：{raw}")
    if any(len(p) > 120 for p in parts) or len(parts) > 8:
        raise BundleError(f"路径太长或层级太深：{raw}")
    return "/".join(parts)


def is_script(path: str, data: bytes) -> bool:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in SCRIPT_SUFFIXES:
        return True
    return data[:2] == b"#!"


def is_text(path: str, data: bytes) -> bool:
    if PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES:
        try:
            data.decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    if b"\x00" in data[:4096]:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _ignored(path: str) -> bool:
    return any(part in IGNORED_PARTS or part.startswith("._") for part in path.split("/"))


def normalize_files(raw: dict[str, bytes]) -> tuple[str, dict[str, bytes], list[dict]]:
    """Pick the skill root (folder holding SKILL.md) and return (skill_md, helpers, skipped)."""
    files: dict[str, bytes] = {}
    skipped: list[dict] = []
    for path, data in raw.items():
        safe = clean_path(path)
        if _ignored(safe):
            continue
        files[safe] = data
    roots = sorted({str(PurePosixPath(p).parent) for p in files if PurePosixPath(p).name == SKILL_FILE}, key=len)
    if not roots:
        raise BundleError("没找到 SKILL.md，文件夹型技能必须在根目录放一份 SKILL.md")
    shallow = [r for r in roots if r.count("/") == roots[0].count("/")]
    if len(shallow) > 1:
        raise BundleError("包里有多份同层的 SKILL.md，请指定子目录：" + "、".join(shallow[:5]))
    root = roots[0]
    prefix = "" if root == "." else root + "/"
    body_bytes = files[prefix + SKILL_FILE]
    try:
        body = body_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError("SKILL.md 必须是 UTF-8 文本") from exc
    helpers: dict[str, bytes] = {}
    total = len(body_bytes)
    for path, data in sorted(files.items()):
        if not path.startswith(prefix) or path == prefix + SKILL_FILE:
            continue
        rel = path[len(prefix):]
        if is_script(rel, data):
            skipped.append({"path": rel, "reason": "可执行脚本，技能只收说明和资料"})
            continue
        if len(data) > MAX_FILE_BYTES:
            skipped.append({"path": rel, "reason": f"单个文件超过 {MAX_FILE_BYTES // 1024} KB"})
            continue
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise BundleError(f"技能文件总大小超过 {MAX_TOTAL_BYTES // (1024 * 1024)} MB")
        helpers[rel] = data
        if len(helpers) > MAX_FILES:
            raise BundleError(f"辅助文件超过 {MAX_FILES} 个")
    return body, helpers, skipped


def read_zip(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise BundleError(f"ZIP 超过 {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise BundleError("不是有效的 ZIP 文件") from exc
    out: dict[str, bytes] = {}
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_FILES * 3:
            raise BundleError("ZIP 里的条目太多")
        for info in infos:
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                continue  # never follow links inside an archive
            path = clean_path(info.filename)
            if _ignored(path):
                continue
            if info.file_size > MAX_FILE_BYTES * 4:
                raise BundleError(f"ZIP 里的文件太大：{path}")
            total += info.file_size
            if total > MAX_TOTAL_BYTES * 2:
                raise BundleError("ZIP 解压后太大")
            with archive.open(info) as handle:
                chunk = handle.read(MAX_FILE_BYTES * 4 + 1)
            if len(chunk) > MAX_FILE_BYTES * 4:
                raise BundleError(f"ZIP 里的文件太大：{path}")
            out[path] = chunk
    return out


def write_zip(name: str, body: str, files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{name}/{SKILL_FILE}", body.encode("utf-8"))
        for path, data in sorted(files.items()):
            archive.writestr(f"{name}/{clean_path(path)}", data)
    return buffer.getvalue()


def read_folder(root: Path) -> dict[str, bytes]:
    root = root.resolve()
    out: dict[str, bytes] = {}
    total = 0
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in IGNORED_PARTS and not Path(current, d).is_symlink()]
        for fname in names:
            full = Path(current, fname)
            if full.is_symlink() or not full.is_file():
                continue
            resolved = full.resolve()
            if root not in resolved.parents:
                continue
            rel = resolved.relative_to(root).as_posix()
            if _ignored(rel):
                continue
            size = full.stat().st_size
            if size > MAX_FILE_BYTES * 4:
                continue
            total += size
            if total > MAX_TOTAL_BYTES * 2 or len(out) > MAX_FILES * 3:
                raise BundleError("仓库里的技能目录太大")
            out[rel] = full.read_bytes()
    return out


def check_git_url(url: str) -> str:
    text = (url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.hostname:
        raise BundleError("只支持 https:// 开头的 Git 地址")
    if parsed.username or parsed.password:
        raise BundleError("Git 地址里不要带账号或令牌")
    host = parsed.hostname
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BundleError(f"解析不到 Git 主机：{host}") from exc
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            raise BundleError("不允许从本机或链路本地地址拉取")
    return text


def _dir_size(path: Path) -> int:
    total = 0
    for current, _dirs, names in os.walk(path):
        for fname in names:
            try:
                total += os.lstat(os.path.join(current, fname)).st_size
            except OSError:
                pass
    return total


def clone_skill(url: str, *, ref: str = "", subdir: str = "", runner=None) -> dict[str, bytes]:
    """Shallow clone into a temp dir with protocol, size and time limits, then read the skill folder."""
    url = check_git_url(url)
    if ref and not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", ref):
        raise BundleError("分支或标签名不合法")
    sub = clean_path(subdir) if (subdir or "").strip() else ""
    tmp = Path(tempfile.mkdtemp(prefix="pulla-skill-git-"))
    dest = tmp / "repo"
    try:
        cmd = [
            "git",
            "-c", "protocol.allow=never",
            "-c", "protocol.https.allow=always",
            "-c", "core.symlinks=false",
            "-c", "core.hooksPath=/dev/null",
            "-c", "credential.helper=",
            "clone", "--depth", "1", "--single-branch", "--no-tags", "--quiet",
        ]
        if ref:
            cmd += ["--branch", ref]
        cmd += ["--", url, str(dest)]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/bin/echo",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_LFS_SKIP_SMUDGE": "1",
        }
        if runner is not None:
            runner(cmd, env, dest)
        else:
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            started = time.monotonic()
            while proc.poll() is None:
                if time.monotonic() - started > CLONE_TIMEOUT:
                    proc.kill()
                    raise BundleError("拉取 Git 仓库超时")
                if dest.exists() and _dir_size(dest) > MAX_CLONE_BYTES:
                    proc.kill()
                    raise BundleError(f"仓库超过 {MAX_CLONE_BYTES // (1024 * 1024)} MB，请改用 ZIP 或指定更小的仓库")
                time.sleep(0.3)
            if proc.returncode != 0:
                err = (proc.stderr.read() or b"").decode("utf-8", "replace") if proc.stderr else ""
                first = err.strip().splitlines()[-1] if err.strip() else ""
                raise BundleError("拉取 Git 仓库失败" + (f"：{first[:160]}" if first else ""))
        root = dest / sub if sub else dest
        root = root.resolve()
        if root != dest.resolve() and dest.resolve() not in root.parents:
            raise BundleError("子目录不能跳出仓库")
        if not root.is_dir():
            raise BundleError(f"仓库里没有这个子目录：{sub}")
        return read_folder(root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9-]+", "-", (value or "").strip().lower()).strip("-")
    text = re.sub(r"-{2,}", "-", text)
    if text and not text[0].isalpha():
        text = "skill-" + text
    return text[:63].rstrip("-")
