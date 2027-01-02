"""Account-scoped filesystem gateway for Docker containers and local runtime."""
from __future__ import annotations

import io
import json
import mimetypes
import os
import posixpath
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile

from pulla.container import files_worker, layout
from pulla.container.docker import ContainerError, manager_for, runtime_mode

_PROTECTED = {
    '/',
    layout.ROOT,
    layout.SESSIONS,
    layout.FILES,
    '/pulla/shared',
    layout.PROJECTS,
    layout.DOWNLOADS,
    layout.HOME,
    layout.TRASH,
    layout.RUNTIME,
    '/pulla/.runtime',
}
_VIRTUAL_ROOT_CHILDREN = (
    ('files', layout.FILES),
    ('sessions', layout.SESSIONS),
    ('projects', layout.PROJECTS),
    ('downloads', layout.DOWNLOADS),
    ('home', layout.HOME),
)


class ContainerFileError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _junction(path: Path) -> bool:
    # Windows directory junctions are followed even by some followlinks=False walkers.
    if os.name != "nt":
        return False
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except FileNotFoundError:
        return False


def _ignore_junctions(directory, names):
    return [name for name in names if _junction(Path(directory) / name)]


class _LocalFiles:
    """In-process cross-platform filesystem worker scoped to one account's directories."""

    def __init__(self, data_dir: Path | str, actor: str):
        self.data_dir = Path(data_dir).resolve()
        self.actor = actor
        layout.work_mounts(self.data_dir, actor)
        self._mounts = layout.mounts(self.data_dir, actor)
        for virtual, host in self._mounts.items():
            if host.resolve() != host:
                raise ContainerFileError("账号目录不能是链接", 403)
            if virtual != '/pulla/shared':
                host.mkdir(parents=True, exist_ok=True)
        self._trash_dir = self._mounts[layout.TRASH]

    def _canonical(self, raw) -> str:
        value = str(raw or layout.ROOT).replace('\\', '/')
        if not value.startswith('/') or '\x00' in value:
            raise ContainerFileError('请使用 /pulla 开头的逻辑路径', 400)
        if os.name == 'nt' and (':' in value or Path(value).is_reserved()):
            raise ContainerFileError('不支持设备路径或文件流', 400)
        norm = layout.canonical(value)
        if norm != layout.ROOT and not norm.startswith(layout.ROOT + '/'):
            raise ContainerFileError('本地模式下仅允许访问当前账号文件空间（/pulla）', 403)
        return norm

    def _resolve(self, raw) -> tuple[str, Path]:
        virtual = self._canonical(raw)
        for prefix, host_root in sorted(self._mounts.items(), key=lambda pair: -len(pair[0])):
            if virtual == prefix or virtual.startswith(prefix + '/'):
                rel = virtual[len(prefix):].lstrip('/')
                root_resolved = host_root.resolve()
                target = host_root / Path(*rel.split('/')) if rel else host_root
                try:
                    check = target.resolve()
                    check.relative_to(root_resolved)
                except ValueError:
                    # In-session account symlinks (such as ./shared pointing to the account library)
                    # legitimately resolve into another mounted root owned by the same account.
                    # Anything outside all mounted roots for this account remains blocked.
                    if not any(check.is_relative_to(other_root.resolve()) for other_root in self._mounts.values()):
                        raise ContainerFileError('路径超出了当前账号文件空间', 403) from None
                return virtual, target
        raise ContainerFileError('路径超出了当前账号文件空间', 403)

    @staticmethod
    def _managed(virtual: str) -> bool:
        parts = [p for p in virtual.split('/') if p]
        return (
            virtual in _PROTECTED
            or virtual.startswith((layout.RUNTIME + '/', '/pulla/.runtime/'))
            or (virtual.startswith(layout.SESSIONS + '/') and len(parts) == 3)
        )

    def _writable(self, virtual: str, host: Path, *, entry: bool = False) -> None:
        if entry and self._managed(virtual):
            raise ContainerFileError('这是系统管理的目录，请操作其中的工作文件', 403)
        if virtual.startswith((layout.RUNTIME, '/pulla/.runtime')):
            raise ContainerFileError('运行时文件由系统管理', 403)

    def _info(self, virtual: str, host: Path) -> dict:
        s = host.lstat()
        link = stat.S_ISLNK(s.st_mode) or _junction(host)
        if link and not any(host.resolve().is_relative_to(root) for root in self._mounts.values()):
            raise OSError("链接超出账号范围")
        directory = host.is_dir()
        name = posixpath.basename(virtual.rstrip('/')) or '/'
        return {
            'path': virtual,
            'name': name,
            'kind': 'dir' if directory else 'file',
            'size': 0 if directory else s.st_size,
            'modified': s.st_mtime,
            'etag': files_worker.stamp(host) if host.exists() else '',
            'symlink': link,
            'target': layout.container_path(self.data_dir, self.actor, host) if link else None,
            'managed': self._managed(virtual),
            'readonly': not os.access(host, os.W_OK),
            'mime': mimetypes.guess_type(name)[0] or 'application/octet-stream',
        }

    def _destination(self, virtual: str, host: Path, conflict: str | None) -> tuple[str, Path]:
        if not host.exists() and not host.is_symlink():
            return virtual, host
        if conflict == 'keep':
            parent_v = posixpath.dirname(virtual)
            stem = host.stem
            suffix = host.suffix
            for n in range(2, 10000):
                name = f'{stem} ({n}){suffix}'
                cand_h = host.with_name(name)
                if not cand_h.exists() and not cand_h.is_symlink():
                    return posixpath.join(parent_v, name), cand_h
        raise ContainerFileError(f'已存在同名文件：{host.name}', 409)

    def _list(self, q: dict) -> dict:
        virtual, host = self._resolve(q.get('path') or layout.ROOT)
        if not host.is_dir():
            raise ContainerFileError('文件夹不存在', 404)
        hidden = bool(q.get('hidden'))
        query = str(q.get('query') or '').casefold()
        offset = max(0, int(q.get('offset') or 0))
        limit = max(1, min(500, int(q.get('limit') or 200)))
        candidates: list[tuple[str, Path]] = []
        truncated = False
        if query:
            scanned = 0
            roots = (
                [(v, self._mounts[v]) for _, v in _VIRTUAL_ROOT_CHILDREN] + [(layout.ROOT, self._mounts[layout.ROOT])]
                if virtual == layout.ROOT
                else [(virtual, host)]
            )
            seen_virtual: set[str] = set()
            for base_v, base_h in roots:
                if not base_h.is_dir():
                    continue
                for cur, dirs, names in os.walk(base_h, followlinks=False):
                    cur_p = Path(cur)
                    rel = cur_p.relative_to(base_h).as_posix()
                    cur_v = base_v if rel == '.' else posixpath.join(base_v, rel)
                    dirs[:] = [
                        d for d in dirs
                        if (hidden or not d.startswith('.'))
                        and posixpath.join(cur_v, d) != layout.TRASH and not _junction(cur_p / d)
                    ]
                    for name in dirs + names:
                        scanned += 1
                        if (hidden or not name.startswith('.')) and query in name.casefold():
                            item_v = posixpath.join(cur_v, name)
                            if item_v not in seen_virtual:
                                seen_virtual.add(item_v)
                                candidates.append((item_v, cur_p / name))
                        if len(candidates) >= 2000 or scanned >= 50000:
                            truncated = True
                            break
                    if truncated:
                        break
                if truncated:
                    break
        elif virtual == layout.ROOT:
            seen_names: set[str] = set()
            for name, vpath in _VIRTUAL_ROOT_CHILDREN:
                candidates.append((vpath, self._mounts[vpath]))
                seen_names.add(name)
            for child in host.iterdir():
                if child.name in seen_names or (not hidden and (child.name.startswith('.') or child.name == 'shared')):
                    continue
                candidates.append((posixpath.join(layout.ROOT, child.name), child))
        else:
            for child in host.iterdir():
                if not hidden and child.name.startswith('.'):
                    continue
                candidates.append((posixpath.join(virtual, child.name), child))
        rows = []
        for item_v, item_h in candidates:
            try:
                rows.append(self._info(item_v, item_h))
            except (OSError, RuntimeError):
                continue
        key = q.get('sort') or 'name'
        reverse = q.get('order') == 'desc'
        rows.sort(
            key=lambda r: r.get(key, r['name'].casefold()) if key != 'name' else r['name'].casefold(),
            reverse=reverse,
        )
        rows.sort(key=lambda r: r['kind'] != 'dir')
        parent = layout.ROOT if virtual == layout.ROOT else posixpath.dirname(virtual) or layout.ROOT
        return {
            'path': virtual,
            'parent': parent,
            'files': rows[offset:offset + limit],
            'total': len(rows),
            'offset': offset,
            'next_offset': offset + limit if offset + limit < len(rows) else None,
            'truncated': truncated,
            'readonly': not os.access(host, os.W_OK),
        }

    def _preview(self, q: dict) -> dict:
        virtual, host = self._resolve(q.get('path'))
        try:
            result = files_worker.preview(host, q)
        except files_worker.FileError as exc:
            raise ContainerFileError(str(exc), exc.status) from None
        result['path'] = virtual
        result['managed'] = self._managed(virtual)
        return result

    def _write(self, q: dict, stream) -> dict:
        virtual, host = self._resolve(q.get('path'))
        self._writable(virtual, host)
        size = int(q.get('size') or 0)
        if size < 0 or size > files_worker.UPLOAD_LIMIT:
            raise ContainerFileError('单个文件最大支持 256 MB', 413)
        expected = q.get('etag')
        if expected and (not host.exists() or files_worker.stamp(host) != expected):
            raise ContainerFileError('文件已被其他操作修改，请重新打开后再保存', 409)
        if not expected and q.get('conflict') != 'replace':
            virtual, host = self._destination(virtual, host, q.get('conflict'))
        if host.is_dir():
            raise ContainerFileError('目标是文件夹，不能用文件替换', 409)
        host.parent.mkdir(parents=True, exist_ok=True)
        src_stream = stream or io.BytesIO()
        fd, temporary = tempfile.mkstemp(prefix='.upload-', dir=host.parent)
        try:
            with os.fdopen(fd, 'wb') as out:
                remaining = size
                while remaining:
                    chunk = src_stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ContainerFileError('上传中断，请重试', 400)
                    out.write(chunk)
                    remaining -= len(chunk)
            if expected and (not host.exists() or files_worker.stamp(host) != expected):
                raise ContainerFileError('文件已更新，请重新打开', 409)
            if not expected and q.get('conflict') != 'replace' and (host.exists() or host.is_symlink()):
                raise ContainerFileError('已存在同名文件，请重新选择处理方式', 409)
            os.replace(temporary, host)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return self._info(virtual, host)

    def _transfer(self, op: str, q: dict) -> dict:
        src_v, src_h = self._resolve(q.get('source'))
        dst_v, dst_h = self._resolve(q.get('destination'))
        if op == 'move':
            self._writable(src_v, src_h, entry=True)
        self._writable(dst_v, dst_h, entry=True)
        if not src_h.exists() and not src_h.is_symlink():
            raise ContainerFileError('源文件不存在', 404)
        src_res, dst_res = src_h.resolve(), dst_h.resolve()
        if dst_res == src_res or (src_h.is_dir() and src_res in dst_res.parents):
            raise ContainerFileError('不能移动或复制到自身内部', 400)
        dst_v, dst_h = self._destination(dst_v, dst_h, q.get('conflict'))
        dst_h.parent.mkdir(parents=True, exist_ok=True)
        if op == 'move':
            shutil.move(str(src_h), str(dst_h))
        elif src_h.is_symlink():
            dst_h.symlink_to(os.readlink(src_h))
        elif src_h.is_dir():
            shutil.copytree(src_h, dst_h, symlinks=True, ignore=_ignore_junctions if os.name == "nt" else None)
        else:
            shutil.copy2(src_h, dst_h)
        return self._info(dst_v, dst_h)

    def _trash(self, q: dict) -> dict:
        virtual, host = self._resolve(q.get('path'))
        self._writable(virtual, host, entry=True)
        if virtual == layout.TRASH or virtual.startswith(layout.TRASH + '/'):
            raise ContainerFileError('请在回收站中还原或永久删除', 400)
        if not host.exists() and not host.is_symlink():
            raise ContainerFileError('文件不存在', 404)
        token = uuid.uuid4().hex
        box = self._trash_dir / token
        box.mkdir(parents=True, exist_ok=True)
        meta = {'id': token, 'name': host.name, 'path': virtual, 'deleted_at': time.time()}
        (box / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
        try:
            shutil.move(str(host), str(box / 'item'))
        except Exception:
            shutil.rmtree(box, ignore_errors=True)
            raise
        return meta

    def _download(self, q: dict) -> dict:
        raw_paths = q.get('paths') or ([q.get('path')] if q.get('path') else [])
        resolved = [self._resolve(v) for v in raw_paths]
        if not resolved:
            raise ContainerFileError('文件不存在', 404)
        if len(resolved) > 1 or resolved[0][1].is_dir():
            with tempfile.NamedTemporaryFile(prefix='pulla-download-', suffix='.zip', delete=False) as out:
                temporary = Path(out.name)
            try:
                with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as z:
                    used: set[str] = set()
                    for _, src in resolved:
                        prefix = src.name
                        if prefix in used:
                            prefix = f'{len(used) + 1}-{prefix}'
                        used.add(prefix)
                        if src.is_dir():
                            z.writestr(prefix + '/', '')
                            for base, dirs, names in os.walk(src, followlinks=False):
                                dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink() and not _junction(Path(base) / d)]
                                for directory in dirs:
                                    child = Path(base) / directory
                                    z.writestr(prefix + '/' + child.relative_to(src).as_posix() + '/', '')
                                for name in names:
                                    child = Path(base) / name
                                    if not child.is_symlink() and not _junction(child) and child.is_file():
                                        z.write(child, prefix + '/' + child.relative_to(src).as_posix())
                        elif src.is_file():
                            z.write(src, prefix)
                        else:
                            raise ContainerFileError('文件不存在', 404)
                return {
                    'ok': True,
                    'name': (resolved[0][1].name if len(resolved) == 1 else '文件') + '.zip',
                    'mime': 'application/zip',
                    'size': temporary.stat().st_size,
                    'local_path': temporary,
                }
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        virtual, host = resolved[0]
        if not host.is_file():
            raise ContainerFileError('文件不存在', 404)
        meta = self._info(virtual, host)
        with tempfile.NamedTemporaryFile(prefix='pulla-download-', delete=False) as out:
            temporary = Path(out.name)
        try:
            shutil.copyfile(host, temporary)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        meta['ok'] = True
        meta['size'] = temporary.stat().st_size
        meta['local_path'] = temporary
        return meta

    def call(self, operation: str, *, upload_stream=None, **args):
        try:
            if operation == 'list':
                return self._list(args)
            if operation == 'stat':
                virtual, host = self._resolve(args.get('path'))
                if not host.exists() and not host.is_symlink():
                    raise ContainerFileError('文件不存在', 404)
                return self._info(virtual, host)
            if operation == 'preview':
                return self._preview(args)
            if operation == 'mkdir':
                virtual, host = self._resolve(args.get('path'))
                self._writable(virtual, host, entry=True)
                virtual, host = self._destination(virtual, host, args.get('conflict'))
                host.mkdir(parents=True, exist_ok=True)
                return self._info(virtual, host)
            if operation == 'write':
                return self._write(args, upload_stream)
            if operation in {'copy', 'move'}:
                return self._transfer(operation, args)
            if operation == 'trash':
                return self._trash(args)
            if operation == 'trash_list':
                rows = []
                if self._trash_dir.exists():
                    for box in self._trash_dir.iterdir():
                        if box.is_symlink() or (box / 'meta.json').is_symlink():
                            continue
                        try:
                            rows.append(json.loads((box / 'meta.json').read_text(encoding='utf-8')))
                        except (OSError, ValueError):
                            continue
                return {'items': sorted(rows, key=lambda r: r['deleted_at'], reverse=True)}
            if operation in {'restore', 'purge'}:
                token = str(args.get('id') or '')
                if len(token) != 32 or any(c not in '0123456789abcdef' for c in token):
                    raise ContainerFileError('无效的回收站项目', 400)
                box = self._trash_dir / token
                if not box.is_dir() or box.is_symlink() or (box / 'meta.json').is_symlink():
                    raise ContainerFileError('回收站项目不存在', 404)
                if operation == 'purge':
                    shutil.rmtree(box)
                    return {'ok': True}
                meta = json.loads((box / 'meta.json').read_text(encoding='utf-8'))
                dst_v, dst_h = self._resolve(meta['path'])
                self._writable(dst_v, dst_h, entry=True)
                dst_v, dst_h = self._destination(dst_v, dst_h, args.get('conflict'))
                dst_h.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(box / 'item'), str(dst_h))
                shutil.rmtree(box)
                return self._info(dst_v, dst_h)
            if operation == 'download':
                return self._download(args)
            raise ContainerFileError('未知文件操作', 400)
        except ContainerFileError:
            raise
        except PermissionError as exc:
            raise ContainerFileError(str(exc), 403) from None
        except FileNotFoundError as exc:
            raise ContainerFileError(str(exc), 404) from None
        except OSError as exc:
            raise ContainerFileError(str(exc), 500) from None


