"""Native Windows 10+ process boundary. Run the launcher in a separate process.

CreateProcessW receives the package token, job and inherited pipe list atomically.
Only the launcher holds the job handle. Killing it also stops the whole child tree.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

_PTR = c.c_void_p
_SIZE = c.c_size_t
_SDK_SPEC = "PULLA_WINDOWS_CLI"
_INTERNET_CLIENT = "S-1-15-3-1"
_PRIVATE_NETWORK_CLIENT_SERVER = "S-1-15-3-3"


def policy(writable, read, network, *, allow_lan=False):
    rw = sorted({os.path.normcase(str(p)) for p in writable})
    ro = sorted({os.path.normcase(str(p)) for p in read})
    if not rw:
        raise ValueError("缺少账号工作目录")
    # Separate identities also prevent a shell from inheriting the CLI or browser ACL.
    key = json.dumps([rw, ro, network]).encode()
    # Network capabilities belong to each new token. Keep the account profile
    # and its existing file ACLs stable across upgrades.
    sids = [_INTERNET_CLIENT] if network else []
    if network and allow_lan:
        sids.append(_PRIVATE_NETWORK_CLIENT_SERVER)
    return dict(name="Pulla." + hashlib.sha256(key).hexdigest()[:32], rw=rw, ro=ro, network_sids=sids)


def command(argv, spec):
    # The base interpreter avoids a venv redirector between Popen and the job owner.
    if spec["network_sids"]:
        _prepare(spec)
    return [sys._base_executable, "-I", "-S", __file__, json.dumps(spec), *map(str, argv)]


def sdk_wrapper(cli, spec, env):
    """Return the signed base Python interpreter as the sandboxed CLI executable.

    Console-script .exe wrappers (pulla-sandbox.exe) are unsigned and blocked by Smart App
    Control (WinError 4551) on managed Windows machines, and are absent in source/editable
    checkouts. sdkhost.sandbox_transport.WindowsSandboxCLITransport passes windows_sandbox.py
    right after the interpreter flags and forwards the remaining SDK CLI arguments here.
    """
    _prepare(spec)
    keys = [*env, "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"]
    env[_SDK_SPEC] = json.dumps([str(cli), spec, keys])
    return sys._base_executable


class _Sid(c.Structure):
    _fields_ = [("sid", _PTR), ("attributes", w.DWORD)]


class _Capabilities(c.Structure):
    _fields_ = [("package", _PTR), ("caps", c.POINTER(_Sid)), ("count", w.DWORD), ("reserved", w.DWORD)]


class _Startup(c.Structure):
    # STARTUPINFOEXW, with the embedded STARTUPINFOW flattened.
    _fields_ = [("cb", w.DWORD), ("reserved", _PTR), ("desktop", _PTR), ("title", _PTR),
                ("geometry", w.DWORD * 7), ("flags", w.DWORD), ("show", w.WORD),
                ("reserved_size", w.WORD), ("reserved_data", _PTR), ("stdin", w.HANDLE),
                ("stdout", w.HANDLE), ("stderr", w.HANDLE), ("attributes", _PTR)]


class _Process(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class _Limits(c.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", c.c_int64 * 2), ("flags", w.DWORD), ("working_set", _SIZE * 2),
                ("active", w.DWORD), ("affinity", _SIZE), ("priority", w.DWORD),
                ("scheduling", w.DWORD), ("io", c.c_uint64 * 6), ("memory", _SIZE * 4)]


class _Trustee(c.Structure):
    _fields_ = [("multiple", _PTR), ("op", w.DWORD), ("form", w.DWORD), ("kind", w.DWORD), ("name", _PTR)]


class _ExplicitAccess(c.Structure):
    _fields_ = [("permissions", w.DWORD), ("mode", w.DWORD), ("inheritance", w.DWORD), ("trustee", _Trustee)]


class _UnicodeString(c.Structure):
    _fields_ = [("length", w.USHORT), ("maximum_length", w.USHORT), ("buffer", w.LPWSTR)]


class _ObjectAttributes(c.Structure):
    _fields_ = [
        ("length", w.ULONG),
        ("root_directory", w.HANDLE),
        ("object_name", c.POINTER(_UnicodeString)),
        ("attributes", w.ULONG),
        ("security_descriptor", _PTR),
        ("security_qos", _PTR),
    ]


@lru_cache(maxsize=1)
def _winapi():
    kernel = c.WinDLL("kernel32", use_last_error=True)
    userenv = c.WinDLL("userenv", use_last_error=True)
    adv = c.WinDLL("advapi32", use_last_error=True)
    userenv.CreateAppContainerProfile.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, _PTR, w.DWORD, c.POINTER(_PTR)]
    userenv.CreateAppContainerProfile.restype = w.LONG
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [w.LPCWSTR, c.POINTER(_PTR)]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = w.LONG
    userenv.DeleteAppContainerProfile.argtypes = [w.LPCWSTR]
    userenv.DeleteAppContainerProfile.restype = w.LONG
    adv.ConvertSidToStringSidW.argtypes = [_PTR, c.POINTER(w.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = w.BOOL
    adv.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, c.POINTER(_PTR)]
    adv.ConvertStringSidToSidW.restype = w.BOOL
    adv.FreeSid.argtypes = [_PTR]
    adv.FreeSid.restype = _PTR
    adv.GetKernelObjectSecurity.argtypes = [w.HANDLE, w.DWORD, _PTR, w.DWORD, c.POINTER(w.DWORD)]
    adv.GetKernelObjectSecurity.restype = w.BOOL
    adv.GetSecurityDescriptorDacl.argtypes = [_PTR, c.POINTER(w.BOOL), c.POINTER(_PTR), c.POINTER(w.BOOL)]
    adv.GetSecurityDescriptorDacl.restype = w.BOOL
    adv.SetEntriesInAclW.argtypes = [w.ULONG, c.POINTER(_ExplicitAccess), _PTR, c.POINTER(_PTR)]
    adv.SetEntriesInAclW.restype = w.DWORD
    adv.InitializeSecurityDescriptor.argtypes = [_PTR, w.DWORD]
    adv.InitializeSecurityDescriptor.restype = w.BOOL
    adv.SetSecurityDescriptorDacl.argtypes = [_PTR, w.BOOL, _PTR, w.BOOL]
    adv.SetSecurityDescriptorDacl.restype = w.BOOL
    adv.SetKernelObjectSecurity.argtypes = [w.HANDLE, w.DWORD, _PTR]
    adv.SetKernelObjectSecurity.restype = w.BOOL
    adv.GetNamedSecurityInfoW.argtypes = [w.LPCWSTR, c.c_int, w.DWORD, c.POINTER(_PTR), c.POINTER(_PTR),
                                          c.POINTER(_PTR), c.POINTER(_PTR), c.POINTER(_PTR)]
    adv.GetNamedSecurityInfoW.restype = w.DWORD
    adv.SetFileSecurityW.argtypes = [w.LPCWSTR, w.DWORD, _PTR]
    adv.SetFileSecurityW.restype = w.BOOL
    kernel.LocalFree.argtypes = [_PTR]
    kernel.LocalFree.restype = _PTR
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, _PTR, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.GetLogicalDrives.argtypes = []
    kernel.GetLogicalDrives.restype = w.DWORD
    kernel.CreateJobObjectW.argtypes = [_PTR, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, _PTR, w.DWORD]
    kernel.SetInformationJobObject.restype = w.BOOL
    kernel.GetStdHandle.argtypes = [w.DWORD]
    kernel.GetStdHandle.restype = w.HANDLE
    kernel.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
    kernel.SetHandleInformation.restype = w.BOOL
    kernel.InitializeProcThreadAttributeList.argtypes = [_PTR, w.DWORD, w.DWORD, c.POINTER(_SIZE)]
    kernel.InitializeProcThreadAttributeList.restype = w.BOOL
    kernel.UpdateProcThreadAttribute.argtypes = [_PTR, w.DWORD, _SIZE, _PTR, _SIZE, _PTR, c.POINTER(_SIZE)]
    kernel.UpdateProcThreadAttribute.restype = w.BOOL
    kernel.DeleteProcThreadAttributeList.argtypes = [_PTR]
    kernel.DeleteProcThreadAttributeList.restype = None
    kernel.CreateProcessW.argtypes = [w.LPCWSTR, _PTR, _PTR, _PTR, w.BOOL, w.DWORD, _PTR, w.LPCWSTR, _PTR, _PTR]
    kernel.CreateProcessW.restype = w.BOOL
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
    kernel.GetExitCodeProcess.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    return kernel, userenv, adv


@lru_cache(maxsize=1)
def _ntapi():
    nt = c.WinDLL("ntdll", use_last_error=True)
    nt.NtOpenDirectoryObject.argtypes = [c.POINTER(w.HANDLE), w.DWORD, c.POINTER(_ObjectAttributes)]
    nt.NtOpenDirectoryObject.restype = w.LONG
    nt.NtOpenSymbolicLinkObject.argtypes = [c.POINTER(w.HANDLE), w.DWORD, c.POINTER(_ObjectAttributes)]
    nt.NtOpenSymbolicLinkObject.restype = w.LONG
    return nt


def _check(ok, step=""):
    if not ok:
        err = c.WinError(c.get_last_error())
        if step:
            raise OSError(err.winerror, f"{step}: {err.strerror}") from err
        raise err


def _profile(name):
    _, userenv, _ = _winapi()
    package = _PTR()
    result = userenv.CreateAppContainerProfile(name, name, name, None, 0, c.byref(package))
    if result & 0xffffffff == 0x800700B7:  # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS)
        result = userenv.DeriveAppContainerSidFromAppContainerName(name, c.byref(package))
    if result:
        raise c.WinError(result)
    return package


_REPARSE_POINT_ATTR = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
_MASK_MODIFY = 0x001F01FF    # FILE_ALL_ACCESS / standard Modify+write-dac for sandbox-owned paths
_MASK_RX = 0x1200A9          # Read & Execute
_MASK_READ_ATTR = 0x80       # FILE_READ_ATTRIBUTES only (lstat/realpath without directory listing)


def _extended(path_str):
    s = str(path_str)
    if s.startswith("\\\\?\\"):
        return s
    return "\\\\?\\" + os.path.abspath(s)


def _apply_dacl_entry(ext_path, sid, permission_mask, inheritance):
    """Apply or revoke explicit DACL entries for one SID on one object, without tree propagation.

    Uses Win32 security APIs on extended-length paths so paths beyond MAX_PATH and
    reparse points never fail like `icacls /T` did. `permission_mask=None` revokes.
    """
    kernel, _, adv = _winapi()
    sid_ptr = _PTR()
    if not adv.ConvertStringSidToSidW(sid, c.byref(sid_ptr)):
        raise c.WinError(c.get_last_error())
    sd = _PTR()
    old_dacl = _PTR()
    acl1 = _PTR()
    acl2 = _PTR()
    try:
        rc = adv.GetNamedSecurityInfoW(ext_path, 1, 4, None, None, c.byref(old_dacl), None, c.byref(sd))
        if rc:
            raise OSError(rc, f"GetNamedSecurityInfoW: {c.WinError(rc).strerror}")
        revoke = _ExplicitAccess(0, 4, 0, _Trustee(None, 0, 0, 0, sid_ptr))  # REVOKE_ACCESS
        rc = adv.SetEntriesInAclW(1, c.byref(revoke), old_dacl if old_dacl.value else None, c.byref(acl1))
        if rc:
            raise OSError(rc, f"SetEntriesInAclW: {c.WinError(rc).strerror}")
        target = acl1
        if permission_mask is not None:
            ea = _ExplicitAccess(permission_mask, 1, inheritance, _Trustee(None, 0, 0, 0, sid_ptr))  # GRANT_ACCESS
            rc = adv.SetEntriesInAclW(1, c.byref(ea), target if target.value else None, c.byref(acl2))
            if rc:
                raise OSError(rc, f"SetEntriesInAclW: {c.WinError(rc).strerror}")
            target = acl2
        nsd = c.create_string_buffer(64)
        if not adv.InitializeSecurityDescriptor(nsd, 1):
            raise c.WinError(c.get_last_error())
        if not adv.SetSecurityDescriptorDacl(nsd, True, target if target.value else None, False):
            raise c.WinError(c.get_last_error())
        if not adv.SetFileSecurityW(ext_path, 4, nsd):
            raise c.WinError(c.get_last_error())
    finally:
        for ptr in (acl2, acl1):
            if ptr.value:
                kernel.LocalFree(ptr)
        if sd.value:
            kernel.LocalFree(sd)
        kernel.LocalFree(sid_ptr)


def _acl(path, sid, permission):
    system = Path(os.environ["SYSTEMROOT"])
    shared = [system, *(Path(os.environ[k]) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ)]
    if path.resolve(strict=True) != path or path.parent == path or path.drive.startswith("\\"):
        raise ValueError("Windows 沙箱只支持已验证的本地目录")
    if any(path.is_relative_to(root) for root in shared):
        if permission == "M":
            raise ValueError("账号文件不能存放在 Windows 系统或应用目录")
        return  # System installations already grant package RX. Never edit their ACLs.
    mask = _MASK_MODIFY if permission == "M" else _MASK_RX
    root_ext = _extended(path)
    _apply_dacl_entry(root_ext, sid, mask, 3 if path.is_dir() else 0)
    if not path.is_dir():
        return
    skipped = 0
    stack = [root_ext]
    while stack:
        cur = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            skipped += 1
            continue
        for entry in entries:
            child = entry.path
            try:
                st = os.lstat(child)
            except OSError:
                skipped += 1
                continue
            attrs = st.st_file_attributes
            # Never traverse or modify reparse points (symlinks, junctions) from inside the tree:
            # they can point outside the sandbox boundary or use '/' targets that confuse tools.
            if attrs & _REPARSE_POINT_ATTR:
                continue
            is_dir = bool(attrs & 0x10)
            try:
                _apply_dacl_entry(child, sid, mask, 3 if is_dir else 0)
            except OSError:
                skipped += 1
            if is_dir:
                stack.append(child)
    if skipped:
        print(f"windows_sandbox: skipped {skipped} inaccessible item(s) under {path}", file=sys.stderr)


@lru_cache(maxsize=512)
def _grant_once(path, sid, permission, inode):
    # File IDs change when an account folder is replaced. Avoid reapplying
    # inheritable ACLs to every file in the Python runtime on every command.
    _acl(path, sid, permission)


@lru_cache(maxsize=4096)
def _grant_traverse(path_text, sid):
    """Allow AppContainer processes to lstat ancestors when resolving paths (realpathSync).

    Grants only FILE_READ_ATTRIBUTES on the directory object itself (no inheritance,
    no FILE_LIST_DIRECTORY, no READ_CONTROL), matching macOS Seatbelt file-read-metadata
    on ancestors: directory names cannot be listed and child contents stay inaccessible.
    """
    path = Path(path_text)
    system = Path(os.environ["SYSTEMROOT"])
    shared = [system, *(Path(os.environ[k]) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ)]
    if any(path == root or path.is_relative_to(root) for root in shared):
        return
    try:
        st = os.lstat(_extended(path))
    except OSError:
        return
    if st.st_file_attributes & _REPARSE_POINT_ATTR:
        return
    _apply_dacl_entry(_extended(path), sid, _MASK_READ_ATTR, 0)


def _grant_ancestors(path, sid):
    for parent in path.parents:
        _grant_traverse(str(parent), sid)


def _revoke_temporary(spec, temporary_sid):
    system = Path(os.environ["SYSTEMROOT"])
    shared = [system, *(Path(os.environ[k]) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ)]
    seen_parents = set()
    for raw in spec["ro"]:
        p = Path(raw)
        try:
            _apply_dacl_entry(_extended(p), temporary_sid, None, 0)
        except OSError:
            pass
        for parent in p.parents:
            key = str(parent).lower()
            if key in seen_parents:
                continue
            seen_parents.add(key)
            if any(parent == root or parent.is_relative_to(root) for root in shared):
                continue
            try:
                st = os.lstat(_extended(parent))
            except OSError:
                continue
            if st.st_file_attributes & _REPARSE_POINT_ATTR:
                continue
            try:
                _apply_dacl_entry(_extended(parent), temporary_sid, None, 0)
            except OSError:
                pass


_INVALID_HANDLES = (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)
_PACKAGE_SIDS = ("S-1-15-2-1", "S-1-15-2-2")


def _open_nt_object(opener, nt_path):
    handle = w.HANDLE()
    name_buf = c.create_unicode_buffer(nt_path)
    us = _UnicodeString(len(nt_path) * 2, (len(nt_path) + 1) * 2, c.cast(name_buf, w.LPWSTR))
    oa = _ObjectAttributes(c.sizeof(_ObjectAttributes), None, c.pointer(us), 0x40, None, None)
    if opener(c.byref(handle), 0x00020000 | 0x00040000, c.byref(oa)) != 0:
        return None
    return handle.value


def _grant_kernel_handle(handle, permissions):
    """Grant AppContainer package SIDs access on a securable kernel handle when elevated."""
    if handle in _INVALID_HANDLES:
        return
    kernel, _, adv = _winapi()
    sids = []
    new_acl = _PTR()
    try:
        sd_size = w.DWORD()
        adv.GetKernelObjectSecurity(handle, 4, None, 0, c.byref(sd_size))
        if not sd_size.value:
            return
        sd_buf = c.create_string_buffer(sd_size.value)
        _check(adv.GetKernelObjectSecurity(handle, 4, sd_buf, sd_size, c.byref(sd_size)), "GetKernelObjectSecurity")
        present, defaulted, prev_acl = w.BOOL(), w.BOOL(), _PTR()
        _check(adv.GetSecurityDescriptorDacl(sd_buf, c.byref(present), c.byref(prev_acl), c.byref(defaulted)),
               "GetSecurityDescriptorDacl")
        if not present.value:
            return
        for sddl in _PACKAGE_SIDS:
            sid = _PTR()
            _check(adv.ConvertStringSidToSidW(sddl, c.byref(sid)), "ConvertStringSidToSidW")
            sids.append(sid)
        entries = (_ExplicitAccess * len(sids))(
            *(_ExplicitAccess(permissions, 1, 0, _Trustee(None, 0, 0, 2, sid)) for sid in sids)
        )
        rc = adv.SetEntriesInAclW(len(entries), entries, prev_acl if prev_acl.value else None, c.byref(new_acl))
        if rc:
            raise c.WinError(rc)
        new_sd = c.create_string_buffer(64)
        _check(adv.InitializeSecurityDescriptor(new_sd, 1), "InitializeSecurityDescriptor")
        _check(adv.SetSecurityDescriptorDacl(new_sd, True, new_acl, False), "SetSecurityDescriptorDacl")
        _check(adv.SetKernelObjectSecurity(handle, 4, new_sd), "SetKernelObjectSecurity")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
    finally:
        if new_acl.value:
            kernel.LocalFree(new_acl)
        for sid in sids:
            kernel.LocalFree(sid)
        kernel.CloseHandle(handle)


@lru_cache(maxsize=1)
def _allow_sandbox_devices():
    """Grant AppContainer SIDs NUL and DOS path resolution rights when running elevated."""
    kernel, _, _ = _winapi()
    nt = _ntapi()
    # AppContainer restricts \Device\Null and DOS-volume MountPointManager resolution
    # needed by BusyBox/Git and Rust std::fs::canonicalize (VOLUME_NAME_DOS).
    _grant_kernel_handle(kernel.CreateFileW(r"\\.\NUL", 0x00060000, 7, None, 3, 0, None), 0xE0000000)
    _grant_kernel_handle(kernel.CreateFileW(r"\\.\MountPointManager", 0x00060000, 7, None, 3, 0, None), 0x00120089)
    _grant_kernel_handle(_open_nt_object(nt.NtOpenDirectoryObject, r"\GLOBAL??"), 0x00020003)
    _grant_kernel_handle(_open_nt_object(nt.NtOpenSymbolicLinkObject, r"\GLOBAL??\MountPointManager"), 0x00020001)
    drives = kernel.GetLogicalDrives()
    for index in range(26):
        if drives & (1 << index):
            drive = chr(ord("A") + index)
            _grant_kernel_handle(_open_nt_object(nt.NtOpenSymbolicLinkObject, rf"\GLOBAL??\{drive}:"), 0x00020001)


def _prepare(spec, temporary_sid=None):
    _allow_sandbox_devices()
    kernel, _, adv = _winapi()
    if temporary_sid is not None:
        sid_text = temporary_sid
        package = None
        for permission, paths in (("M", spec["rw"]), ("RX", spec["ro"])):
            for raw in paths:
                path = Path(raw)
                _acl(path, sid_text, permission)
                for parent in path.parents:
                    _grant_traverse_for_temporary(str(parent), sid_text)
        return sid_text
    package = _profile(spec["name"])
    sid = w.LPWSTR()
    try:
        _check(adv.ConvertSidToStringSidW(package, c.byref(sid)), "ConvertSidToStringSidW")
        grant = _grant_once if spec["network_sids"] else (lambda p, s, perm, _ino: _acl(p, s, perm))
        for permission, paths in (("M", spec["rw"]), ("RX", spec["ro"])):
            for raw in paths:
                path = Path(raw)
                grant(path, sid.value, permission, path.stat().st_ino)
                for parent in path.parents:
                    _grant_traverse(str(parent), sid.value)
        return sid.value
    finally:
        adv.FreeSid(package)
        kernel.LocalFree(sid)


def _grant_traverse_for_temporary(path_text, temporary_sid):
    path = Path(path_text)
    system = Path(os.environ["SYSTEMROOT"])
    shared = [system, *(Path(os.environ[k]) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ)]
    if any(path == root or path.is_relative_to(root) for root in shared):
        return
    try:
        st = os.lstat(_extended(path))
    except OSError:
        return
    if st.st_file_attributes & _REPARSE_POINT_ATTR:
        return
    _apply_dacl_entry(_extended(path), temporary_sid, _MASK_READ_ATTR, 0)


def job_command(argv):
    """Run a command under a kill-on-close Job Object without AppContainer token restrictions.

    Used where child processes require Windows named-pipe IPC (Chromium Mojo, Node stdio pipes),
    which Windows blocks for named AppContainer profiles created without package identity.
    Process lifetime is still bound to this launcher holding the Job handle.
    """
    return [sys._base_executable, "-I", "-S", __file__, "--job-only", *[str(a) for a in argv]]


def _launch_job_only(argv, env):
    kernel, _, _ = _winapi()
    job = w.HANDLE(kernel.CreateJobObjectW(None, None))
    _check(job, "CreateJobObjectW")
    try:
        limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)), "SetInformationJobObject")
        raw_handles = [kernel.GetStdHandle(n & 0xFFFFFFFF) for n in (-10, -11, -12)]
        handles = [0 if h in (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF) else h for h in raw_handles]
        unique = [h for h in dict.fromkeys(handles) if h]
        for handle in unique:
            _check(kernel.SetHandleInformation(w.HANDLE(handle), 1, 1), "SetHandleInformation")
        attrs = [(0x2000D, job)]  # PROC_THREAD_ATTRIBUTE_JOB_LIST
        if unique:
            pipes = (w.HANDLE * len(unique))(*unique)
            attrs.insert(0, (0x20002, pipes))  # PROC_THREAD_ATTRIBUTE_HANDLE_LIST
        size = _SIZE()
        kernel.InitializeProcThreadAttributeList(None, len(attrs), 0, c.byref(size))
        buf = c.create_string_buffer(size.value)
        _check(kernel.InitializeProcThreadAttributeList(buf, len(attrs), 0, c.byref(size)), "InitializeProcThreadAttributeList")
        try:
            for key, item in attrs:
                if key == 0x20002:
                    _check(kernel.UpdateProcThreadAttribute(buf, 0, key, item, c.sizeof(pipes), None, None),
                           "UpdateProcThreadAttribute(HANDLE_LIST)")
                else:
                    _check(kernel.UpdateProcThreadAttribute(buf, 0, key, c.byref(job), c.sizeof(job), None, None),
                           "UpdateProcThreadAttribute(JOB_LIST)")
            startup_flags = subprocess.STARTF_USESTDHANDLES if unique else 0
            startup = _Startup(cb=c.sizeof(_Startup), flags=startup_flags,
                               stdin=handles[0], stdout=handles[1], stderr=handles[2], attributes=c.addressof(buf))
            proc = _Process()
            exe = shutil.which(argv[0], path=env.get("PATH"))
            if not exe or Path(exe).suffix.lower() != ".exe":
                raise RuntimeError("沙箱启动需要可执行程序 .exe")
            line = c.create_unicode_buffer(subprocess.list2cmdline([exe, *argv[1:]]))
            block = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())))
            flags = 0x00080000 | 0x400 | subprocess.CREATE_NO_WINDOW
            _check(kernel.CreateProcessW(exe, line, None, None, bool(unique), flags, block, os.getcwd(),
                                         c.byref(startup), c.byref(proc)),
                   f"CreateProcessW({exe})")
        finally:
            kernel.DeleteProcThreadAttributeList(buf)
        kernel.CloseHandle(w.HANDLE(proc.thread))
        process = w.HANDLE(proc.process)
        try:
            _check(kernel.WaitForSingleObject(process, 0xFFFFFFFF) == 0, "WaitForSingleObject")
            code = w.DWORD()
            _check(kernel.GetExitCodeProcess(process, c.byref(code)), "GetExitCodeProcess")
            return code.value
        finally:
            kernel.CloseHandle(process)
    finally:
        kernel.CloseHandle(job)


def _launch(spec, argv, env):
    kernel, userenv, adv = _winapi()
    name = spec["name"]
    # Offline processors have one-shot directories. Remove their temporary
    # distribution grants and profile when the job exits.
    temporary = None
    if not spec["network_sids"]:
        package_tmp = _profile(spec["name"])
        s_tmp = w.LPWSTR()
        try:
            _check(adv.ConvertSidToStringSidW(package_tmp, c.byref(s_tmp)), "ConvertSidToStringSidW")
            temporary = s_tmp.value
        finally:
            adv.FreeSid(package_tmp)
            kernel.LocalFree(s_tmp)
        _prepare(spec, temporary_sid=temporary)
    package = _PTR()
    result = userenv.DeriveAppContainerSidFromAppContainerName(name, c.byref(package))
    if result:
        raise c.WinError(result)
    job = w.HANDLE(kernel.CreateJobObjectW(None, None))
    _check(job, "CreateJobObjectW")
    allocated = []
    try:
        # SECURITY_CAPABILITIES points to a contiguous SID_AND_ATTRIBUTES array.
        # Keep all SIDs alive until CreateProcessW has consumed the attributes.
        for capability in spec["network_sids"]:
            sid = _PTR()
            _check(adv.ConvertStringSidToSidW(capability, c.byref(sid)), "ConvertStringSidToSidW")
            allocated.append(sid)
        entries = (_Sid * len(allocated))(*(_Sid(sid, 4) for sid in allocated))  # SE_GROUP_ENABLED
        caps = _Capabilities(package, entries if allocated else None, len(entries), 0)

        limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)), "SetInformationJobObject")
        raw_handles = [kernel.GetStdHandle(n & 0xFFFFFFFF) for n in (-10, -11, -12)]
        handles = [0 if h in (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF) else h for h in raw_handles]
        unique = [h for h in dict.fromkeys(handles) if h]
        for handle in unique:
            _check(kernel.SetHandleInformation(w.HANDLE(handle), 1, 1), "SetHandleInformation")
        attrs = [(0x20009, caps), (0x2000D, job)]
        if unique:
            pipes = (w.HANDLE * len(unique))(*unique)
            attrs.insert(1, (0x20002, pipes))
        size = _SIZE()
        kernel.InitializeProcThreadAttributeList(None, len(attrs), 0, c.byref(size))
        buf = c.create_string_buffer(size.value)
        _check(kernel.InitializeProcThreadAttributeList(buf, len(attrs), 0, c.byref(size)),
               "InitializeProcThreadAttributeList")
        try:
            for key, item in attrs:
                _check(kernel.UpdateProcThreadAttribute(buf, 0, key, c.byref(item), c.sizeof(item), None, None),
                       f"UpdateProcThreadAttribute({hex(key)})")
            startup_flags = subprocess.STARTF_USESTDHANDLES if unique else 0
            startup = _Startup(cb=c.sizeof(_Startup), flags=startup_flags,
                               stdin=handles[0], stdout=handles[1], stderr=handles[2], attributes=c.addressof(buf))
            proc = _Process()
            exe = shutil.which(argv[0], path=env.get("PATH"))
            if not exe or Path(exe).suffix.lower() != ".exe":
                raise RuntimeError("Windows 沙箱需要可执行程序")
            line = c.create_unicode_buffer(subprocess.list2cmdline([exe, *argv[1:]]))
            block = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())))
            flags = 0x00080000 | 0x400 | subprocess.CREATE_NO_WINDOW  # EXTENDED_STARTUPINFO_PRESENT | UNICODE_ENVIRONMENT
            _check(kernel.CreateProcessW(exe, line, None, None, bool(unique), flags, block, os.getcwd(),
                                         c.byref(startup), c.byref(proc)),
                   f"CreateProcessW({exe})")
        finally:
            kernel.DeleteProcThreadAttributeList(buf)
        kernel.CloseHandle(w.HANDLE(proc.thread))
        process = w.HANDLE(proc.process)
        _check(kernel.WaitForSingleObject(process, 0xFFFFFFFF) == 0, "WaitForSingleObject")
        code = w.DWORD()
        _check(kernel.GetExitCodeProcess(process, c.byref(code)), "GetExitCodeProcess")
        kernel.CloseHandle(process)
        return code.value
    finally:
        kernel.CloseHandle(job)
        adv.FreeSid(package)
        for sid in allocated:
            kernel.LocalFree(sid)
        if temporary:
            try:
                _revoke_temporary(spec, temporary)
            finally:
                userenv.DeleteAppContainerProfile(name)


def main():
    if os.name != "nt":
        raise SystemExit("Windows only")
    if _SDK_SPEC in os.environ:
        cli, spec, keys = json.loads(os.environ.pop(_SDK_SPEC))
        return _launch(spec, [cli, *sys.argv[1:]], {k: os.environ[k] for k in keys if k in os.environ})
    if __name__ == "__main__":
        if len(sys.argv) > 1 and sys.argv[1] == "--job-only":
            return _launch_job_only(sys.argv[2:], dict(os.environ))
        return _launch(json.loads(sys.argv[1]), sys.argv[2:], dict(os.environ))
    raise SystemExit("windows_sandbox requires _SDK_SPEC environment or explicit command arguments")


if __name__ == "__main__":
    sys.exit(main())
