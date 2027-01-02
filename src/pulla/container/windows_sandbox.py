"""Native Windows 10+ process boundary. Run the launcher in a separate process.

Process creation binds the account token, job and inherited pipe list atomically.
Only the launcher holds the job handle. Killing it also stops the whole child tree.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack, contextmanager
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

_PTR = c.c_void_p
_SIZE = c.c_size_t
_SDK_SPEC = "PULLA_WINDOWS_CLI"
_INTERNET_CLIENT = "S-1-15-3-1"
_PRIVATE_NETWORK_CLIENT_SERVER = "S-1-15-3-3"


def policy(writable, read, network, *, allow_lan=False, browser=False):
    rw = sorted({os.path.normcase(str(p)) for p in writable})
    ro = sorted({os.path.normcase(str(p)) for p in read})
    if not rw:
        raise ValueError("缺少账号工作目录")
    # Separate identities also prevent a shell from inheriting the CLI or browser ACL.
    key = json.dumps([rw, ro, "browser" if browser else network]).encode()
    # Network capabilities belong to each new token. Keep the account profile
    # and its existing file ACLs stable across upgrades.
    # Desktop Chromium needs AppContainer network capabilities for its egress proxy.
    # Restricted tokens cannot host Chromium (Mojo named-pipe default DACL) or uv's
    # CPython (STATUS_DLL_INIT_FAILED) without adding Administrators as a restricting
    # SID, which would also open Admin-readable host paths.
    if browser and not network:
        raise ValueError("浏览器进程需要联网策略")
    sids = [_INTERNET_CLIENT] if network else []
    if sids and allow_lan:
        sids.append(_PRIVATE_NETWORK_CLIENT_SERVER)
    return dict(name="Pulla." + hashlib.sha256(key).hexdigest()[:32], rw=rw, ro=ro,
                network_sids=sids, browser=browser)


def command(argv, spec):
    # The base interpreter avoids a venv redirector between Popen and the job owner.
    if spec["network_sids"] or spec.get("browser"):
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
    # The SDK merges the host environment again. Omit unreachable desktop
    # proxies from the child allow-list, keeping remote enterprise proxies.
    for key in list(env):
        if key.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"} and _local_proxy(env[key]):
            del env[key]
    keys = [*env, "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"]
    env[_SDK_SPEC] = json.dumps([str(cli), spec, keys])
    return sys._base_executable


def _local_proxy(value):
    from ipaddress import ip_address
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(value if "://" in value else "//" + value).hostname or "").rstrip(".")
        if host == "localhost" or host.endswith(".localhost"):
            return True
        address = ip_address(host)
        return (getattr(address, "ipv4_mapped", None) or address).is_loopback
    except ValueError:
        return False


class _Sid(c.Structure):
    _fields_ = [("sid", _PTR), ("attributes", w.DWORD)]


class _LogonGroup(c.Structure):
    _fields_ = [("count", w.DWORD), ("group", _Sid)]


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


class _Acl(c.Structure):
    _fields_ = [("revision", c.c_ubyte), ("sbz1", c.c_ubyte), ("size", w.WORD),
                ("count", w.WORD), ("sbz2", w.WORD)]


class _AllowedAce(c.Structure):
    _fields_ = [("type", c.c_ubyte), ("flags", c.c_ubyte), ("size", w.WORD),
                ("mask", c.c_uint32), ("sid_start", c.c_uint32)]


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
    adv.GetAce.argtypes = [_PTR, w.DWORD, c.POINTER(_PTR)]
    adv.GetAce.restype = w.BOOL
    adv.DeleteAce.argtypes = [_PTR, w.DWORD]
    adv.DeleteAce.restype = w.BOOL
    adv.EqualSid.argtypes = [_PTR, _PTR]
    adv.EqualSid.restype = w.BOOL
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
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = w.HANDLE
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)]
    adv.OpenProcessToken.restype = w.BOOL
    adv.GetTokenInformation.argtypes = [w.HANDLE, c.c_int, _PTR, w.DWORD, c.POINTER(w.DWORD)]
    adv.GetTokenInformation.restype = w.BOOL
    adv.SetTokenInformation.argtypes = [w.HANDLE, c.c_int, _PTR, w.DWORD]
    adv.SetTokenInformation.restype = w.BOOL
    adv.CreateRestrictedToken.argtypes = [w.HANDLE, w.DWORD, w.DWORD, _PTR, w.DWORD, _PTR,
                                          w.DWORD, c.POINTER(_Sid), c.POINTER(w.HANDLE)]
    adv.CreateRestrictedToken.restype = w.BOOL
    adv.ImpersonateLoggedOnUser.argtypes = [w.HANDLE]
    adv.ImpersonateLoggedOnUser.restype = w.BOOL
    adv.RevertToSelf.argtypes = []
    adv.RevertToSelf.restype = w.BOOL
    adv.CreateProcessAsUserW.argtypes = [w.HANDLE, *kernel.CreateProcessW.argtypes]
    adv.CreateProcessAsUserW.restype = w.BOOL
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
            raise OSError(err.errno, f"{step}: {err.strerror}", None, err.winerror) from err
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
_MASK_MODIFY = 0x1301BF      # Read, Write, Execute and Delete. No WRITE_DAC or WRITE_OWNER.
_MASK_RX = 0x1200A9          # Read & Execute


def _extended(path_str):
    s = str(path_str)
    if s.startswith("\\\\?\\"):
        return s
    return "\\\\?\\" + os.path.abspath(s)


@contextmanager
def _file_dacl(path):
    kernel, _, adv = _winapi()
    sd, dacl = _PTR(), _PTR()
    rc = adv.GetNamedSecurityInfoW(path, 1, 4, None, None, c.byref(dacl), None, c.byref(sd))
    if rc:
        raise c.WinError(rc)
    try:
        yield dacl
    finally:
        kernel.LocalFree(sd)


def _allow_entries(adv, dacl, sid):
    """Yield exact allow ACEs in reverse order so DeleteAce cannot shift the next index."""
    if not dacl.value:
        return
    ace = _PTR()
    for index in reversed(range(_Acl.from_address(dacl.value).count)):
        _check(adv.GetAce(dacl, index, c.byref(ace)), "GetAce")
        if _AllowedAce.from_address(ace.value).type == 0:  # ACCESS_ALLOWED_ACE_TYPE
            if adv.EqualSid(ace.value + _AllowedAce.sid_start.offset, sid):
                yield index


def _apply_dacl_entry(ext_path, sid, permission_mask, inheritance):
    """Change only this identity's allow entries. Never propagate through junctions."""
    kernel, _, adv = _winapi()
    sid_ptr, added = _PTR(), _PTR()
    _check(adv.ConvertStringSidToSidW(sid, c.byref(sid_ptr)), "ConvertStringSidToSidW")
    try:
        with _file_dacl(ext_path) as dacl:
            # REVOKE_ACCESS alone can leave inherited grants behind. The ACL
            # returned by GetNamedSecurityInfo is a private copy for this edit.
            removed = False
            for index in _allow_entries(adv, dacl, sid_ptr):
                _check(adv.DeleteAce(dacl, index), "DeleteAce")
                removed = True
            if permission_mask is None and not removed:
                return
            if permission_mask is not None:
                ea = _ExplicitAccess(permission_mask, 1, inheritance, _Trustee(None, 0, 0, 0, sid_ptr))
                rc = adv.SetEntriesInAclW(1, c.byref(ea), dacl, c.byref(added))
                if rc:
                    raise c.WinError(rc)
                dacl = added
            nsd = c.create_string_buffer(64)
            _check(adv.InitializeSecurityDescriptor(nsd, 1), "InitializeSecurityDescriptor")
            _check(adv.SetSecurityDescriptorDacl(nsd, True, dacl, False), "SetSecurityDescriptorDacl")
            _check(adv.SetFileSecurityW(ext_path, 4, nsd), "SetFileSecurityW")
        if permission_mask is None:
            with _file_dacl(ext_path) as saved:
                if next(_allow_entries(adv, saved, sid_ptr), None) is not None:
                    raise PermissionError("temporary sandbox grant still present after removal")
    finally:
        if added.value:
            kernel.LocalFree(added)
        kernel.LocalFree(sid_ptr)


