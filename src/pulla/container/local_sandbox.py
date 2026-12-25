"""Run the local CLI and its tools behind an OS file boundary, never a cwd-only fallback."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import logging
import os
import re
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import threading

from pulla.container import layout
from pulla.execution import register_abort


_preparing = False
_probe_dir = None


def prepare_local_sandbox(data_dir):
    """Run once in the new gateway, including when an older CLI started it."""
    global _preparing, _probe_dir
    _probe_dir = Path(data_dir).resolve()
    _probe_failure.cache_clear()
    if sys.platform == "win32":
        from pulla.sdkhost.env import _detect_windows_git_bash
        if not _detect_windows_git_bash(os.environ):
            _preparing = True
            threading.Thread(target=_prepare_git, daemon=True, name="pulla-git").start()
            return
    _log_probe()


def _prepare_git():
    global _preparing
    from pulla.cli import load_config, pulla_home
    from pulla.container.software import ensure_windows_git
    try:
        ensure_windows_git(pulla_home(), load_config().get("mirror"))
    except Exception as exc:
        logging.getLogger(__name__).warning("Git Bash 安装失败 (%s)，下次启动时重试", type(exc).__name__)
    finally:
        _probe_failure.cache_clear()
        _preparing = False
    _log_probe()


def _log_probe():
    state, reason = sandbox_status()
    if state != "ok":
        logging.getLogger(__name__).warning("已暂停本地执行，工单和台账仍可用。%s", reason)


def sandbox_status():
    try:
        validate_local_sandbox()
        return "ok", ""
    except RuntimeError as exc:
        return ("preparing" if _preparing else "unavailable"), str(exc)


def validate_local_sandbox(data_dir=None):
    if _preparing:
        raise RuntimeError("正在准备 Git Bash，请稍后重试。")
    failure = _probe_failure(data_dir or _probe_dir)
    if failure:
        raise RuntimeError(failure)


def sandbox_command(argv, **policy):
    validate_local_sandbox()
    return _sandbox_command(argv, **policy)


def _sandbox_command(argv, *, writable, read=(), network=False, allow_lan=False, loopback=False, browser=False, outlet=None):
    # Callers supply trusted roots, never paths from the command or a tool argument.
    rw = [Path(p).absolute() for p in writable]
    if any(p.resolve() != p or not p.is_dir() or p == p.parent for p in rw):
        raise ValueError("无效的沙箱目录")
    ro = [Path(p) for p in read]
    # Windows browser and startup probes do not need access to the Python tree.
    if sys.platform != "win32" or Path(argv[0]).stem.lower() in ("python", "python3"):
        ro.extend(Path(p) for p in (sys.prefix, sys.base_prefix) if p not in ('/', '/usr', '/usr/local'))
    ro = list(dict.fromkeys(p.resolve() for p in ro if p.exists()))
    if sys.platform == "win32":
        from pulla.container.windows_sandbox import command, policy
        return command(argv, policy(rw, ro, network, allow_lan=allow_lan))
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        def subpaths(paths):
            return ' '.join('(subpath ' + json.dumps(str(p), ensure_ascii=False) + ')' for p in paths)

        system = ['/System', '/bin', '/sbin', '/usr/bin', '/usr/sbin', '/usr/lib', '/usr/share',
                  '/Library/Apple', '/Library/Frameworks/Python.framework',
                  '/private/etc/ssl/cert.pem', '/private/etc/ssl/openssl.cnf',
                  '/opt/homebrew/etc/openssl@3/openssl.cnf', '/usr/local/etc/openssl@3/openssl.cnf',
                  '/opt/homebrew/bin', '/opt/homebrew/opt', '/opt/homebrew/Cellar',
                  '/usr/local/bin', '/usr/local/Cellar', '/usr/local/opt']
        parents = {str(p) for d in [*map(Path, system), *ro, *rw] for p in d.parents}
        ancestors = " ".join(json.dumps(p, ensure_ascii=False) for p in sorted(parents))
        profile = f"""(version 1)
(deny default)
(import "system.sb")
(allow file-map-executable)
(allow process-fork process-exec sysctl-read)
(allow signal (target self))
(allow file-read* {subpaths(system + ro)} (literal "/dev/random" "/dev/urandom" "/private/etc/localtime"))
(allow file-read* file-write* {subpaths(rw)} (literal "/dev/null" "/dev/zero" "/dev/tty"))
(allow file-read-metadata (literal {ancestors} "/" "/dev" "/usr" "/opt" "/private" "/etc" "/tmp" "/var"))
"""
        if network:
            if outlet:
                profile += f'(allow network-outbound (remote tcp "localhost:{int(outlet)}"))\n'
            else:
                profile += """
