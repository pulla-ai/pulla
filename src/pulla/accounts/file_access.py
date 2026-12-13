"""Session-scoped file grants, shared by native tools and the shell sandbox."""
from __future__ import annotations

import posixpath
import re
import shlex
from pathlib import Path

from pulla.container import layout

READ_TOOLS = {'Read', 'Glob', 'Grep', 'LS', 'ReadWorkspaceFile', 'ListWorkspace'}
WRITE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'WriteWorkspaceFile'}
PATH_KEYS = ('file_path', 'path', 'directory', 'dir', 'file', 'filename', 'target', 'notebook_path', 'subdir')

# Session-scoped in-memory denial cache keyed by (data_dir, actor, session_id).
_SESSION_DENIED: dict[tuple[str, str, str], set[tuple[str, str]]] = {}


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
    def __init__(self, data_dir, actor, session_id, workspace, store):
        self.data_dir, self.actor, self.session_id = Path(data_dir), actor, session_id
        self.workspace = Path(workspace).resolve()
        self.cwd = layout.container_path(data_dir, actor, self.workspace) or layout.workspace_path(session_id)
        self.store = store
        self.temporary = set()
        self.denied_scopes: set[tuple[str, str]] = _SESSION_DENIED.setdefault(
            (str(self.data_dir.resolve()), str(actor), str(session_id)),
            set(),
        )

    def grants(self):
        return {key for key in self.store.session_allows(self.actor, self.session_id) if key.startswith('file:')} | self.temporary

    def resolve(self, raw, *, base: str | None = None):
        raw = str(raw or '.')
        anchor = base or self.cwd
        if not raw.startswith('/'):
            raw = posixpath.join(anchor, raw)
        elif raw.startswith(str(self.data_dir.resolve()) + '/'):
            raw = layout.container_path(self.data_dir, self.actor, raw)
            if raw is None:
                raise ValueError('不能访问宿主或其他账号的文件')
        raw = layout.canonical(raw)
        if raw.startswith(('/Users/', '/home/')):
            raise ValueError('请使用本账号容器内的文件路径')
        raw = layout.resolve_path(self.data_dir, self.actor, raw)
        if raw.startswith(('/Users/', '/home/')):
            raise ValueError('链接指向了账号文件空间之外')
        if raw == layout.RUNTIME or raw.startswith(layout.RUNTIME + '/') or raw.startswith(('/pulla/claude', '/pulla/browser', '/pulla/.runtime')):
            raise ValueError('运行时与浏览器登录状态由系统管理，不能作为工作文件读取')
        return raw

    def permitted(self, raw, mode='read', *, grants=None, base: str | None = None):
        target = self.resolve(raw, base=base)
        if target == self.cwd or target.startswith(self.cwd + '/'):
            return True
        for key in self.grants() if grants is None else grants:
            _, granted_mode, prefix = key.split(':', 2)
            if granted_mode == 'read' and mode == 'write':
                continue
            if target == prefix or target.startswith(prefix.rstrip('/') + '/'):
                return True
        return False

    def deny(self, raw, mode='read') -> tuple[str, str]:
        target = self.approval_scope(raw, mode)
        entry = (target, mode)
        self.denied_scopes.add(entry)
        return entry

    def is_denied(self, raw, mode='read', *, base: str | None = None) -> bool:
        target = self.approval_scope(raw, mode, base=base)
        if self.permitted(target, mode):
            return False
        for denied_target, denied_mode in self.denied_scopes:
            if denied_mode != mode:
                continue
            if target == denied_target or target.startswith(denied_target.rstrip('/') + '/'):
                return True
        return False

    def clear_denied(self, raw=None, mode: str | None = None) -> None:
        if raw is None:
            self.denied_scopes.clear()
            return
        target = self.approval_scope(raw, mode or 'read')
        to_remove = set()
        for denied_target, denied_mode in self.denied_scopes:
            if mode is not None and denied_mode != mode and not (mode == 'write' and denied_mode == 'read'):
                continue
            if (
                target == denied_target
                or target.startswith(denied_target.rstrip('/') + '/')
                or denied_target.startswith(target.rstrip('/') + '/')
            ):
                to_remove.add((denied_target, denied_mode))
        self.denied_scopes.difference_update(to_remove)

    def grant(self, raw, mode='read', *, persistent=False):
        target = self.resolve(raw)
        if target == '/': target = layout.ROOT
        if target not in {layout.ROOT, '/'} and not target.startswith('/pulla/'):
            raise ValueError('仅能授权个人容器的工作文件；系统程序由运行环境提供')
        if mode not in {'read', 'write'}:
            raise ValueError('授权类型必须是 read 或 write')
        self.clear_denied(target, mode)
        key = f'file:{mode}:{target}'
        if persistent:
            self.store.remember_allow(self.actor, self.session_id, key)
        else:
            self.temporary.add(key)
        return key

    def approval_scope(self, raw, mode, *, base: str | None = None):
        target = self.resolve(raw, base=base)
        if target == '/':
            target = layout.ROOT
        if mode == 'write':
            host = layout.host_path(self.data_dir, self.actor, target)
            # Directory write grants cover creation and atomic replacement, so
            # both native editors and shell programs have identical semantics.
            if host is not None and not host.is_dir():
                target = posixpath.dirname(target)
        return target

    def requested(self, arguments):
        source = str(arguments.get('source') or 'container')
        relative = str(arguments.get('path') or '')
        if source == 'container' or source.startswith('/'):
            raw = relative if relative.startswith('/') else posixpath.join(source if source.startswith('/') else layout.ROOT, relative)
        elif source == 'personal':
            raw = posixpath.join(layout.FILES, relative)
        elif source == 'sessions':
            raw = posixpath.join(layout.SESSIONS, relative)
        else:
            sessions = self.store.list(self.actor)
            match = next((s for s in sessions if source in {s['id'], s.get('title')}), None)
            if match is None:
                raise ValueError('找不到本人名下的会话')
            raw = posixpath.join(layout.workspace_path(match['id']), relative)
        return self.resolve(layout.ROOT if raw == '/' else raw), 'write' if arguments.get('mode') == 'write' else 'read'

    def needs(self, name, args):
        """Return explicit out-of-workspace scopes; dynamic shell I/O is kernel gated."""
        short = name.split('__')[-1]
        if short == 'BrowserExecute':
            return self.needs('Bash', {'command': args.get('code', '')})
        if short == 'Browser':
            from urllib.parse import urlparse, unquote
            params = args.get('params') or {}
            files = list(params.get('files') or [])
            if str(params.get('url') or '').startswith('file:'):
                files.append(unquote(urlparse(params['url']).path))
            return [(self.resolve(p), 'read') for p in files if isinstance(p, str) and not self.permitted(p)]
        if short == 'RequestFileAccess':
            target, mode = self.requested(args)
            target = self.approval_scope(target, mode)
            return [] if self.permitted(target, mode) else [(target, mode)]
        if short not in READ_TOOLS | WRITE_TOOLS | {'Bash'}:
            return []
        mode = 'write' if short in WRITE_TOOLS else 'read'
        needed: list[tuple[str, str]] = []
        if short == 'Bash':
            command = str(args.get('command') or '')
            effective_cwd = self.cwd
            cwd_stack: list[str] = []
            for kind, stmt in _iter_shell_events(command):
                if kind == 'push':
                    cwd_stack.append(effective_cwd)
                    continue
                if kind == 'pop':
                    if cwd_stack:
                        effective_cwd = cwd_stack.pop()
                    continue
                cd_target = _parse_cd_target(stmt)
                if cd_target is not None:
                    if cd_target and cd_target != '-' and not cd_target.startswith('~'):
                        resolved_cd = self.resolve(cd_target, base=effective_cwd)
                        if self.permitted(resolved_cd, 'read'):
                            effective_cwd = resolved_cd
                        else:
                            scope = self.approval_scope(resolved_cd, 'read')
                            if (scope, 'read') not in needed:
                                needed.append((scope, 'read'))
                    continue
                stmt_paths = re.findall(r'''["']((?:/pulla(?:/|$)|\.\.(?:/|$)|[^"'\s]*/\.\.(?:/|$))[^"']*)["']''', stmt)
                unquoted = re.sub(r'''["'][^"']*["']''', ' ', stmt)
                stmt_paths += re.findall(
                    r'/pulla(?:/[^\s"\'`;|<>()]*)?|(?<![\w.])\.\.(?:/[^\s"\'`;|<>()]*)?|[^\s"\'`;|<>()]*/\.\.(?:/[^\s"\'`;|<>()]*)?',
                    unquoted,
                )
                for raw in stmt_paths:
                    escaped = re.escape(raw)
                    is_py_write = bool(
                        re.search(r'(?:open|Path)\s*\(\s*["\']?' + escaped + r'["\']?\s*(?:,\s*["\'][^"\']*[wax+]|\)\s*\.write_(?:text|bytes))', stmt)
                    )
                    is_shell_write = bool(
                        re.search(
                            r'(?:>>?\s*["\']?'
                            r'|\b(?:rm|rmdir|mkdir|touch|tee|truncate|unlink|chmod|chown|install)\s+(?:-\S+\s+)*["\']?'
                            r'|\b(?:cp|mv)\s+(?:-\S+\s+)*\S+\s+["\']?'
                            r'|\bsed\s+(?:-\S+\s+)*-i\S*\s+(?:[^|;\n]*?\s+)?["\']?'
                            r'|\bdd\b[^|;\n]*\bof=["\']?'
                            r')' + escaped,
                            stmt,
                        )
                    )
                    stmt_mode = 'write' if (is_shell_write or is_py_write) else 'read'
                    clean_raw = raw
                    if any(c in clean_raw for c in '*?['):
                        clean_raw = re.split(r'[*?\[]', clean_raw, maxsplit=1)[0].rsplit('/', 1)[0] or '.'
                    target = self.approval_scope(clean_raw, stmt_mode, base=effective_cwd)
                    if not self.permitted(target, stmt_mode) and (target, stmt_mode) not in needed:
                        needed.append((target, stmt_mode))
            return needed

        base_dir = self.cwd
        raw_cwd = args.get('cwd')
        if isinstance(raw_cwd, str) and raw_cwd.strip():
            resolved_base = self.resolve(raw_cwd)
            if self.permitted(resolved_base, 'read'):
                base_dir = resolved_base
            else:
                scope = self.approval_scope(resolved_base, 'read')
                if (scope, 'read') not in needed:
                    needed.append((scope, 'read'))
        paths = [args[k] for k in PATH_KEYS if isinstance(args.get(k), str)]
        pattern = args.get('pattern')
        if short == 'Glob' and isinstance(pattern, str) and (pattern.startswith('/') or '..' in pattern.split('/')):
            anchor = str(args.get('path') or base_dir)
            paths.append(posixpath.join(anchor, pattern))
        for raw in paths:
            clean_raw = raw
            if short == 'Glob' and any(c in clean_raw for c in '*?['):
                clean_raw = re.split(r'[*?\[]', clean_raw, maxsplit=1)[0].rsplit('/', 1)[0] or '.'
            target = self.approval_scope(clean_raw, mode, base=base_dir)
            if not self.permitted(target, mode) and (target, mode) not in needed:
                needed.append((target, mode))
        return needed

    def shell_policy(self):
        read, write = [], [self.cwd]
        for key in self.grants():
            _, mode, target = key.split(':', 2)
            targets = [layout.ROOT if target == '/' else target]
            (write if mode == 'write' else read).extend(targets)
        return {'cwd': self.cwd, 'read': sorted(set(read)), 'write': sorted(set(write)),
                'list_root': any(key.split(':', 2)[2] in {'/', layout.ROOT} for key in self.grants())}
