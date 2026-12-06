"""Unified disk-usage categories for 「我的文件」 and 「云电脑」.

Categories (same names on both surfaces):

    共享资料库     accounts/<actor>/shared/
    会话文件       accounts/<actor>/sessions/<id>/  (visible files only)
    浏览器登录态   cookies / passwords / site storage / our storage.json
    浏览器缓存     Chrome caches, models, CRLs, and other profile bulk
    环境缓存       sdk-state/docker plus leftover account files (.pulla, config)
    容器层         container writable layer (added by the container API)
    合计           sum of the above
"""

from __future__ import annotations

from pathlib import Path

from pulla.accounts.paths import (
    BROWSER_DIR,
    SESSIONS_DIR,
    SHARED_DIR,
    account_browser_dir,
    account_root,
    account_session_dir,
    account_sessions_dir,
    account_shared_dir,
    actor_dirname,
    dir_usage,
    ensure_account,
)

# Login state at accounts/<actor>/browser/ (not inside the Chrome user-data dir).
_BROWSER_ROOT_STATE = {"storage.json", "tabs.json"}

# Chrome user-data-dir files that hold profile / login configuration.
_USER_DATA_STATE = {"Local State"}

# Files and folders inside a Chrome profile (Default, Profile N, …) that are
# actually cookies, passwords, or site storage — not caches or models.
_PROFILE_STATE = {
    "Account Web Data",
    "Accounts",
    "Affiliation Database",
    "ClientCertificates",
    "Cookies",
    "Device Bound Sessions",
    "Extension Cookies",
    "Extension State",
    "File System",
    "IndexedDB",
    "Local Extension Settings",
    "Local Storage",
    "Login Data",
    "Login Data For Account",
    "Network",
    "Network Persistent State",
    "Preferences",
    "Secure Preferences",
    "Session Storage",
    "Sessions",
    "Sessions_Encrypted",
    "Storage",
    "Sync Data",
    "Sync Extension Settings",
    "Trust Tokens",
    "Web Data",
    "WebStorage",
    "blob_storage",
    "databases",
}


def _zero() -> dict:
    return {"files": 0, "bytes": 0}


def _add(left: dict, right: tuple[int, int] | dict) -> dict:
    if isinstance(right, dict):
        files, size = int(right.get("files") or 0), int(right.get("bytes") or 0)
    else:
        files, size = right
    return {"files": left["files"] + files, "bytes": left["bytes"] + size}


def _entry_usage(path: Path) -> tuple[int, int]:
    if path.is_symlink() or path.is_file():
        try:
            return 1, path.lstat().st_size
        except OSError:
            return 0, 0
    if path.is_dir():
        return dir_usage(path)
    return 0, 0


