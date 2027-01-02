"""Account file space shared by the SDK, browser and OS launchers."""
from __future__ import annotations

import os
import posixpath
import re
import shlex
from pathlib import Path

from pulla.container import layout

READ_TOOLS = {'Read', 'Glob', 'Grep', 'LS', 'ReadWorkspaceFile', 'ListWorkspace'}
WRITE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'WriteWorkspaceFile'}
PATH_KEYS = ('file_path', 'path', 'directory', 'dir', 'file', 'filename', 'target', 'notebook_path', 'subdir')

def _iter_shell_events(command: str) -> list[tuple[str, str]]:
    """Split a shell command into ('push'|'pop'|'stmt', text) respecting quotes."""
    events: list[tuple[str, str]] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(command)
    subshell_depth = 0

    def flush():
        text = ''.join(buf).strip()
        buf.clear()
        if text:
            events.append(('stmt', text))

    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == '\\' and quote == '"' and i + 1 < n:
                i += 1
                buf.append(command[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch == '\\' and i + 1 < n:
            buf.append(ch)
            buf.append(command[i + 1])
            i += 2
            continue
        if ch in {'"', "'"}:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == '(' and not ''.join(buf).strip():
            subshell_depth += 1
            events.append(('push', ''))
            i += 1
            continue
        if ch == ')' and subshell_depth > 0:
            flush()
            subshell_depth -= 1
            events.append(('pop', ''))
            i += 1
            continue
        if ch in {';', '\n'}:
            flush()
            i += 1
            continue
        if command[i:i + 2] in {'&&', '||'}:
            flush()
            i += 2
            continue
        if ch == '|':
            flush()
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return events


def _parse_cd_target(stmt: str) -> str | None:
    """Return cd target if `stmt` is a cd command, '' for bare `cd`, or None otherwise."""
    try:
        parts = shlex.split(stmt, posix=True)
    except ValueError:
        parts = stmt.split()
    while parts and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', parts[0]):
        parts.pop(0)
    if not parts or parts[0] != 'cd':
        return None
    args = parts[1:]
    for idx, arg in enumerate(args):
        if arg == '--':
            return args[idx + 1] if idx + 1 < len(args) else ''
        if arg.startswith('-') and arg != '-':
            continue
        return arg
    return ''


class FileAccess:
    """The account owns the drives. A session only supplies the working directory."""

    def __init__(self, data_dir, actor, session_id, workspace, *, docker=False):
        self.data_dir = Path(data_dir).resolve()
        self.actor = actor
        self.docker = docker
        self.mounts = layout.work_mounts(data_dir, actor)
        self.workspace = Path(workspace).absolute()
        self.cwd = self.resolve(str(self.workspace))
        if not self.workspace.is_dir() or self.workspace.resolve() != self.workspace:
            raise ValueError('工作目录无效或指向链接')

    def resolve(self, raw, *, base=None):
        """Translate file-manager aliases without treating arbitrary host paths as virtual."""
        raw = str(raw or '.')
        if '\x00' in raw or raw.startswith('~'):
            raise ValueError('请使用账号内的文件路径')
        if os.name == 'nt':
            raw = raw.replace('\\', '/')
            # Reject remote paths, devices, drive-relative paths and alternate streams
            # before asking the host to stat anything (including a UNC server).
            if (raw.startswith('//') or ':' in raw[2:] or
                    (':' in raw and not re.match(r'^[A-Za-z]:/', raw)) or Path(raw).is_reserved()):
                raise ValueError('请使用账号内的本地文件路径')
        if not raw.startswith('/') and not Path(raw).is_absolute():
            raw = posixpath.join(base or getattr(self, 'cwd', str(self.workspace)), raw)
        logical = raw == layout.ROOT or raw.startswith(layout.ROOT + '/')
        if os.name == 'nt' and not self.docker:
            path = layout.host_path(self.data_dir, self.actor, raw) if logical else Path(raw)
            if path is None:
                raise ValueError('只能访问本人账号的工作文件')
            virtual = layout.container_path(self.data_dir, self.actor, layout.local_session_path(path, self.mounts))
        elif logical:
            virtual = layout.resolve_path(self.data_dir, self.actor, raw)
        else:
            virtual = layout.container_path(self.data_dir, self.actor, raw)
        if not virtual or virtual == layout.TRASH or virtual.startswith((layout.TRASH + '/', '/pulla/.runtime')):
            raise ValueError('只能访问本人账号的工作文件')
        host = layout.host_path(self.data_dir, self.actor, virtual)
        if host is None or not any(host.resolve().is_relative_to(d) for d in self.mounts.values()):
            raise ValueError('路径超出本人账号的文件空间')
        return virtual if self.docker else str(host.resolve())

    def native_input(self, name, args):
        short = name.removeprefix('mcp__pulla__')
        if short not in READ_TOOLS | WRITE_TOOLS:
            return None
        out = dict(args)
        base = self.resolve(args['cwd']) if args.get('cwd') else self.cwd
        if 'cwd' in args:
            out['cwd'] = base
        for key in PATH_KEYS:
            if isinstance(args.get(key), str) and args[key]:
                out[key] = self.resolve(args[key], base=base)
        if short == 'Glob' and args.get('pattern'):
            pattern = args['pattern'].replace('\\', '/') if os.name == 'nt' else args['pattern']
            parent = out.get('path') or base
            if '..' in pattern.split('/') or pattern.startswith(('/', '~')) or Path(pattern).drive:
                if '..' in pattern.split('/') and any(c in pattern.split('..')[0] for c in '*?['):
                    raise ValueError('请用 path 指定搜索目录')
                out['pattern'] = self.resolve(pattern, base=parent)
        return out

    def shell_policy(self):
        roots = [layout.ROOT] if self.docker else list(map(str, self.mounts.values()))
        return {'cwd': self.cwd, 'read': [], 'write': roots}
