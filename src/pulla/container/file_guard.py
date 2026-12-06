"""Linux Landlock launcher for every SDK shell tool and all its descendants.

No capabilities, user namespaces or second container are needed. Require ABI 3
so truncate/rename/write cannot escape a read-only file grant. Fail closed.
Kernel ABI: https://docs.kernel.org/userspace-api/landlock.html
"""
import base64
import ctypes
import json
import os
from pathlib import Path
import sys

READ = (1 << 0) | (1 << 2) | (1 << 3)
ALL_ABI1 = (1 << 13) - 1
ALL_ABI2 = (1 << 14) - 1
ALL_ABI3 = (1 << 15) - 1
FILE_BASE = (1 << 0) | (1 << 1) | (1 << 2)
FILE_TRUNCATE = 1 << 14


def _abi_masks(abi: int) -> tuple[int, int]:
    """Match Landlock handled_access_fs and file mask to the host kernel ABI."""
    if abi >= 3:
        return ALL_ABI3, FILE_BASE | FILE_TRUNCATE
    if abi == 2:
        return ALL_ABI2, FILE_BASE
    if abi == 1:
        return ALL_ABI1, FILE_BASE
    raise RuntimeError('当前容器内核未启用 Landlock 文件访问隔离（Linux 需 5.13+ 且启用 Landlock；Windows WSL2 请先运行 wsl --update 升级至 6.6+ 内核并重启 Docker Desktop）')


def restrict(policy):
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(444, 0, 0, 1)
    all_mask, file_mask = _abi_masks(abi)

    class Ruleset(ctypes.Structure):
        _fields_ = [('handled_access_fs', ctypes.c_uint64)]

    class Beneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]

    attrs = Ruleset(all_mask)
    fd = libc.syscall(444, ctypes.byref(attrs), ctypes.sizeof(attrs), 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), '无法创建文件隔离规则')
    try:
        def allow(raw, access):
            p = Path(raw)
            if not p.exists():
                return
            parent = os.open(p, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = Beneath(access if p.is_dir() else access & file_mask, parent)
                if libc.syscall(445, fd, 1, ctypes.byref(rule), 0) != 0:
                    raise OSError(ctypes.get_errno(), f'无法应用目录权限：{p}')
            finally:
                os.close(parent)

        # Program/runtime dependencies, not account data or browser state.
        for raw in ('/usr', '/bin', '/sbin', '/lib', '/lib64', '/etc', '/opt', '/sys'):
            allow(raw, READ)
        for raw in ('/pulla/home/.local/lib', '/pulla/home/.local/bin'):
            allow(raw, READ)  # packages installed through account environment settings
        for raw in ('/dev/null', '/dev/zero', '/dev/urandom', '/dev/random', '/dev/tty'):
            allow(raw, file_mask)
        for raw in ('/proc/cpuinfo', '/proc/meminfo', '/proc/stat', '/proc/loadavg'):
            allow(raw, READ)
        for raw in policy.get('read', []):
            allow(raw, READ)
        for raw in policy.get('write', []):
            allow(raw, all_mask)
        if policy.get('list_root'):
            allow('/pulla', 1 << 3)
        # Only the current process' own metadata is readable, never another
        # session's /proc/<pid>/environ or descriptors.
        allow(f'/proc/{os.getpid()}', READ)
        if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), '无法启用文件隔离')
    finally:
        os.close(fd)


def main():
    policy = json.loads(base64.urlsafe_b64decode(sys.argv[1]))
    cwd = Path(policy['cwd']).resolve()
    tmp = cwd / '.pulla' / 'tmp'
    tmp.mkdir(parents=True, exist_ok=True)
    # Keep tool caches and temporary outputs in this session. Account HOME
    # stays outside the grant until explicitly approved.
    tool_home = cwd / '.pulla' / 'home'
    tool_home.mkdir(parents=True, exist_ok=True)
    os.environ.update(TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp), HOME=str(tool_home),
                      XDG_CACHE_HOME=str(tool_home / '.cache'))
    libraries = [str(p) for p in Path('/pulla/home/.local/lib').glob('python*/site-packages')]
    if libraries:
        os.environ['PYTHONPATH'] = os.pathsep.join(libraries)
    os.chdir(cwd)
    restrict(policy)
    os.execv('/bin/bash', ['/bin/bash', '--noprofile', '--norc', '-c', sys.argv[2]])


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'文件访问隔离：{exc}。需要会话目录外的文件时，请先用 RequestFileAccess 申请指定目录的 read 或 write 授权。', file=sys.stderr)
        sys.exit(126)
