"""Filesystem operations executed as the account UID INSIDE its container.

One JSON line on stdin, followed by optional upload bytes. One JSON response
line, followed by bytes for download. No host paths or shell interpolation.
"""
from __future__ import annotations

import csv
import io
import json
import mimetypes
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import uuid
import zipfile

UPLOAD_LIMIT = 256 * 1024 * 1024
TEXT_LIMIT = 1024 * 1024
ROOT = Path('/pulla')
TRASH = ROOT / '.trash'
RUNTIME = '/var/lib/pulla-runtime'
PROTECTED = {'/', '/pulla', '/pulla/sessions', '/pulla/files', '/pulla/shared',
             '/pulla/projects', '/pulla/downloads', '/pulla/home', '/pulla/.runtime', RUNTIME, '/pulla/.trash'}


class FileError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def path(value):
    value = str(value or ROOT)
    if not value.startswith('/') or '\x00' in value:
        raise FileError('请使用容器内的绝对路径')
    p = Path(os.path.normpath(value))
    if not p.is_relative_to(ROOT) or not p.resolve().is_relative_to(ROOT):
        raise FileError('路径超出本人账号文件空间', 403)
    return p


def managed(p):
    text = str(p)
    return (text in PROTECTED or text.startswith((RUNTIME + '/', '/pulla/.runtime/'))
            or (text.startswith('/pulla/sessions/') and len(p.parts) == 4))


def writable(p, *, entry=False):
    # Mount points and harness-owned directories keep stable identities.
    if str(p).startswith((RUNTIME, '/pulla/.runtime')) or (entry and managed(p)):
        raise FileError('这是系统管理的目录，请操作其中的工作文件', 403)
    resolved = p.resolve()
    if str(resolved).startswith((RUNTIME, '/pulla/.runtime')):
        raise FileError('运行时文件由系统管理', 403)


def stamp(p):
    s = p.stat()
    return f'{s.st_dev:x}-{s.st_ino:x}-{s.st_mtime_ns:x}-{s.st_size:x}'


def info(p):
    s = p.lstat()
    link = stat.S_ISLNK(s.st_mode)
    target = p.resolve()
    directory = p.is_dir()
    return {'path': str(p), 'name': p.name or '/', 'kind': 'dir' if directory else 'file',
            'size': 0 if directory else s.st_size, 'modified': s.st_mtime,
            'etag': stamp(p) if p.exists() else '', 'symlink': link,
            'target': str(target) if link else None, 'managed': managed(p),
            'readonly': not os.access(p, os.W_OK) or str(target).startswith((RUNTIME, '/pulla/.runtime')),
            'mime': mimetypes.guess_type(p.name)[0] or 'application/octet-stream'}


def destination(p, conflict):
    if not p.exists() and not p.is_symlink():
        return p
    if conflict == 'keep':
        for n in range(2, 10000):
            candidate = p.with_name(f'{p.stem} ({n}){p.suffix}')
            if not candidate.exists() and not candidate.is_symlink():
                return candidate
    raise FileError(f'已存在同名文件：{p.name}', 409)


def listing(p, q):
    if not p.is_dir():
        raise FileError('文件夹不存在', 404)
    hidden = bool(q.get('hidden'))
    query = str(q.get('query') or '').casefold()
    offset = max(0, int(q.get('offset') or 0))
    limit = max(1, min(500, int(q.get('limit') or 200)))
    candidates = []
    truncated = False
    if query:
        scanned = 0
        for base, dirs, names in os.walk(p, followlinks=False):
            dirs[:] = [n for n in dirs if (hidden or not n.startswith('.'))
                       and str(Path(base) / n) not in {'/proc', '/sys', '/dev', str(TRASH)}]
            for name in dirs + names:
                scanned += 1
                if (hidden or not name.startswith('.')) and query in name.casefold():
                    candidates.append(Path(base) / name)
                if len(candidates) >= 2000 or scanned >= 50000:
                    truncated = True
                    break
            if truncated:
                break
    else:
        candidates = [c for c in p.iterdir() if hidden or (not c.name.startswith('.') and not (str(p) == '/pulla' and c.name == 'shared'))]
    rows = []
    for c in candidates:
        try:
            if not hidden and c.name == 'shared' and c.is_symlink() and str(c.resolve()) in {'/pulla/shared', '/pulla/files'}:
                continue  # compatibility shortcut; normal navigation uses files
            rows.append(info(c))
        except (OSError, RuntimeError):
            continue
    key = q.get('sort') or 'name'
    reverse = q.get('order') == 'desc'
    rows.sort(key=lambda r: r.get(key, r['name'].casefold()) if key != 'name' else r['name'].casefold(), reverse=reverse)
    rows.sort(key=lambda r: r['kind'] != 'dir')
    return {'path': str(p), 'parent': str(p.parent), 'files': rows[offset:offset + limit],
            'total': len(rows), 'offset': offset,
            'next_offset': offset + limit if offset + limit < len(rows) else None,
            'truncated': truncated, 'readonly': not os.access(p, os.W_OK) or str(p).startswith((RUNTIME, '/pulla/.runtime'))}


