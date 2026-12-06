"""Session-scoped file grants, shared by native tools and the shell sandbox."""
from __future__ import annotations

import posixpath
import re
from pathlib import Path

from pulla.container import layout

READ_TOOLS = {'Read', 'Glob', 'Grep', 'LS', 'ReadWorkspaceFile', 'ListWorkspace'}
WRITE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'WriteWorkspaceFile'}
PATH_KEYS = ('file_path', 'path', 'directory', 'dir', 'file', 'filename', 'target', 'notebook_path', 'subdir')


class FileAccess:
    def __init__(self, data_dir, actor, session_id, workspace, store):
        self.data_dir, self.actor, self.session_id = Path(data_dir), actor, session_id
        self.workspace = Path(workspace).resolve()
        self.cwd = layout.container_path(data_dir, actor, self.workspace) or layout.workspace_path(session_id)
        self.store = store
        self.temporary = set()

    def grants(self):
        return {key for key in self.store.session_allows(self.actor, self.session_id) if key.startswith('file:')} | self.temporary

    def resolve(self, raw):
        raw = str(raw or '.')
        if not raw.startswith('/'):
            raw = posixpath.join(self.cwd, raw)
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

    def permitted(self, raw, mode='read', *, grants=None):
        target = self.resolve(raw)
        if target == self.cwd or target.startswith(self.cwd + '/'):
            return True
        for key in self.grants() if grants is None else grants:
            _, granted_mode, prefix = key.split(':', 2)
            if granted_mode == 'read' and mode == 'write':
                continue
            if target == prefix or target.startswith(prefix.rstrip('/') + '/'):
                return True
        return False

    def grant(self, raw, mode='read', *, persistent=False):
        target = self.resolve(raw)
        if target == '/': target = layout.ROOT
        if target not in {layout.ROOT, '/'} and not target.startswith('/pulla/'):
            raise ValueError('仅能授权个人容器的工作文件；系统程序由运行环境提供')
        if mode not in {'read', 'write'}:
            raise ValueError('授权类型必须是 read 或 write')
        key = f'file:{mode}:{target}'
        if persistent:
            self.store.remember_allow(self.actor, self.session_id, key)
        else:
            self.temporary.add(key)
        return key

    def approval_scope(self, raw, mode):
        target = self.resolve(raw)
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
        paths = []
        if short == 'Bash':
            command = str(args.get('command') or '')
            # Explicit paths get a human prompt before running. Computed paths
            # remain blocked by Landlock and can be granted via RequestFileAccess.
            # Preserve quoted filenames (spaces, #, Unicode). This is a prompt
            # convenience; the kernel guard enforces computed paths as well.
            paths = re.findall(r'''["']((?:/pulla(?:/|$)|\.\./)[^"']*)["']''', command)
            unquoted = re.sub(r'''["'][^"']*["']''', ' ', command)
            paths += re.findall(r'/pulla(?:/[^\s"\'`;|<>()]*)?|(?<![\w.])\.\./[^\s"\'`;|<>()]*', unquoted)
        else:
            paths = [args[k] for k in PATH_KEYS if isinstance(args.get(k), str)]
            pattern = args.get('pattern')
            if short == 'Glob' and isinstance(pattern, str) and (pattern.startswith('/') or '..' in pattern.split('/')):
                paths.append(posixpath.join(str(args.get('path') or self.cwd), pattern))
        needed = []
        for raw in paths:
            if short == 'Bash':
                escaped = re.escape(raw)
                is_py_write = bool(
                    re.search(r'(?:open|Path)\s*\(\s*["\']?' + escaped + r'["\']?\s*(?:,\s*["\'][^"\']*[wax+]|\)\s*\.write_(?:text|bytes))', command)
                )
                is_shell_write = bool(
                    re.search(
                        r'(?:>>?\s*["\']?'
                        r'|\b(?:rm|rmdir|mkdir|touch|tee|truncate|unlink|chmod|chown|install)\s+(?:-\S+\s+)*["\']?'
                        r'|\b(?:cp|mv)\s+(?:-\S+\s+)*\S+\s+["\']?'
                        r'|\bsed\s+(?:-\S+\s+)*-i\S*\s+(?:[^|;\n]*?\s+)?["\']?'
                        r'|\bdd\b[^|;\n]*\bof=["\']?'
                        r')' + escaped,
                        command,
                    )
                )
                mode = 'write' if (is_shell_write or is_py_write) else 'read'
            if short in {'Glob', 'Bash'} and any(c in raw for c in '*?['):
                raw = re.split(r'[*?\[]', raw, maxsplit=1)[0].rsplit('/', 1)[0] or '/'
            target = self.approval_scope(raw, mode)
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