def _system_path(path):
    return any(path.is_relative_to(Path(os.environ[k]))
               for k in ("SYSTEMROOT", "PROGRAMFILES", "PROGRAMFILES(X86)") if k in os.environ)


def _update_tree(root, sid, mask):
    """Walk parent first for both grant and cleanup, including files created during the job."""
    stack = [root]
    errors = []
    while stack:
        target = stack.pop()
        try:
            attrs = os.lstat(target).st_file_attributes
            if attrs & _REPARSE_POINT_ATTR:
                continue
            directory = bool(attrs & 0x10)  # FILE_ATTRIBUTE_DIRECTORY
            if directory:
                # Queue children even if updating this directory's ACL fails.
                try:
                    with os.scandir(target) as entries:
                        stack.extend(entry.path for entry in entries)
                except PermissionError as exc:
                    errors.append((target, exc))
            _apply_dacl_entry(target, sid, mask, 3 if directory and mask is not None else 0)
        except FileNotFoundError:
            if target == root and mask is not None:
                raise
        except OSError as exc:
            if target == root and mask is not None:
                raise
            errors.append((target, exc))
    if errors:
        path, error = errors[0]
        if mask is None:
            raise OSError(f"failed to revoke {len(errors)} temporary grant(s), first at {path}: {error}") from error
        print(f"windows_sandbox: skipped {len(errors)} inaccessible item(s) under {root}", file=sys.stderr)