def preview(p, q):
    if not p.is_file():
        raise FileError('文件不存在', 404)
    result = info(p)
    ext = p.suffix.lower()
    offset = max(0, int(q.get('offset') or 0))
    limit = min(TEXT_LIMIT, max(1024, int(q.get('limit') or 65536)))
    if ext in {'.xlsx', '.docx', '.pptx'} and p.stat().st_size <= 32 * 1024 * 1024:
        if ext == '.xlsx':
            import openpyxl
            book = openpyxl.load_workbook(p, read_only=True, data_only=True)
            try:
                sheet = book[book.sheetnames[min(int(q.get('sheet') or 0), len(book.sheetnames) - 1)]]
                result.update(kind='table', sheets=book.sheetnames, sheet=sheet.title,
                              rows=[[str(v) if v is not None else '' for v in row]
                                    for row in sheet.iter_rows(min_row=1, max_row=201, max_col=min(sheet.max_column or 1, 40), values_only=True)],
                              truncated=(sheet.max_row or 0) > 201)
            finally:
                book.close()
        else:
            import xml.etree.ElementTree as ET
            with zipfile.ZipFile(p) as z:
                names = ['word/document.xml'] if ext == '.docx' else sorted(n for n in z.namelist() if n.startswith('ppt/slides/slide') and n.endswith('.xml'))[:100]
                paragraphs = []
                for name in names:
                    if z.getinfo(name).file_size > 4 * TEXT_LIMIT:
                        raise FileError('文档较大，请下载查看完整内容')
                    tree = ET.fromstring(z.read(name))
                    paragraphs.extend(''.join(e.itertext()) for e in tree.iter() if e.tag.endswith('}t'))
                result.update(kind='document', text='\n'.join(paragraphs)[:TEXT_LIMIT], truncated=True)
        return result
    with p.open('rb') as f:
        f.seek(offset)
        data = f.read(limit)
    if b'\x00' in data or result['mime'].startswith(('image/', 'audio/', 'video/')) or ext == '.pdf':
        return dict(result, binary=True)
    try:
        # Keep UTF-8 page boundaries intact.
        import codecs
        decoder = codecs.getincrementaldecoder('utf-8')()
        text = decoder.decode(data, final=offset + len(data) >= p.stat().st_size)
        used = len(data) - len(decoder.getstate()[0])
    except UnicodeDecodeError:
        return dict(result, binary=True)
    result.update(text=text, offset=offset, next_offset=offset + used if offset + used < p.stat().st_size else None,
                  editable=offset == 0 and p.stat().st_size <= TEXT_LIMIT and not result['readonly'])
    if ext in {'.csv', '.tsv'} and offset == 0:
        rows = []
        for row in csv.reader(io.StringIO(text), delimiter='\t' if ext == '.tsv' else ','):
            rows.append(row[:80])
            if len(rows) >= 201:
                break
        result.update(kind='table', rows=rows, truncated=result['next_offset'] is not None or len(rows) >= 201)
    return result


