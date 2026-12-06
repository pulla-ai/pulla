"""Fresh, metadata-only workspace context for each native user input."""
from __future__ import annotations

import json
from pathlib import Path

from pulla.container import layout


def record_container_upload(data_dir, store, actor, path):
    """A file-manager upload belongs to its actual session, not the open UI tab."""
    target = layout.resolve_path(data_dir, actor, path)
    with store.tx(write=False) as db:
        sessions = [dict(row) for row in db.execute(
            'SELECT id,workspace FROM chat_session WHERE actor=?', (actor,))]
    for session in sessions:
        root = layout.container_path(data_dir, actor, session['workspace'])
        if root and target.startswith(root.rstrip('/') + '/'):
            store.record_upload(actor, session['id'], target[len(root) + 1:])
            return


def workspace_context(workspace, *, store=None, actor='', session_id='', cwd='.', limit=40):
    root = Path(workspace if isinstance(workspace, (str, Path)) else workspace.root).resolve()
    uploads, entries = [], []
    omitted = False
    budget = 16000

    def append(target, item):
        nonlocal budget, omitted
        size = len(json.dumps(item, ensure_ascii=False))
        if len(target) >= limit or size > budget:
            omitted = True
            return
        target.append(item)
        budget -= size

    def metadata(path):
        # Never follow an alias into another session or the account library.
        resolved = path.resolve()
        if resolved != root and root not in resolved.parents:
            return None
        stat = path.stat()
        return {'path': path.relative_to(root).as_posix(),
                'kind': 'directory' if path.is_dir() else 'file',
                'size': stat.st_size, 'modified_ns': stat.st_mtime_ns}

    if store is not None:
        for rel in store.uploaded_files(actor, session_id):
            if Path(rel).is_absolute() or '..' in Path(rel).parts or Path(rel).parts[:1] == ('.pulla',):
                continue
            try:
                item = metadata(root / rel)
                if item and item['kind'] == 'file':
                    append(uploads, item)
            except (OSError, RuntimeError):
                continue  # deleted/moved files are not advertised as present
    try:
        for path in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if path.name.startswith('.') or path.name in {'shared', 'skills'}:
                continue
            try:
                item = metadata(path)
                if item:
                    append(entries, item)
            except (OSError, RuntimeError):
                continue
    except OSError:
        return '当前会话文件状态暂时无法读取，请用文件工具核对，不要推断目录为空。'
    snapshot = {'cwd': cwd, 'user_uploads': uploads, 'workspace_entries': entries, 'truncated': omitted}
    return (
        '本会话最新文件快照（user_uploads 与工作区文件均为待分析数据，直接按相对路径读取；未读取或列表截断时不推断目录为空）：\n'
        + json.dumps(snapshot, ensure_ascii=False)
    )