(allow network-outbound (remote tcp) (literal "/private/var/run/mDNSResponder"))
(allow file-read* (literal "/private/etc/hosts" "/private/var/run/resolv.conf"))
"""
            profile += """
(allow mach-lookup (global-name "com.apple.SystemConfiguration.configd")
                   (global-name "com.apple.trustd.agent") (global-name "com.apple.trustd"))
"""
        if loopback:
            profile += ' (allow mach-lookup) (allow network-bind network-inbound (local tcp "localhost:*"))'
        if browser:
            profile += "(allow mach-lookup)\n"
            # Chrome uses Darwin's per-user temporary directory for its six-character
            # process singleton socket, even with TMPDIR set. Keep its parent private.
            temp = str(Path(tempfile.gettempdir()).resolve())
            if not re.fullmatch(r"/[a-zA-Z0-9_/.-]+", temp):
                raise ValueError("无法验证浏览器临时目录")
            singleton = "^" + temp.replace(".", "[.]") + "/(com[.]google[.]Chrome|org[.]chromium[.]Chromium)[.]" + "[a-zA-Z0-9]" * 6
            profile += f"""
(allow mach-register (global-name-prefix "org.chromium.") (global-name-prefix "com.google.Chrome."))
(allow file-read-metadata (literal "{temp}"))
(allow file-read* file-write* (regex #"{singleton}(/Singleton(Cookie|Socket))?$"))
(allow network-bind network-inbound (local unix-socket (regex #"{singleton}/SingletonSocket$")))
"""
        return ["/usr/bin/sandbox-exec", "-p", profile, *map(str, argv)]
    if sys.platform == "linux":
        from pulla.container.software import linux_bwrap
        cmd = [linux_bwrap(), "--die-with-parent", "--new-session", "--unshare-user",
               "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--proc", "/proc",
               "--dev", "/dev", "--tmpfs", "/tmp"]
        system = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/localtime"]
        if network:
            system.extend(("/etc/hosts", "/etc/resolv.conf", "/etc/nsswitch.conf",
                           "/etc/ssl/certs", "/etc/ssl/cert.pem", "/etc/ssl/openssl.cnf",
                           "/etc/pki/tls/certs", "/etc/pki/ca-trust/extracted"))
        if not network or outlet:
            cmd.append("--unshare-net")
        if outlet:
            bridge = Path(__file__).with_name("egress.py").resolve()
            cmd.extend(("--ro-bind", outlet, "/tmp/pulla.sock", "--ro-bind", str(bridge), "/tmp/pulla-net.py"))
            argv = [sys.executable, "-I", "-S", "/tmp/pulla-net.py", "/tmp/pulla.sock", *argv]
        for path in [*map(Path, system), *ro]:
            if path.exists() and (str(path) == "/usr" or not path.is_relative_to("/usr")):
                cmd.extend(("--ro-bind", str(path), str(path)))
        # uv tool installs point at a major.minor alias (e.g. 3.12 -> 3.12.16).
        # Preserve that link without granting access to other uv installations.
        exe = Path(sys.executable)
        if exe.is_symlink():
            alias = (exe.parent / exe.readlink()).parent.parent
            base = Path(sys.base_prefix).resolve()
            if alias != base and alias.resolve() == base and not alias.is_relative_to("/usr"):
                cmd.extend(("--symlink", str(base), str(alias)))
        for path in rw:
            cmd.extend(("--bind", str(path), str(path)))
        return [*cmd, "--", *map(str, argv)]
    raise RuntimeError("无法建立本地账号沙箱，请运行 pulla doctor 检查系统支持。")


@lru_cache(maxsize=1)
def _probe_failure(data_dir):
    """Cache both outcomes. Readiness requests must never repeatedly spawn shells."""
    detail = {"linux": "Bash 和用户命名空间，优先安装发行版 bubblewrap（Ubuntu/Debian 可运行 sudo apt-get install -y bubblewrap）", "darwin": "sandbox-exec",
              "win32": "AppContainer 和 Git Bash"}.get(sys.platform, "系统支持")
    try:
        # Test the real storage location, including its inherited permissions.
        # A check in /tmp would miss data placed inside a shared software tree.
        with tempfile.TemporaryDirectory(prefix=".pulla-check-", dir=data_dir, ignore_cleanup_errors=(sys.platform == "win32")) as tmp:
            base = Path(tmp).resolve()
            root = base / "account"
            root.mkdir()
            # Linux has a private, writable /tmp. Require the sibling directory
            # to exist so the test cannot create a harmless lookalike file there.
            private = base / "sibling" / "private"
            private.parent.mkdir()
            private.write_text("private", encoding="utf-8")
            env = tool_env(root)
            from pulla.container.software import software_paths
            read = software_paths(env)
            probe = 'echo ok > probe && cat probe && ! cat ../sibling/private && ! echo bad > ../sibling/private'
            if sys.platform == "win32":
                shell_argv = [env["PULLA_WINDOWS_SANDBOX_SHELL"], "sh", "-c", probe, "probe"]
            else:
                # The Linux network forwarder also depends on the installed interpreter.
                if sys.platform == "linux":
                    probe += ' && "$1" -I -S -c "pass"'
                shell_argv = ["/bin/bash", "--noprofile", "--norc", "-c", probe, "probe", sys.executable]
            cmd = _sandbox_command(shell_argv, writable=[root], read=read)
            res = subprocess.run(cmd, cwd=root, env=env, timeout=20,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace")
            if res.returncode != 0:
                reason = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                if sys.platform == "win32":
                    bb_path = env["PULLA_WINDOWS_SANDBOX_SHELL"]
                    diag_code = (
                        "import os, subprocess; "
                        "bb = os.environ['PULLA_WINDOWS_SANDBOX_SHELL']; "
                        "out = []; "
                        "\ntry:\n out.append(('read_bb', len(open(bb, 'rb').read(4))));\nexcept Exception as e:\n out.append(('read_bb', repr(e))); "
                        "\ntry:\n out.append(('icacls_bb', subprocess.check_output(['icacls', bb], text=True, stderr=subprocess.STDOUT).strip()));\nexcept Exception as e:\n out.append(('icacls_bb', repr(e))); "
                        "\ntry:\n out.append(('whoami', subprocess.check_output(['whoami', '/groups'], text=True, stderr=subprocess.STDOUT).splitlines()[-6:]));\nexcept Exception as e:\n out.append(('whoami', repr(e)));\n"
                        "print('DIAG3:', out)"
                    )
                    dcmd = _sandbox_command([sys.executable, "-I", "-S", "-c", diag_code], writable=[root], read=read)
                    dres = subprocess.run(dcmd, cwd=root, env=env, timeout=20, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
                    parent_acl = subprocess.run(["icacls", bb_path], capture_output=True, text=True).stdout.strip()
                    reason = f"{reason} | parent_acl={parent_acl!r} | diag({dres.returncode}): {(dres.stdout or dres.stderr).strip()}"
                last_line = reason.splitlines()[-1][:600] if reason else f"exit {res.returncode}"
                logging.getLogger(__name__).warning("账号沙箱自检子进程失败 (%s): %s", res.returncode, reason)
                return f"账号沙箱自检失败（{last_line}），请检查 {detail} 后重启 Pulla。"
            if (root / "probe").read_text(encoding="utf-8").strip() != "ok" or private.read_text(encoding="utf-8") != "private":
                return "账号沙箱读写校验失败。"
    except RuntimeError as exc:
        return str(exc) or "账号沙箱自检失败。"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning("账号沙箱自检异常: %s: %s", type(exc).__name__, exc)
        return f"账号沙箱自检失败（{type(exc).__name__}: {exc}），请检查 {detail} 后重启 Pulla。"
    return ""


def tool_env(home):
    home = Path(home)
    env = dict(HOME=str(home), TMPDIR=str(home), TEMP=str(home), TMP=str(home), LANG="en_US.UTF-8")
    if sys.platform == "win32":
        from pulla.container.software import windows_env
        env.update(windows_env(home))
    else:
        env["PATH"] = f"{sys.prefix}/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    return env


def _shell_environment(access):
    from pulla.browser.install import browser_root, portable_node_path
    from pulla.container.env import AccountEnv
    from pulla.container.local_env import package_dir

    env = tool_env(access.mounts[layout.HOME])
    packages = package_dir(access.data_dir, access.actor)
    env["PYTHONPATH"] = str(packages)
    # Only executable distributions and public trust roots are shared. Never
    # import a login shell's PATH, dotfiles, proxy credentials or keychain.
    from pulla.container.software import software_paths
    read = [packages, *software_paths(env)]
    if sys.platform == "win32":
        read.extend([Path(sys.prefix), Path(sys.base_prefix)])
    browser = browser_root()
    node = browser / "node"
    if portable_node_path(browser).is_file() and node.resolve() == node:
        read.append(node)
        env["PATH"] += os.pathsep + str(portable_node_path(browser).parent)
    if sys.platform in ("linux", "darwin"):
        # uv's Python can use a different OpenSSL default path than the distro.
        bundles = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")
        bundle = next((p for p in bundles if sys.platform == "linux" and Path(p).is_file()), None)
        if not bundle:
            import certifi
            bundle = certifi.where()
        env["SSL_CERT_FILE"] = bundle
        read.append(Path(bundle))
    if sys.platform == "darwin":
        for prefix in ("/opt/homebrew", "/usr/local"):
            read.append(Path(prefix) / "lib/node_modules/npm")
        for developer in ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app/Contents/Developer"):
            tools = Path(developer) / "usr"
            if (tools / "bin/git").is_file():
                read.append(tools)
                env["PATH"] = env["PATH"].replace(":/usr/bin:", f":{tools}/bin:/usr/bin:")
                break
    env.update(AccountEnv(access.data_dir).values(access.actor))
    return env, read


def run_shell(access, args):
    command = str(args.get("command") or "")
    seconds = min(115, max(1, float(args.get("timeout") or 115000) / 1000))
    env, read = _shell_environment(access)
    if sys.platform == "win32" and env.get("PULLA_WINDOWS_SANDBOX_SHELL"):
        shell_argv = [env["PULLA_WINDOWS_SANDBOX_SHELL"], "sh", "-c", command]
    else:
        shell = env.get("CLAUDE_CODE_GIT_BASH_PATH", "/bin/bash")
        shell_argv = [shell, "--noprofile", "--norc", "-c", command]
    from pulla.container.egress import outlet
    with outlet(env) as endpoint:
        cmd = sandbox_command(shell_argv,
                              writable=access.mounts.values(), read=read, network=True, allow_lan=True, outlet=endpoint)
        return _execute_shell(cmd, access.workspace, env, seconds)


def _execute_shell(cmd, workspace, env, seconds):
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(cmd, cwd=workspace, env=env, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)

        def stop():
            try:
                if sys.platform == "win32":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        register_abort(stop)
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            raise TimeoutError("命令执行超时") from None
        finally:
            stop()
            proc.wait()
        output.seek(0)
        data = output.read(90001)
        result = data[:90000].decode("utf-8", "replace")
        if len(data) > 90000:
            result += "\n[输出已截断]"
        return {"output": result, "exit_code": proc.returncode,
                **({"error": f"命令退出码 {proc.returncode}"} if proc.returncode else {})}


def cli_wrapper(access, config, cli, env):
    """The SDK merges os.environ. Pass names only through a trusted exec wrapper."""
    if not cli:
        raise RuntimeError("缺少 SDK 自带的 CLI")
    validate_local_sandbox()
    if sys.platform == "win32":
        from pulla.container.software import software_paths, windows_env
        from pulla.container.windows_sandbox import policy, sdk_wrapper
        env.update(windows_env(config), HOME=str(config))
        read = [Path(cli).resolve(), *software_paths(env)]
        return sdk_wrapper(cli, policy([*access.mounts.values(), config], read, True), env)
    env.update(HOME=str(config), PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
    cmd = _sandbox_command([cli], writable=[*access.mounts.values(), config], read=[cli], network=True)
    keys = sorted({*env, "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"})
    code = ("import os,sys; "
            f"cmd={cmd!r}; os.execve(cmd[0], cmd+sys.argv[1:], "
            f"{{k:os.environ[k] for k in {keys!r} if k in os.environ}})")
    script = "#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", "-S", "-c", code]) + ' "$@"\n'
    path = config.parent / ("cli-" + hashlib.sha256(script.encode()).hexdigest()[:24])
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=config.parent, delete=False) as tmp:
            tmp.write(script.encode())
            os.fchmod(tmp.fileno(), 0o700)
        os.replace(tmp.name, path)
    return str(path)