def _acl(path, sid, permission, touched=None):
    if path.resolve(strict=True) != path or path.parent == path or path.drive.startswith("\\"):
        raise ValueError("Windows 沙箱只支持已验证的本地目录")
    if _system_path(path):
        if permission == "M":
            raise ValueError("账号文件不能存放在 Windows 系统或应用目录")
        return  # System installations already grant package RX. Never edit their ACLs.
    root = _extended(path)
    if touched is not None:
        touched.append(root)
    _update_tree(root, sid, _MASK_MODIFY if permission == "M" else _MASK_RX)


@lru_cache(maxsize=512)
def _grant_once(path, sid, permission, inode):
    # File IDs change when an account folder is replaced. Avoid reapplying
    # inheritable ACLs to every file in the Python runtime on every command.
    _acl(path, sid, permission)


def _revoke_temporary(touched, sid):
    failures = []
    for root in touched:
        try:
            _update_tree(root, sid, None)
        except OSError as exc:
            failures.append(str(exc))
    if failures:
        raise OSError("windows_sandbox: " + ", ".join(failures))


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


def _browser_sid(name):
    # Use the same 128-bit policy key for file ACLs, IPC and the desktop token.
    # Package identities belong to AppContainer. No local user is created.
    key = name.removeprefix("Pulla.")
    return "S-1-5-21-" + "-".join(str(int(key[i:i + 8], 16)) for i in range(0, 32, 8))


def _profile_sid(name):
    kernel, _, adv = _winapi()
    package = _profile(name)
    sid = w.LPWSTR()
    try:
        _check(adv.ConvertSidToStringSidW(package, c.byref(sid)), "ConvertSidToStringSidW")
        return sid.value
    finally:
        adv.FreeSid(package)
        kernel.LocalFree(sid)


