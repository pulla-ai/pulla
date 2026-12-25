"""Account directory layout. This module is the single owner of the layout.

    <data>/accounts/<actor_dirname>/
        .actor                  original account name (utf-8), for listing
        shared/                 account library, kept across sessions,
                                available in every session as ./shared
        sessions/<session_id>/  one session's working directory
        browser/                persistent Browser Profile (login state)
        config/env.json         account environment variables (0600)

Other modules (browser, DockerRuntime) import these helpers; the signatures
are stable. Every helper is pure (no I/O) unless ``create=True`` is passed,
except ``ensure_account`` which always creates the tree.

Account names may contain Chinese, spaces or upper case. A name that is
already a safe lowercase slug (``[a-z0-9][a-z0-9_-]{0,63}``, e.g. ``admin``)
is used as-is. Anything else becomes ``_<ascii-slug>.<sha256[:16]>``; the
leading underscore can never appear in a plain name, so the two forms never
collide, and the hash keeps case-insensitive file systems (macOS) apart.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

ACCOUNTS_DIR = "accounts"
SHARED_DIR = "shared"
SESSIONS_DIR = "sessions"
BROWSER_DIR = "browser"
CONFIG_DIR = "config"
ENV_FILE = "env.json"
ACTOR_FILE = ".actor"

_PLAIN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def actor_dirname(actor: str) -> str:
    """Stable, file-system-safe directory name for an account name."""
    text = " ".join(str(actor or "").split())
    if not text:
        raise ValueError("缺少账号名")
    if _PLAIN.fullmatch(text) and not (os.name == "nt" and Path(text).is_reserved()):
        return text
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"_{slug}.{digest}" if slug else f"_{digest}"


def _session_name(session_id: str) -> str:
    text = str(session_id or "").strip()
    if not _SESSION_ID.fullmatch(text):
        raise ValueError("会话编号不合法")
    return text


def _mk(path: Path, create: bool, mode: int = 0o755) -> Path:
    if path.resolve() != path:
        raise ValueError("账号目录不能是链接")
    if create:
        path.mkdir(parents=True, exist_ok=True)
        try:
            path.chmod(mode)
        except OSError:
            pass
    return path


def accounts_root(data_dir) -> Path:
    return Path(data_dir).resolve() / ACCOUNTS_DIR


def account_root(data_dir, actor: str, *, create: bool = False) -> Path:
    root = accounts_root(data_dir) / actor_dirname(actor)
    if create:
        _mk(root, True, 0o700)
        marker = root / ACTOR_FILE
        if not marker.exists():
            marker.write_text(" ".join(str(actor).split()), encoding="utf-8")
    return root


def account_shared_dir(data_dir, actor: str, *, create: bool = False) -> Path:
    return _mk(account_root(data_dir, actor, create=create) / SHARED_DIR, create)


def account_sessions_dir(data_dir, actor: str, *, create: bool = False) -> Path:
    return _mk(account_root(data_dir, actor, create=create) / SESSIONS_DIR, create)


def account_session_dir(data_dir, actor: str, session_id: str, *, create: bool = False) -> Path:
    return _mk(account_sessions_dir(data_dir, actor, create=create) / _session_name(session_id), create)


def account_browser_dir(data_dir, actor: str, *, create: bool = False) -> Path:
    """Persistent Browser Profile for the account (cookies / enterprise logins)."""
    return _mk(account_root(data_dir, actor, create=create) / BROWSER_DIR, create, 0o700)


def account_config_dir(data_dir, actor: str, *, create: bool = False) -> Path:
    return _mk(account_root(data_dir, actor, create=create) / CONFIG_DIR, create, 0o700)


def account_env_path(data_dir, actor: str, *, create: bool = False) -> Path:
    """JSON object {NAME: value} of account environment variables. File mode 0600."""
    return account_config_dir(data_dir, actor, create=create) / ENV_FILE


def ensure_account(data_dir, actor: str) -> Path:
    """Create the whole account tree and return its root."""
    root = account_root(data_dir, actor, create=True)
    account_shared_dir(data_dir, actor, create=True)
    account_sessions_dir(data_dir, actor, create=True)
    account_browser_dir(data_dir, actor, create=True)
    account_config_dir(data_dir, actor, create=True)
    return root


def account_actor(root: Path) -> str | None:
    """Original account name stored in an account root, if any."""
    try:
        return (Path(root) / ACTOR_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def session_account_root(workspace) -> Path | None:
    """If ``workspace`` is accounts/<actor>/sessions/<id>, return accounts/<actor>."""
    path = Path(workspace)
    try:
        path = path.resolve()
    except OSError:
        return None
    parent = path.parent
    if parent.name == SESSIONS_DIR and parent.parent.parent.name == ACCOUNTS_DIR:
        return parent.parent
    return None


def legacy_session_dir(data_dir, session_id: str) -> Path:
    """Pre-accounts layout: <data>/sessions/<session_id>."""
    return Path(data_dir).resolve() / SESSIONS_DIR / _session_name(session_id)


def dir_usage(path) -> tuple[int, int]:
    """(file count, total bytes) under ``path`` without following symlinks."""
    files = size = 0
    root = Path(path)
    if not root.is_dir():
        return 0, 0
    for base, dirs, names in os.walk(root, followlinks=False):
        for name in names:
            full = os.path.join(base, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            files += 1
            size += st.st_size
    return files, size


def removable_session_dir(path, data_dir, legacy_base=None) -> bool:
    """True only for accounts/<actor>/sessions/<id> (or legacy <data>/sessions/<id>).

    Deleting a session must never touch shared/, browser/, config/ or anything
    outside the data directory.
    """
    try:
        root = Path(path).resolve()
    except OSError:
        return False
    account = session_account_root(root)
    if account is not None and account.parent == accounts_root(data_dir):
        return True
    base = Path(legacy_base).resolve() if legacy_base else Path(data_dir).resolve() / SESSIONS_DIR
    return root.parent == base and root != base
