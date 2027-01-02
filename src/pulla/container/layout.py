"""Stable container paths shared by the file manager, harness and permissions."""
import os
from pathlib import Path, PurePosixPath

ROOT = '/pulla'
SESSIONS = '/pulla/sessions'
FILES = '/pulla/files'
SHARED = '/pulla/shared'
PROJECTS = '/pulla/projects'
DOWNLOADS = '/pulla/downloads'
HOME = '/pulla/home'
RUNTIME = '/var/lib/pulla-runtime'
CLAUDE = RUNTIME + '/claude'
BROWSER = RUNTIME + '/browser'
TRASH = '/pulla/.trash'


def mounts(data_dir, actor):
    from pulla.accounts.paths import account_root, account_shared_dir, account_sessions_dir, actor_dirname
    account = account_root(data_dir, actor)
    state = Path(data_dir).resolve() / 'sdk-state' / 'docker' / actor_dirname(actor)
    return {SESSIONS: account_sessions_dir(data_dir, actor), FILES: account_shared_dir(data_dir, actor),
            SHARED: account_shared_dir(data_dir, actor), PROJECTS: account / 'projects',
            DOWNLOADS: account / 'downloads', HOME: state / 'home', TRASH: account / '.trash', ROOT: account / 'drive'}


def work_mounts(data_dir, actor):
    """Do not expose the account parent, profile, configuration or service state."""
    roots = mounts(data_dir, actor)
    result = {}
    for key in (SESSIONS, FILES, PROJECTS, DOWNLOADS, HOME, ROOT):
        path = roots[key]
        if path.resolve() != path:
            raise ValueError('账号文件根目录不能是链接')
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        result[key] = path
    return result


def canonical(value):
    import posixpath
    value = posixpath.normpath(str(value))
    if value == SHARED or value.startswith(SHARED + '/'):
        value = FILES + value[len(SHARED):]
    return value


def host_path(data_dir, actor, value):
    value = canonical(value)
    for virtual, host in sorted(mounts(data_dir, actor).items(), key=lambda pair: -len(pair[0])):
        if value == virtual or value.startswith(virtual + '/'):
            return host / value[len(virtual):].lstrip('/')
    return None


def local_session_path(path, roots):
    """Resolve the Windows session library even when creating symlinks is disabled."""
    if os.name != 'nt' or not path.is_relative_to(roots[SESSIONS]):
        return path
    parts = path.relative_to(roots[SESSIONS]).parts
    if len(parts) < 2 or parts[1].casefold() != 'shared' or '..' in parts:
        return path
    session = roots[SESSIONS] / parts[0]
    if not session.is_dir() or session.resolve() != session:
        return path
    link = session / 'shared'
    if link.is_symlink():
        if os.readlink(link) not in ('../../shared', os.path.join('..', '..', 'shared')):
            return path
    elif link.exists():
        return path  # Existing session folders take precedence.
    return roots[FILES].joinpath(*parts[2:])


def container_path(data_dir, actor, value):
    p = Path(value).resolve()
    for virtual, host in mounts(data_dir, actor).items():
        try:
            return str(PurePosixPath(virtual) / p.relative_to(host.resolve()).as_posix())
        except ValueError:
            continue
    return None


def workspace_path(session_id):
    from pulla.accounts.paths import _session_name
    return SESSIONS + '/' + _session_name(session_id)


def resolve_path(data_dir, actor, value):
    """Resolve links using container coordinates, not the gateway's filesystem.

    An absolute link to /pulla/files is valid inside Docker even though /pulla
    does not exist on the host. Each hop must be mapped back into this account.
    """
    import posixpath
    value = canonical(value)
    for _ in range(40):
        parts = value.split('/')[1:]
        for i in range(len(parts)):
            virtual = '/' + '/'.join(parts[:i + 1])
            host = host_path(data_dir, actor, virtual)
            if host is not None and host.is_symlink():
                target = os.readlink(host)
                value = canonical(posixpath.join(posixpath.dirname(virtual), target, *parts[i + 1:]))
                break
        else:
            return value
    raise ValueError('文件链接形成循环')