def _prepare(spec, touched=None):
    # Browser and shell workers both use AppContainer package SIDs for file ACLs.
    # NUL / DOS-volume grants are required for Node stdio and Chromium utilities.
    _allow_sandbox_devices()
    sid = _profile_sid(spec["name"])
    try:
        # Only the declared trees belong to the sandbox. Ancestors may be
        # shared by other accounts, or be the host profile or volume root.
        for permission, paths in (("RX", spec["ro"]), ("M", spec["rw"])):
            for raw in paths:
                path = Path(raw)
                if touched is None:
                    _grant_once(path, sid, permission, path.stat().st_ino)
                else:
                    _acl(path, sid, permission, touched)
        return sid
    except BaseException:
        if touched:
            _revoke_temporary(touched, sid)
        raise


def _token_info(adv, token, kind):
    size = w.DWORD()
    adv.GetTokenInformation(token, kind, None, 0, c.byref(size))
    _check(size.value, "GetTokenInformation(size)")
    buf = c.create_string_buffer(size.value)
    _check(adv.GetTokenInformation(token, kind, buf, size, c.byref(size)), "GetTokenInformation")
    return buf


@contextmanager
def _browser_token(account_sid):
    """Restrict the desktop browser to its account without AppContainer's pipe namespace.

    The restricting check also has to pass for desktop IPC (logon SID),
    KnownDlls (RESTRICTED) and WinSxS / installed software (the local Users group).
    Use desktop SIDs only. The original user's SID is never a restricting SID.
    """
    kernel, _, adv = _winapi()
    source, token = w.HANDLE(), w.HANDLE()
    sids = []
    acl = _PTR()
    try:
        # CreateRestrictedToken preserves the source handle's rights. We need
        # ASSIGN_PRIMARY | DUPLICATE | QUERY | ADJUST_DEFAULT on the result.
        _check(adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x008B, c.byref(source)), "OpenProcessToken")
        logon = _token_info(adv, source, 28)  # TokenLogonSid
        group = _LogonGroup.from_buffer(logon)
        _check(group.count == 1, "TokenLogonSid")
        for name in (account_sid, "S-1-5-12", "S-1-5-32-545"):
            sid = _PTR()
            _check(adv.ConvertStringSidToSidW(name, c.byref(sid)), "ConvertStringSidToSidW")
            sids.append(sid)
        restricted = (_Sid * (1 + len(sids)))(_Sid(group.group.sid, 0), *(_Sid(s, 0) for s in sids))
        _check(adv.CreateRestrictedToken(source, 1, 0, None, 0, None, len(restricted), restricted, c.byref(token)),
               "CreateRestrictedToken")
        # Node/Chromium create pipe endpoints with the token's default DACL.
        # Every restricting SID must appear there or the second access check
        # rejects the client end (anonymous CreatePipe is fine; named pipes are not).
        default = _token_info(adv, token, 6)  # TokenDefaultDacl
        dacl_sids = (group.group.sid, *sids)  # logon + account + RESTRICTED + Users
        entries = (_ExplicitAccess * len(dacl_sids))(
            *(_ExplicitAccess(0x10000000, 1, 0, _Trustee(None, 0, 0, 0, sid)) for sid in dacl_sids)
        )
        rc = adv.SetEntriesInAclW(len(entries), entries, _PTR.from_buffer(default), c.byref(acl))
        if rc:
            raise c.WinError(rc)
        _check(adv.SetTokenInformation(token, 6, c.byref(acl), c.sizeof(acl)), "SetTokenInformation")
        yield token
    finally:
        if acl.value:
            kernel.LocalFree(acl)
        for sid in sids:
            kernel.LocalFree(sid)
        if token.value:
            kernel.CloseHandle(token)
        if source.value:
            kernel.CloseHandle(source)



