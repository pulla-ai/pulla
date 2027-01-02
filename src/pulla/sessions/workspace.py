"""Session-relative uploads and deliveries, with an alias for the account library."""

from __future__ import annotations

import hashlib
import os
import tempfile
import shutil
from pathlib import Path

from pulla.accounts.paths import SHARED_DIR, session_account_root

RESERVED = {".pulla"}
MAX_TEXT_READ = 8 * 1024 * 1024
MAX_FILE = 64 * 1024 * 1024
MAX_UPLOAD = 256 * 1024 * 1024
SHARED_MOUNT = SHARED_DIR


def _legacy_redirect(root: Path) -> Path:
    """Old rows may still point at <data>/sessions/<id>; follow the migrated copy."""
    if root.exists() or root.parent.name != "sessions":
        return root
    accounts = root.parent.parent / "accounts"
    if not accounts.is_dir():
        return root
    found = [p for p in accounts.glob(f"*/sessions/{root.name}") if p.is_dir()]
    return found[0].resolve() if len(found) == 1 else root


class WorkspaceError(ValueError):
    pass


class Workspace:
    def __init__(self, root):
        raw = Path(root).absolute()
        if raw.is_symlink() or (os.name == "nt" and raw.resolve() != raw) or (raw / ".pulla").resolve() != raw.resolve() / ".pulla":
            raise WorkspaceError("工作目录和运行目录不能是链接")
        self.root = _legacy_redirect(raw.resolve())
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".pulla").mkdir(parents=True, exist_ok=True)
        self.shared: Path | None = None
        account = session_account_root(self.root)
        if account is not None:
            shared = account / SHARED_DIR
            if shared.resolve() != shared:
                raise WorkspaceError("资料库不能是链接")
            shared.mkdir(parents=True, exist_ok=True)
            link = self.root / SHARED_MOUNT
            link_target = os.path.join("..", "..", SHARED_DIR)
            if link.is_symlink() and os.name == "nt":
                if os.readlink(link) == f"../../{SHARED_DIR}":
                    # Rebuild legacy forward-slash links safely, falling back to the direct shared path
                    # when the current process lacks symlink privileges (non-admin, developer mode off).
                    tmp_link = self.root / f".{SHARED_MOUNT}.relink-{os.getpid()}"
                    try:
                        tmp_link.unlink(missing_ok=True)
                        os.symlink(link_target, tmp_link, target_is_directory=True)
                        link.unlink()
                        os.rename(tmp_link, link)
                    except OSError:
                        try:
                            tmp_link.unlink(missing_ok=True)
                        except OSError:
                            pass
                        # Old installations may now run without symlink privileges.
                        # Use the known account directory, never follow the broken link.
                        if link.is_symlink() and os.readlink(link) == f"../../{SHARED_DIR}":
                            self.shared = shared
                            return
            if not link.exists() and not link.is_symlink():
                try:
                    os.symlink(link_target, link, target_is_directory=True)
                except OSError:
                    # Windows can disallow symlinks for non-admin users.
                    if os.name == "nt" and not link.exists():
                        self.shared = shared
            # A real folder called shared/ inside the session wins over the mount.
            if link.is_symlink():
                if link.resolve() != shared:
                    raise WorkspaceError("资料库链接无效")
                self.shared = shared

    def _shared_target(self, parts) -> Path | None:
        if self.shared is None or not parts or parts[0] != SHARED_MOUNT:
            return None
        target = self.shared.joinpath(*parts[1:]).resolve() if len(parts) > 1 else self.shared
        if target != self.shared and self.shared not in target.parents:
            raise WorkspaceError("不能走出账号共享资料库")
        return target

    def in_shared(self, path: Path) -> bool:
        if self.shared is None:
            return False
        path = Path(path).resolve()
        return path == self.shared or self.shared in path.parents

    def _rel(self, path: Path) -> str:
        if self.in_shared(path):
            inner = Path(path).resolve().relative_to(self.shared).as_posix()
            return SHARED_MOUNT if inner == "." else f"{SHARED_MOUNT}/{inner}"
        return Path(path).relative_to(self.root).as_posix()

    def _writable(self, path: Path) -> None:
        if self.shared and path == self.shared:
            raise WorkspaceError("不能操作资料库根目录")

    def resolve(self, rel: str, *, exist_ok=True) -> Path:
        text = (rel or "").strip().lstrip("/")
        if not text or text in {".", ".."}:
            raise WorkspaceError("请给出工作目录内的相对路径")
        parts = Path(text).parts
        if os.name == "nt" and (Path(text).anchor or ":" in text or Path(text).is_reserved()):
            raise WorkspaceError("请使用工作目录内的本地相对路径")
        if ".." in parts:
            raise WorkspaceError("请使用工作目录内的相对路径")
        if parts and parts[0] in RESERVED:
            # writing/reading reserved top-level is blocked for user tools; internal code uses raw paths
            raise WorkspaceError("不能直接改「.pulla」目录，那是系统放技能副本的地方")
        shared = self._shared_target(parts)
        if shared is not None:
            if not exist_ok and not shared.exists():
                raise WorkspaceError(f"没有这个文件：{text}")
            return shared
        target = (self.root / text).resolve()
        if target != self.root and self.root not in target.parents:
            raise WorkspaceError("不能走出本会话工作目录")
        if target == self.root:
            raise WorkspaceError("请给出工作目录内的相对路径")
        if not exist_ok and not target.exists():
            raise WorkspaceError(f"没有这个文件：{text}")
        return target

    def skill_draft_path(self, name: str) -> Path:
        return self.resolve(f"skills/{name}/SKILL.md")

    def materialized_skill_path(self, name: str) -> Path:
        target = self.root / ".pulla" / "skills" / name / "SKILL.md"
        if target.resolve() != target:
            raise WorkspaceError("技能目录不能包含链接")
        return target

    def list(self, subdir: str = "") -> list[dict]:
        base = self.root
        if subdir:
            base = self.resolve(subdir)
            if not base.exists():
                raise WorkspaceError(f"没有这个目录：{subdir}")
            if not base.is_dir():
                raise WorkspaceError("那是文件，不是目录")
        items = []
        entries = {p.name: p for p in base.iterdir()}
        if base == self.root and self.shared is not None:
            # A Windows account may have a usable library but no physical link.
            entries[SHARED_MOUNT] = self.shared
        for path in sorted(entries.values(), key=lambda p: p.name):
            if path.name.startswith("."):
                continue
            if base == self.root and path.name == SHARED_MOUNT and self.shared is not None:
                # Show the library mount only once it has something in it.
                if not any(not c.name.startswith(".") for c in self.shared.iterdir()):
                    continue
                rel = SHARED_MOUNT
            elif path.is_symlink():
                continue
            else:
                rel = self._rel(path)
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            item = {
                "path": rel,
                "name": path.name,
                "kind": "dir" if path.is_dir() else "file",
                "size": stat.st_size if path.is_file() else 0,
                "modified": stat.st_mtime,
            }
            if self.shared is not None and (rel == SHARED_MOUNT or rel.startswith(SHARED_MOUNT + "/")):
                item["shared"] = True
            items.append(item)
        return items

    def read(self, rel: str) -> dict:
        path = self.resolve(rel)
        if not path.exists() or not path.is_file():
            raise WorkspaceError(f"没有这个文件：{rel}")
        if path.stat().st_size > MAX_TEXT_READ:
            raise WorkspaceError("文件太大，无法直接预览，请下载查看")
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"path": Path(rel).as_posix(), "binary": True, "size": len(data)}
        return {"path": self._rel(path), "text": text, "size": len(data)}

    def download(self, rel: str) -> tuple[bytes, str]:
        path = self.resolve(rel)
        if not path.exists() or not path.is_file():
            raise WorkspaceError(f"没有这个文件：{rel}")
        if path.stat().st_size > MAX_UPLOAD:
            raise WorkspaceError("文件太大，读不了")
        return path.read_bytes(), path.name

    def write(self, rel: str, content, *, mkdir=True) -> dict:
        path = self.resolve(rel)
        self._writable(path)
        if path.exists() and path.is_dir():
            raise WorkspaceError("那是目录，不能当文件写")
        data = content if isinstance(content, bytes) else str(content).encode("utf-8")
        if len(data) > MAX_FILE:
            raise WorkspaceError("文件太大，写不了")
        if mkdir:
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {"path": self._rel(path), "size": len(data)}

    def import_original(self, filename: str, data: bytes, sha: str) -> dict:
        """Publish complete originals exclusively. An edited working copy belongs to the user."""
        if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != sha:
            raise WorkspaceError("归档原件大小或校验值不符")
        directory = self.resolve("imports")
        self._writable(directory)
        if directory != self.root / "imports":
            raise WorkspaceError("请使用会话内的 imports 文件夹，不能使用链接")
        directory.mkdir(exist_ok=True)
        name = Path(filename).name or sha
        stem = f"{sha[:12]}-{Path(name).stem}"
        suffix = Path(name).suffix
        # Reserve space for numeric suffixes on filesystems with a 255-byte name limit.
        if len(suffix.encode()) > 100:
            suffix = ""
        stem = stem.encode()[:240 - len(suffix.encode())].decode(errors="ignore")
        temporary = None
        try:
            for n in range(1, 10000):
                path = directory / (stem + (f" ({n})" if n > 1 else "") + suffix)
                if path.is_symlink():
                    continue
                if path.exists():
                    if path.is_file() and path.stat().st_size == len(data):
                        with path.open("rb") as source:
                            if hashlib.file_digest(source, "sha256").hexdigest() == sha:
                                return {"path": self._rel(path), "size": len(data), "reused": True}
                    continue
                if temporary is None:
                    fd, temporary = tempfile.mkstemp(prefix=".import-", dir=directory)
                    with os.fdopen(fd, "wb") as out:
                        out.write(data)
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    continue
                return {"path": self._rel(path), "size": len(data), "reused": False}
            raise WorkspaceError("同名文件过多，请整理 imports 文件夹")
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)

    def put(self, rel: str, data: bytes) -> dict:
        return self.write(rel, data)

    def put_stream(self, rel, stream, size):
        """Composer uploads use the same size limit without buffering in RAM."""
        path = self.resolve(rel)
        self._writable(path)
        if size is None or size < 0 or size > MAX_UPLOAD:
            raise WorkspaceError('单个文件最大支持 256 MB')
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            original = path
            for n in range(2, 10000):
                path = original.with_name(f'{original.stem} ({n}){original.suffix}')
                if not path.exists(): break
            else: raise WorkspaceError('同名文件过多，请换一个文件名')
        fd, temporary = tempfile.mkstemp(prefix='.upload-', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as out:
                left = size
                while left:
                    chunk = stream.read(min(left, 1024 * 1024))
                    if not chunk: raise WorkspaceError('上传中断，请重试')
                    out.write(chunk)
                    left -= len(chunk)
            # Exclusive creation prevents another simultaneous upload being lost.
            os.link(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return {'path': self._rel(path), 'size': size}

    def delete(self, rel: str) -> dict:
        path = self.resolve(rel)
        self._writable(path)
        if path == self.root:
            raise WorkspaceError("不能删除工作目录本身")
        if not path.exists():
            raise WorkspaceError(f"没有这个文件：{rel}")
        if path.is_dir():
            shutil.rmtree(path)
            kind = "dir"
        else:
            path.unlink()
            kind = "file"
        return {"ok": True, "path": self._rel(path), "kind": kind}

    def draft_skills(self) -> dict[str, str]:
        root = self.root / "skills"
        found = {}
        if root.is_symlink() or not root.is_dir():
            return found
        for child in root.iterdir():
            skill = child / "SKILL.md"
            if skill.resolve().is_relative_to(self.root) and child.is_dir() and skill.is_file():
                found[child.name] = skill.read_text(encoding="utf-8")
        return found
