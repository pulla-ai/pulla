"""Account-scoped gateway to real container files (never a host fallback)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

from pulla.container.docker import manager_for, ContainerError
from pulla.container import files_worker


class ContainerFileError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ContainerFiles:
    def __init__(self, data_dir, actor, *, manager=None):
        self.actor = actor
        self.manager = manager or manager_for(data_dir)

    def call(self, operation, *, upload_stream=None, **args):
        try:
            self.manager.ensure(self.actor)
        except ContainerError as exc:
            raise ContainerFileError(str(exc), 503) from exc
        self.manager.begin(self.actor)
        code = Path(files_worker.__file__).read_text()
        temporary, lease = None, None
        try:
            cmd, lease = self.manager.managed_command(self.actor, ['python3', '-I', '-c', code])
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
            self.manager.end(self.actor)