class ContainerFiles:
    def __init__(self, data_dir, actor, *, manager=None, environ=None):
        self.data_dir = Path(data_dir)
        self.actor = actor
        self._environ = environ
        self._explicit_manager = manager
        self.manager = manager

    def call(self, operation, *, upload_stream=None, **args):
        if self._explicit_manager is None and runtime_mode(self._environ) == 'local':
            return _LocalFiles(self.data_dir, self.actor).call(operation, upload_stream=upload_stream, **args)
        manager = self.manager or manager_for(self.data_dir)
        self.manager = manager
        try:
            manager.ensure(self.actor)
        except ContainerError as exc:
            raise ContainerFileError(str(exc), 503) from exc
        manager.begin(self.actor)
        # The account container runs this as a standalone program without the server package.
        from pulla import tabular
        code = Path(files_worker.__file__).read_text(encoding='utf-8').replace(
            "from pulla.tabular import workbook_page", Path(tabular.__file__).read_text(encoding='utf-8'))

        temporary, lease = None, None
        try:
            cmd, lease = manager.managed_command(self.actor, ['python3', '-I', '-c', code])
            with tempfile.TemporaryFile() as errors, tempfile.TemporaryFile() as incoming:
                incoming.write((json.dumps(dict(args, op=operation)) + '\n').encode())
                if upload_stream is not None:
                    shutil.copyfileobj(upload_stream, incoming)
                incoming.seek(0)
                proc = subprocess.Popen(cmd, stdin=incoming, stdout=subprocess.PIPE, stderr=errors)
                def abort():
                    lease.close()  # stop the process tree inside Docker too
                    if proc.poll() is None:
                        proc.kill()
                timer = threading.Timer(180, abort)
                timer.daemon = True
                timer.start()
                try:
                    line = proc.stdout.readline()
                    if not line:
                        raise ContainerFileError('容器文件服务无响应，请刷新重试', 503)
                    result = json.loads(line)
                    if not result.get('ok'):
                        raise ContainerFileError(result.get('error') or '文件操作失败', int(result.get('status') or 400))
                    if operation == 'download':
                        with tempfile.NamedTemporaryFile(prefix='pulla-download-', delete=False) as out:
                            temporary = Path(out.name)
                            shutil.copyfileobj(proc.stdout, out, 1024 * 1024)
                        result['local_path'] = temporary
                        if temporary.stat().st_size != result['size']:
                            raise ContainerFileError('下载期间文件发生变化或传输中断，请重试', 409)
                    if proc.wait(timeout=180) != 0:
                        raise ContainerFileError('文件操作未完成，请重试', 503)
                    return result if operation == 'download' else result['result']
                except Exception:
                    if temporary:
                        temporary.unlink(missing_ok=True)
                    raise
                finally:
                    timer.cancel()
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    proc.stdout.close()
        except ContainerError as exc:
            raise ContainerFileError(str(exc), 503) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ContainerFileError('无法访问容器文件，请稍后重试', 503) from exc
        finally:
            if lease is not None:
                lease.close()
            manager.end(self.actor)
