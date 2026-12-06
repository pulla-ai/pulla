"""「我的文件」: the account library (shared/) and a per-session overview."""

from __future__ import annotations

import shutil
from pathlib import Path

from pulla.accounts.paths import (
    account_root,
    account_session_dir,
    account_shared_dir,
    actor_dirname,
    ensure_account,
)
from pulla.accounts.usage import attach_container_layer, disk_breakdown, visible_usage
from pulla.sessions.workspace import MAX_FILE, Workspace, WorkspaceError


class SharedLibrary(Workspace):
    """Path-safe file operations rooted at accounts/<actor>/shared."""

    def __init__(self, root):  # noqa: D401 — deliberately skips Workspace's .pulla / mount setup
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.shared = None

    def mkdir(self, rel: str) -> dict:
        path = self.resolve(rel)
        if path.exists() and not path.is_dir():
            raise WorkspaceError("同名文件已存在")
        path.mkdir(parents=True, exist_ok=True)
        return {"path": path.relative_to(self.root).as_posix(), "kind": "dir"}


class AccountFiles:
    def __init__(self, data_dir, sessions):
        self.data_dir = Path(data_dir).resolve()
        self.sessions = sessions

    def library(self, actor: str) -> SharedLibrary:
        ensure_account(self.data_dir, actor)
        return SharedLibrary(account_shared_dir(self.data_dir, actor))

    def overview(self, actor: str) -> dict:
        ensure_account(self.data_dir, actor)
        rows = []
        for item in self.sessions.list(actor):
            sid = item.get("id")
            if not sid:
                continue
            path = Path(item.get("workspace") or account_session_dir(self.data_dir, actor, sid))
            if not path.exists():
                try:
                    path = account_session_dir(self.data_dir, actor, sid)
                except ValueError:
                    continue
            files, size = visible_usage(path)
            rows.append(
                {
                    "id": sid,
                    "title": item.get("title") or "未命名会话",
                    "updated_at": item.get("updated_at"),
                    "files": files,
                    "bytes": size,
                    "in_account": _inside(path, account_root(self.data_dir, actor)),
                }
            )
        usage = attach_container_layer(
            self.data_dir, actor, disk_breakdown(self.data_dir, actor, sessions=self.sessions)
        )
        return {
            "account_dir": actor_dirname(actor),
            "shared": usage["shared"],
            "sessions": rows,
            "sessions_total": usage["sessions_total"],
            "browser_state": usage["browser_state"],
            "browser_cache": usage["browser_cache"],
            "browser": usage["browser_state"],  # alias: 登录态 only, never the whole profile
            "env_cache": usage["env_cache"],
            "container": {"bytes": usage["container_bytes"]},
            "total": usage["total"],
            "max_file": MAX_FILE,
        }

    def list(self, actor: str, subdir: str = "") -> list[dict]:
        return self.library(actor).list(subdir)

    def read(self, actor: str, rel: str) -> dict:
        return self.library(actor).read(rel)

    def download(self, actor: str, rel: str) -> tuple[bytes, str]:
        return self.library(actor).download(rel)

    def write(self, actor: str, rel: str, data: bytes) -> dict:
        if len(data) > MAX_FILE:
            raise ValueError("文件太大")
        return self.library(actor).put(rel, data)

    def mkdir(self, actor: str, rel: str) -> dict:
        return self.library(actor).mkdir(rel)

    def delete(self, actor: str, rel: str) -> dict:
        return self.library(actor).delete(rel)

    def import_from_session(self, actor: str, session_id: str, rel: str, dest: str = "") -> dict:
        """Copy a session file (or folder) into the account library."""
        workspace = self.sessions.workspace(actor, session_id)  # raises Missing for other accounts
        source = workspace.resolve(rel, exist_ok=False)
        if workspace.in_shared(source):
            raise WorkspaceError("这已经在共享资料库里了")
        library = self.library(actor)
        target = library.resolve(dest or source.name)
        if target.exists():
            raise WorkspaceError(f"资料库里已有同名文件：{library._rel(target)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(".pulla"))
        else:
            if source.stat().st_size > MAX_FILE:
                raise WorkspaceError("文件太大")
            shutil.copy2(source, target)
        return {"path": library._rel(target), "kind": "dir" if target.is_dir() else "file"}


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