def _ensure_appcontainer_package_dirs(name, writable):
    """Create the AppContainer LocalCache/Temp tree under each account LOCALAPPDATA.

    CreateAppContainerProfile only provisions folders under the host user's real
    LocalAppData. Browser workers set LOCALAPPDATA to the account sandbox home, and
    AppContainer GetTempPath then resolves to
    <LOCALAPPDATA>\\Packages\\<name>\\AC\\Temp. Playwright's mkdtemp fails with
    ENOENT unless that tree already exists inside the sandbox mounts.
    """
    families = {name, name.lower()}
    for raw in writable:
        root = Path(raw)
        packages_roots = [root / "AppData" / "Local" / "Packages"]
        if root.name.lower() == "local" and root.parent.name.lower() == "appdata":
            packages_roots.append(root / "Packages")
        if root.name.lower() == "packages":
            packages_roots.append(root)
        for packages in packages_roots:
            for family in families:
                for rel in (("AC", "Temp"), ("AC", "LocalCache"), ("Temp",)):
                    path = packages.joinpath(family, *rel)
                    try:
                        path.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        continue


def _check_browser_roots(token, writable):
    """Reject a shared account directory before starting any desktop process."""
    _, _, adv = _winapi()
    roots = set(map(Path, writable))
    parents = {root.parent for root in roots}
    # Probe with the actual child identity. Never edit ancestors to make this pass.
    _check(adv.ImpersonateLoggedOnUser(token), "ImpersonateLoggedOnUser")
    try:
        for parent in parents:
            if any(parent.is_relative_to(root) for root in roots):
                continue
            try:
                with os.scandir(parent):
                    pass
            except PermissionError:
                continue
            raise PermissionError("浏览器可列出账号工作区以外的目录，请将 Pulla 数据目录放在私人目录下。")
    finally:
        _check(adv.RevertToSelf(), "RevertToSelf")


def _launch(spec, argv, env):
    _, userenv, _ = _winapi()
    if spec["network_sids"] or spec.get("browser"):
        return _run_job(spec, argv, env)
    # One-shot processors must undo grants even on partial preparation or a
    # failed launch. Long-lived account profiles are shared between turns.
    touched = []
    try:
        sid = _prepare(spec, touched)
        try:
            return _run_job(spec, argv, env)
        finally:
            _revoke_temporary(touched, sid)
    finally:
        userenv.DeleteAppContainerProfile(spec["name"])


def _cdp_fds(resources):
    """Two anonymous pipes for one worker and its Chromium child. No named endpoint."""

    def pipe():
        reader, writer = os.pipe()
        resources.callback(os.close, reader)
        resources.callback(os.close, writer)
        return reader, writer

    command_in, command_out = pipe()
    event_in, event_out = pipe()
    null = os.open(os.devnull, os.O_RDWR)
    resources.callback(os.close, null)
    # FDs 3,4 go to Chromium. Node keeps 5,6. FD 7 replaces libuv opening NUL.
    return command_in, event_out, event_in, command_out, null


def _crt_stdio(handles):
    """Win32 CRT descriptor table used by Node/libuv for inherited fds beyond stderr."""
    # Unaligned int count, byte flags, intptr_t handles (libuv win/process-stdio.c).
    flags = bytes([0x01 | 0x08] * 7 + [0x01 | 0x40])  # FOPEN | FPIPE, FOPEN | FDEV
    return struct.pack("<I8s8Q", len(handles), flags, *handles)  # Windows x64


