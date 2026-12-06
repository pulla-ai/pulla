"""Approved file access handles; Docker uses persistent session-scoped grants.

Never crosses account boundaries,
and never accesses secrets, config, browser profiles, or database files.
"""

from __future__ import annotations

import secrets
import shutil
from pathlib import Path

from pulla.accounts.paths import account_sessions_dir, account_shared_dir

MAX_COPY_BYTES = 20 * 1024 * 1024
MAX_READ_BYTES = 32 * 1024
MAX_DIR_ENTRIES = 100
_HIDDEN_TOP = frozenset({".pulla", ".git"})


def _safe_subpath(root: Path, rel: str) -> Path:
    root = root.resolve()
    cleaned = (rel or "").strip().lstrip("/")
    if not cleaned:
        return root
    if "\x00" in cleaned or ".." in Path(cleaned).parts:
        raise ValueError("路径不能包含 .. 或非法字符")
    target = (root / cleaned).resolve()
    if target != root and root not in target.parents:
        raise ValueError("路径超出授权范围")
    return target


class SessionFileGrantBox:
    """In-memory per-turn grant registry for RequestFileAccess / InspectGrantedFiles / CopyGrantedFile."""

    def __init__(self, *, data_dir: Path, session_store, actor: str, workspace, access=None) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.session_store = session_store
        self.actor = actor
        self.workspace_root = Path(workspace.root if hasattr(workspace, "root") else workspace).resolve()
        self._grants: dict[str, dict] = {}
        self.access = access

    def _allowed_session_roots(self) -> tuple[Path, Path]:
        return (
            account_sessions_dir(self.data_dir, self.actor).resolve(),
            (self.data_dir / "sessions").resolve(),
        )

    def _find_session(self, source: str) -> dict:
        sessions = self.session_store.list(self.actor)
        for item in sessions:
            if item.get("id") == source or item.get("title") == source:
                return item
        raise ValueError(f"找不到本人名下的会话「{source}」")

    def request_access(self, *, source: str, path: str = "", reason: str = "", mode: str = "read") -> dict:
        if self.access is not None:
            target, mode = self.access.requested(dict(source=source, path=path, mode=mode))
            if not self.access.permitted(target, mode):
                raise ValueError("尚未获得该目录授权，请等待用户批准")
            token = secrets.token_urlsafe(16)
            self._grants[token] = {"kind": "container", "path": target, "mode": mode}
            return {"grant": token, "path": target, "mode": mode,
                    "note": "已授权，可直接使用 Read/Glob/Grep/Bash 操作此范围，无须复制到当前会话。"}
        src = (source or "").strip()
        if not src:
            raise ValueError("缺少 source（可填 personal、sessions，或本人会话 ID/标题）")
        if src == "sessions":
            items = [
                {
                    "id": item.get("id"),
                    "title": item.get("title") or "未命名对话",
                    "updated_at": item.get("updated_at"),
                }
                for item in self.session_store.list(self.actor)
            ]
            token = secrets.token_urlsafe(16)
            self._grants[token] = {"kind": "sessions", "items": items, "label": "本人会话目录"}
            return {
                "grant": token,
                "kind": "sessions",
                "count": len(items),
                "sessions": items[:MAX_DIR_ENTRIES],
                "note": "仅本轮有效，只含标题与编号，不含正文。",
            }

        if src == "personal":
            base = account_shared_dir(self.data_dir, self.actor).resolve()
            base.mkdir(parents=True, exist_ok=True)
            label = "个人共享资料库"
        else:
            item = self._find_session(src)
            ws = Path(item.get("workspace") or "").resolve()
            acct_sessions, legacy_sessions = self._allowed_session_roots()
            if acct_sessions not in ws.parents and legacy_sessions not in ws.parents:
                raise ValueError("目标会话工作目录不在允许的账号范围内")
            if not ws.is_dir():
                raise ValueError("目标会话目录不存在")
            base = ws
            label = f"会话「{item.get('title') or item.get('id')}」"

        target = _safe_subpath(base, path)
        if not target.exists():
            raise ValueError(f"授权范围内不存在：{path or '/'}")
        token = secrets.token_urlsafe(16)
        self._grants[token] = {
            "kind": "file" if target.is_file() else "dir",
            "root": target,
            "label": label,
            "rel": (path or "").strip("/"),
        }
        return {
            "grant": token,
            "kind": self._grants[token]["kind"],
            "source": label,
            "path": (path or "").strip("/") or "/",
            "reason": (reason or "").strip(),
            "note": "已获本轮只读授权；可用 InspectGrantedFiles 浏览读取，用 CopyGrantedFile 复制到当前会话 imports/。",
        }

    def inspect(self, *, grant: str, path: str = "", offset: int = 0) -> dict:
        entry = self._grants.get((grant or "").strip())
        if not entry:
            raise ValueError("无效或未授权的 grant，请先调用 RequestFileAccess")
        if entry["kind"] == "container":
            from pulla.container.files import ContainerFiles
            import posixpath
            target = self.access.resolve(posixpath.join(entry["path"], path))
            if not self.access.permitted(target):
                raise ValueError("目录授权已撤销")
            files = ContainerFiles(self.data_dir, self.actor)
            meta = files.call('stat', path=target)
            return files.call('list' if meta['kind'] == 'dir' else 'preview', path=target, offset=offset)
        offset = max(0, int(offset or 0))
        if entry["kind"] == "sessions":
            items = entry["items"]
            page = items[offset : offset + MAX_DIR_ENTRIES]
            return {
                "kind": "sessions",
                "total": len(items),
                "offset": offset,
                "next_offset": offset + len(page) if offset + len(page) < len(items) else None,
                "items": page,
            }
        root: Path = entry["root"]
        if entry["kind"] == "file":
            if (path or "").strip("/"):
                raise ValueError("该授权针对单个文件，path 请留空")
            target = root
        else:
            target = _safe_subpath(root, path)
        if not target.exists():
            raise ValueError("文件或目录不存在")
        if target.is_dir():
            children = []
            for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if child.name in _HIDDEN_TOP:
                    continue
                try:
                    stat = child.stat()
                except OSError:
                    continue
                children.append(
                    {
                        "name": child.name,
                        "path": str(child.relative_to(root)),
                        "kind": "dir" if child.is_dir() else "file",
                        "size": 0 if child.is_dir() else stat.st_size,
                    }
                )
            page = children[offset : offset + MAX_DIR_ENTRIES]
            return {
                "kind": "dir",
                "source": entry["label"],
                "total": len(children),
                "offset": offset,
                "next_offset": offset + len(page) if offset + len(page) < len(children) else None,
                "entries": page,
            }
        size = target.stat().st_size
        with target.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(MAX_READ_BYTES)
        if b"\x00" in chunk:
            return {
                "kind": "file",
                "binary": True,
                "name": target.name,
                "size": size,
                "note": "这是二进制文件，可用 CopyGrantedFile 复制到当前会话 imports/ 后用工具处理。",
            }
        text = chunk.decode("utf-8", errors="replace")
        next_off = offset + len(chunk) if offset + len(chunk) < size else None
        return {
            "kind": "file",
            "binary": False,
            "name": target.name,
            "size": size,
            "offset": offset,
            "next_offset": next_off,
            "text": text,
        }

    def copy_to_workspace(self, *, grant: str, path: str = "") -> dict:
        entry = self._grants.get((grant or "").strip())
        if not entry or entry["kind"] == "sessions":
            raise ValueError("无效的 grant 或该授权不含文件，请先通过 RequestFileAccess 获取文件授权")
        if entry["kind"] == "container":
            from pulla.container.files import ContainerFiles
            import posixpath
            target = self.access.resolve(posixpath.join(entry["path"], path))
            if not self.access.permitted(target):
                raise ValueError("目录授权已撤销")
            return ContainerFiles(self.data_dir, self.actor).call('copy', source=target,
                destination=self.access.cwd + '/imports/' + posixpath.basename(target), conflict='keep')
        root: Path = entry["root"]
        if entry["kind"] == "file":
            if (path or "").strip("/"):
                raise ValueError("该授权针对单个文件，path 请留空")
            target = root
        else:
            if not (path or "").strip("/"):
                raise ValueError("请指定要复制的相对文件路径")
            target = _safe_subpath(root, path)
        if not target.is_file():
            raise ValueError("只能复制单个普通文件")
        size = target.stat().st_size
        if size > MAX_COPY_BYTES:
            raise ValueError(f"文件超过单次复制上限（{MAX_COPY_BYTES // (1024 * 1024)} MB）")
        imports = self.workspace_root / "imports"
        imports.mkdir(parents=True, exist_ok=True)
        dest = imports / target.name
        if dest.exists():
            stem, suffix = target.stem, target.suffix
            idx = 1
            while dest.exists():
                dest = imports / f"{stem}-{idx}{suffix}"
                idx += 1
        shutil.copy2(target, dest)
        rel = str(dest.relative_to(self.workspace_root))
        return {"ok": True, "path": rel, "size": size, "source": entry["label"]}