def put(p, q, stream):
    writable(p)
    size = int(q.get('size') or 0)
    if size < 0 or size > UPLOAD_LIMIT:
        raise FileError('单个文件最大支持 256 MB', 413)
    expected = q.get('etag')
    if expected and (not p.exists() or stamp(p) != expected):
        raise FileError('文件已被其他操作修改，请重新打开后再保存', 409)
    if not expected and q.get('conflict') != 'replace':
        p = destination(p, q.get('conflict'))
    if p.is_dir():
        raise FileError('目标是文件夹，不能用文件替换', 409)
    p.parent.mkdir(parents=True, exist_ok=True)
    # Resolve parent only: replacing a link must never overwrite its target.
    writable(p.parent.resolve())
    fd, temporary = tempfile.mkstemp(prefix='.upload-', dir=p.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            remaining = size
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise FileError('上传中断，请重试')
                out.write(chunk)
                remaining -= len(chunk)
        if expected and (not p.exists() or stamp(p) != expected):
            raise FileError('文件已更新，请重新打开', 409)
        if not expected and q.get('conflict') != 'replace':
            try:
                os.link(temporary, p)  # concurrent uploads must never overwrite
            except FileExistsError:
                raise FileError('已存在同名文件，请重新选择处理方式', 409)
        else:
            os.replace(temporary, p)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return info(p)


def transfer(q):
    src, dest = path(q['source']), path(q['destination'])
    writable(src, entry=True) if q['op'] == 'move' else None
    writable(dest, entry=True)
    if not src.exists() and not src.is_symlink():
        raise FileError('源文件不存在', 404)
    if dest.resolve() == src.resolve() or src.is_dir() and src.resolve() in dest.resolve().parents:
        raise FileError('不能移动或复制到自身内部')
    dest = destination(dest, q.get('conflict'))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if q['op'] == 'move':
        shutil.move(str(src), str(dest))
    elif src.is_symlink():
        dest.symlink_to(os.readlink(src))
    elif src.is_dir():
        shutil.copytree(src, dest, symlinks=True)
    else:
        shutil.copy2(src, dest)
    return info(dest)


def trash(p):
    writable(p, entry=True)
    if TRASH == p or TRASH in p.parents:
        raise FileError('请在回收站中还原或永久删除')
    if not p.exists() and not p.is_symlink():
        raise FileError('文件不存在', 404)
    token = uuid.uuid4().hex
    box = TRASH / token
    box.mkdir(parents=True)
    meta = {'id': token, 'name': p.name, 'path': str(p), 'deleted_at': time.time()}
    (box / 'meta.json').write_text(json.dumps(meta))
    try:
        shutil.move(str(p), str(box / 'item'))
    except Exception:
        shutil.rmtree(box)
        raise
    return meta


def run(q, stream=None):
    op = q.get('op', 'list')
    p = path(q.get('path'))
    if op == 'list':
        return listing(p, q)
    if op == 'stat':
        return info(p)
    if op == 'preview':
        return preview(p, q)
    if op == 'mkdir':
        writable(p, entry=True)
        p = destination(p, q.get('conflict'))
        p.mkdir(parents=True)
        return info(p)
    if op == 'write':
        return put(p, q, stream or io.BytesIO())
    if op in {'copy', 'move'}:
        return transfer(q)
    if op == 'trash':
        return trash(p)
    if op == 'trash_list':
        rows = []
        if TRASH.exists():
            for box in TRASH.iterdir():
                try:
                    rows.append(json.loads((box / 'meta.json').read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return {'items': sorted(rows, key=lambda r: r['deleted_at'], reverse=True)}
    if op in {'restore', 'purge'}:
        token = str(q.get('id') or '')
        if len(token) != 32 or any(c not in '0123456789abcdef' for c in token):
            raise FileError('无效的回收站项目')
        box = TRASH / token
        if not box.is_dir():
            raise FileError('回收站项目不存在', 404)
        if op == 'purge':
            shutil.rmtree(box)
            return {'ok': True}
        meta = json.loads((box / 'meta.json').read_text(encoding="utf-8"))
        dest = path(meta['path'])
        writable(dest, entry=True)
        dest = destination(dest, q.get('conflict'))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(box / 'item'), str(dest))
        shutil.rmtree(box)
        return info(dest)
    raise FileError('未知文件操作')


def main():
    temporary = None
    streaming = False
    try:
        q = json.loads(sys.stdin.buffer.readline(65536))
        if q.get('op') == 'download':
            sources = [path(v) for v in q.get('paths', [])] or [path(q.get('path'))]
            if len(sources) > 1 or sources[0].is_dir():
                fd, temporary = tempfile.mkstemp(suffix='.zip')
                os.close(fd)
                with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as z:
                    used = set()
                    for src in sources:
                        prefix = src.name
                        if prefix in used:
                            prefix = f'{len(used) + 1}-{prefix}'
                        used.add(prefix)
                        if src.is_dir():
                            z.writestr(prefix + '/', '')
                            for base, dirs, names in os.walk(src, followlinks=False):
                                dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
                                for directory in dirs:
                                    child = Path(base) / directory
                                    z.writestr(prefix + '/' + child.relative_to(src).as_posix() + '/', '')
                                for name in names:
                                    child = Path(base) / name
                                    if child.is_file() and not child.is_symlink():
                                        z.write(child, prefix + '/' + child.relative_to(src).as_posix())
                        elif src.is_file():
                            z.write(src, prefix)
                        else:
                            raise FileError('文件不存在', 404)
                p = Path(temporary)
                meta = {'name': (sources[0].name if len(sources) == 1 else '文件') + '.zip', 'mime': 'application/zip', 'size': p.stat().st_size}
            else:
                p = sources[0]
                if not p.is_file():
                    raise FileError('文件不存在', 404)
                meta = info(p)
            with p.open('rb') as f:
                meta['size'] = os.fstat(f.fileno()).st_size
                print(json.dumps({'ok': True, **meta}), flush=True)
                streaming = True
                shutil.copyfileobj(f, sys.stdout.buffer)
        else:
            print(json.dumps({'ok': True, 'result': run(q, sys.stdin.buffer)}), flush=True)
    except Exception as exc:
        if streaming:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1)
        status = getattr(exc, 'status', 403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, FileNotFoundError) else 400)
        print(json.dumps({'ok': False, 'error': str(exc), 'status': status}), flush=True)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


if __name__ == '__main__':
    main()