def _base_name(name: str) -> str:
    for suffix in ("-journal", "-wal"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _is_chrome_profile(name: str) -> bool:
    return name == "Default" or name.startswith("Profile ") or name in {"Guest Profile", "System Profile"}


def visible_usage(path: Path) -> tuple[int, int]:
    """Usage of a session folder, ignoring .pulla (skill copies) and the shared/ mount."""
    files = size = 0
    if not path.is_dir():
        return 0, 0
    for child in path.iterdir():
        if child.name.startswith(".") or child.is_symlink():
            continue
        if child.is_dir():
            f, s = dir_usage(child)
            files += f
            size += s
        else:
            files += 1
            try:
                size += child.stat().st_size
            except OSError:
                pass
    return files, size


def _service_worker_split(path: Path) -> tuple[dict, dict]:
    """Registrations count as login/site state; CacheStorage is cache."""
    state, cache = _zero(), _zero()
    if not path.is_dir():
        return _add(state, _entry_usage(path)), cache
    for child in path.iterdir():
        used = _entry_usage(child)
        if child.name == "CacheStorage":
            cache = _add(cache, used)
        else:
            state = _add(state, used)
    return state, cache


def _profile_split(path: Path) -> tuple[dict, dict]:
    state, cache = _zero(), _zero()
    if not path.is_dir():
        return state, _add(cache, _entry_usage(path))
    for child in path.iterdir():
        name = child.name
        if name == "Service Worker":
            sw_state, sw_cache = _service_worker_split(child)
            state = _add(state, sw_state)
            cache = _add(cache, sw_cache)
            continue
        used = _entry_usage(child)
        if _base_name(name) in _PROFILE_STATE:
            state = _add(state, used)
        else:
            cache = _add(cache, used)
    return state, cache


def browser_usage(browser_dir) -> tuple[dict, dict]:
    """Split a Browser Profile tree into (登录态, 缓存).

    Login state is an allowlist: cookies, passwords, site storage, and Pulla's
    own storage.json / tabs.json. Everything else under browser/ (Chrome
    caches, component CRX, revocation lists, models, history, extensions,
    scratch) is 浏览器缓存, so a 50+ MB user-data dir is not labelled 登录态.
    """
    state, cache = _zero(), _zero()
    root = Path(browser_dir)
    if not root.exists():
        return state, cache
    if not root.is_dir():
        return state, _add(cache, _entry_usage(root))
    for child in root.iterdir():
        name = child.name
        if name in _BROWSER_ROOT_STATE:
            state = _add(state, _entry_usage(child))
            continue
        if name != "profile" or not child.is_dir() or child.is_symlink():
            cache = _add(cache, _entry_usage(child))
            continue
        for item in child.iterdir():
            if item.name in _USER_DATA_STATE:
                state = _add(state, _entry_usage(item))
            elif _is_chrome_profile(item.name):
                p_state, p_cache = _profile_split(item)
                state = _add(state, p_state)
                cache = _add(cache, p_cache)
            else:
                cache = _add(cache, _entry_usage(item))
    return state, cache


def _session_paths(data_dir, actor: str, sessions=None) -> list[Path]:
    paths: list[Path] = []
    if sessions is not None:
        for item in sessions.list(actor):
            sid = item.get("id")
            if not sid:
                continue
            path = Path(item.get("workspace") or account_session_dir(data_dir, actor, sid))
            if not path.exists():
                try:
                    path = account_session_dir(data_dir, actor, sid)
                except ValueError:
                    continue
            if path.exists():
                paths.append(path)
        return paths
    root = account_sessions_dir(data_dir, actor)
    if root.is_dir():
        paths.extend(child for child in sorted(root.iterdir()) if child.is_dir() and not child.is_symlink())
    return paths


def _leftover_usage(data_dir, actor: str, session_paths: list[Path]) -> dict:
    """Account files that are not shared/, visible session files, or browser/."""
    used = _zero()
    root = account_root(data_dir, actor)
    if not root.is_dir():
        return used
    skip = {SHARED_DIR, BROWSER_DIR, SESSIONS_DIR}
    for child in root.iterdir():
        if child.name in skip:
            continue
        used = _add(used, _entry_usage(child))
    seen: set[Path] = set()
    for path in session_paths:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        seen.add(resolved)
        all_f, all_s = dir_usage(path)
        vis_f, vis_s = visible_usage(path)
        used = _add(used, (max(0, all_f - vis_f), max(0, all_s - vis_s)))
    sessions_root = account_sessions_dir(data_dir, actor)
    if sessions_root.is_dir():
        for child in sessions_root.iterdir():
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            used = _add(used, _entry_usage(child))
    return used


def docker_state_usage(data_dir, actor: str) -> dict:
    state = Path(data_dir).resolve() / "sdk-state" / "docker" / actor_dirname(actor)
    return _add(_zero(), dir_usage(state))


def disk_breakdown(data_dir, actor: str, *, sessions=None, container_bytes: int = 0) -> dict:
    """Return the shared disk-usage payload. Does not inspect Docker itself."""
    ensure_account(data_dir, actor)
    shared = _add(_zero(), dir_usage(account_shared_dir(data_dir, actor)))
    session_paths = _session_paths(data_dir, actor, sessions)
    session_files = session_bytes = 0
    for path in session_paths:
        f, s = visible_usage(path)
        session_files += f
        session_bytes += s
    sessions_total = {"files": session_files, "bytes": session_bytes, "count": len(session_paths)}
    browser_state, browser_cache = browser_usage(account_browser_dir(data_dir, actor))
    env_cache = _add(docker_state_usage(data_dir, actor), _leftover_usage(data_dir, actor, session_paths))
    container = max(0, int(container_bytes or 0))
    total = _zero()
    for part in (shared, sessions_total, browser_state, browser_cache, env_cache):
        total = _add(total, part)
    total = _add(total, (0, container))
    return {
        "shared": shared,
        "sessions_total": sessions_total,
        "browser_state": browser_state,
        "browser_cache": browser_cache,
        "env_cache": env_cache,
        "container_bytes": container,
        "total": total,
    }


def with_container_bytes(usage: dict, container_bytes: int) -> dict:
    out = dict(usage)
    previous = int(out.get("container_bytes") or 0)
    container = max(0, int(container_bytes or 0))
    total = dict(out.get("total") or _zero())
    total["bytes"] = max(0, int(total.get("bytes") or 0) - previous + container)
    out["container_bytes"] = container
    out["total"] = total
    return out


def attach_container_layer(data_dir, actor: str, usage: dict | None = None, *, sessions=None) -> dict:
    """Add the container writable layer, if Docker can be queried."""
    payload = dict(usage) if usage is not None else disk_breakdown(data_dir, actor, sessions=sessions)
    try:
        from pulla.container.docker import manager_for

        mgr = manager_for(data_dir)
        ok, _ = mgr.available()
        info = mgr.inspect(actor) if ok else None
        return with_container_bytes(payload, int((info or {}).get("size_rw") or 0))
    except Exception:
        return with_container_bytes(payload, int(payload.get("container_bytes") or 0))