def _run_job(spec, argv, env):
    kernel, userenv, adv = _winapi()
    name = spec["name"]
    browser = spec.get("browser", False)
    package = _PTR()
    job = w.HANDLE(kernel.CreateJobObjectW(None, None))
    _check(job, "CreateJobObjectW")
    allocated = []
    resources = ExitStack()
    try:
        limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)), "SetInformationJobObject")
        raw_handles = [kernel.GetStdHandle(n & 0xFFFFFFFF) for n in (-10, -11, -12)]
        handles = [0 if h in (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF) else h for h in raw_handles]
        cdp = browser and env.get("PULLA_CDP_PIPES") == "1"
        if cdp:
            import msvcrt

            handles.extend(msvcrt.get_osfhandle(fd) for fd in _cdp_fds(resources))
        unique = [h for h in dict.fromkeys(handles) if h]
        for handle in unique:
            _check(kernel.SetHandleInformation(w.HANDLE(handle), 1, 1), "SetHandleInformation")
        attrs = [(0x2000D, job)]
        # Browser workers use AppContainer (same as shells). Restricted tokens cannot
        # host Chromium Mojo named pipes or uv CPython without weakening host isolation.
        result = userenv.DeriveAppContainerSidFromAppContainerName(name, c.byref(package))
        if result:
            raise c.WinError(result)
        if browser:
            _ensure_appcontainer_package_dirs(name, [*spec["rw"], os.getcwd()])
        # Keep the capability array alive until CreateProcessW consumes it.
        for capability in spec["network_sids"]:
            sid = _PTR()
            _check(adv.ConvertStringSidToSidW(capability, c.byref(sid)), "ConvertStringSidToSidW")
            allocated.append(sid)
        entries = (_Sid * len(allocated))(*(_Sid(sid, 4) for sid in allocated)) if allocated else (_Sid * 0)()
        caps = _Capabilities(package, entries if allocated else None, len(allocated), 0)
        attrs.insert(0, (0x20009, caps))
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
            if cdp:
                descriptors = _crt_stdio(handles)
                table = c.create_string_buffer(descriptors)
                startup.reserved_size = len(descriptors)
                startup.reserved_data = c.addressof(table)
            proc = _Process()
            exe = shutil.which(argv[0], path=env.get("PATH"))
            if not exe or Path(exe).suffix.lower() != ".exe":
                raise RuntimeError("Windows 沙箱需要可执行程序")
            # uv's python.exe lives behind a versionless directory junction. Resolve so
            # AppContainer image-path checks and DLL search use the real install root.
            exe = str(Path(exe).resolve())
            line = c.create_unicode_buffer(subprocess.list2cmdline([exe, *argv[1:]]))
            block = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())))
            flags = 0x00080000 | 0x400 | subprocess.CREATE_NO_WINDOW  # EXTENDED | UNICODE | NO_WINDOW
            args = (exe, line, None, None, bool(unique), flags, block, os.getcwd(),
                    c.byref(startup), c.byref(proc))
            _check(kernel.CreateProcessW(*args), f"CreateProcessW({exe})")
        finally:
            kernel.DeleteProcThreadAttributeList(buf)
        # Keeping a copy of either writer here would suppress EOF after a crash.
        resources.close()
        kernel.CloseHandle(w.HANDLE(proc.thread))
        process = w.HANDLE(proc.process)
        try:
            _check(kernel.WaitForSingleObject(process, 0xFFFFFFFF) == 0, "WaitForSingleObject")
            code = w.DWORD()
            _check(kernel.GetExitCodeProcess(process, c.byref(code)), "GetExitCodeProcess")
            if browser and code.value:
                print(f"windows_sandbox: {Path(exe).name} exited 0x{code.value:08X}", file=sys.stderr, flush=True)
            return code.value
        finally:
            kernel.CloseHandle(process)
    finally:
        kernel.CloseHandle(job)
        resources.close()
        if package.value:
            adv.FreeSid(package)
        for sid in allocated:
            kernel.LocalFree(sid)


def main():
    if os.name != "nt":
        raise SystemExit("Windows only")
    if _SDK_SPEC in os.environ:
        cli, spec, keys = json.loads(os.environ.pop(_SDK_SPEC))
        return _launch(spec, [cli, *sys.argv[1:]], {k: os.environ[k] for k in keys if k in os.environ})
    if __name__ == "__main__":
        return _launch(json.loads(sys.argv[1]), sys.argv[2:], dict(os.environ))
    raise SystemExit("windows_sandbox requires _SDK_SPEC environment or explicit command arguments")


if __name__ == "__main__":
    # sys.exit expects a signed C int. Preserve all 32 NTSTATUS bits across the launcher.
    sys.exit(c.c_int32(main()).value)
