"""Working-directory sandbox and PreToolUse policy.

Defense order: workspace cwd → OS / SDK sandbox → permission rules →
PreToolUse path and command checks → interactive confirmation when needed.

This module does not import the Claude Agent SDK, so policy tests can run
without the optional extra.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from pulla.accounts.file_access import _iter_shell_events, _parse_cd_target

SAFE_BASH_PREFIXES = (
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "file",
    "date",
    "uname",
    "whoami",
    "which",
    "true",
    "false",
    "echo",
    "stat",
    "tree",
    "rg",
    "grep",
    "find",
    "git status",
    "git log",
    "git diff",
    "git show",
    "git rev-parse",
    "git branch",
    "python --version",
    "python3 --version",
    "node --version",
    "uv --version",
    "npm --version",
)

# Commands that must never auto-run anywhere: they leak the environment, escape the
# directory, or alter host/system state.
_ALWAYS_DENIED_BASH = re.compile(
    r"""(?ix)
    (^|&&|\|\||;|`|\$\(|\n)\s*
    (
        env|printenv|export|unset|set|
        nc|netcat|ssh|scp|sftp|ftp|telnet|ncat|
        sudo|su|chmod|chown|chgrp|mkfs|
        osascript|launchctl|crontab|
        docker|podman|kubectl|
        rm\s+-rf\s+/|
        dd\s+
    )
    \b
    """,
)

# Public HTTP client commands: blocked on host, confirm-once (respecting session_allows /
# command_allows) inside the isolated container unless targeting loopback/host probes.
_PUBLIC_NET_BASH = re.compile(
    r"(^|[\s;|&])(?:curl|wget)\b"
    r"|urllib\.request|requests\.(?:get|post|put|delete|patch|request)|httpx\.|socket\.connect",
    re.I,
)

# Host/loopback/metadata probes: inside the isolated container these target unreachable
# host services or cloud metadata and must be denied immediately without nagging the user.
_LOOPBACK_HOST_PROBE_RE = re.compile(
    r"127\.0\.0\.1|localhost|0\.0\.0\.0|host\.docker\.internal|169\.254\.169\.254",
    re.I,
)

# Network fetch commands blocked from session-level auto-allow on host; safe inside
# Docker container envelope unless targeting loopback/host probes.
_HOST_ONLY_DENIED_BASH = re.compile(
    r"""(?ix)
    (^|&&|\|\||;|`|\$\(|\n)\s*
    (
        curl|wget
    )
    \b
    """,
)

# Inline script interpreters: never auto-allowed on host on the first call,
# but non-sensitive workspace invocations CAN honor explicit user "allow_session"
# once approved in local mode.
_HOST_INLINE_SCRIPT_BASH = re.compile(
    r"""(?ix)
    (^|&&|\|\||;|`|\$\(|\n)\s*
    (?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*
    (
        python(?:3)?\s+-c|perl\s+-e|ruby\s+-e|node\s+(?:-e|--eval)
    )
    \b
    """,
)

# Backwards-compatible alias matching all host-denied commands.
DENIED_BASH = re.compile(
    r"""(?ix)
    (^|&&|\|\||;|`|\$\(|\n)\s*
    (
        env|printenv|export|unset|set|
        curl|wget|nc|netcat|ssh|scp|sftp|ftp|telnet|ncat|
        sudo|su|chmod|chown|chgrp|mkfs|
        python\s+-c|python3\s+-c|perl\s+-e|ruby\s+-e|
        osascript|launchctl|crontab|
        docker|podman|kubectl|
        rm\s+-rf\s+/|
        dd\s+
    )
    \b
    """,
)

SHELL_META = re.compile(r"[|;&`$()<>]|&&|\|\|")


@dataclass(frozen=True, slots=True)
class SandboxRoots:
    workspace: Path
    data_root: Path | None = None
    secrets_root: Path | None = None
    config_root: Path | None = None
    extra_denied: tuple[Path, ...] = ()
    # Read-only mounts such as the account library (accounts/<actor>/shared).
    readonly: tuple[Path, ...] = ()
    # Virtual container paths (e.g. /pulla/sessions/<sid>, /pulla/shared) mapped to host paths.
    virtual_workspace: str = ""
    virtual_readonly: tuple[str, ...] = ()

    def resolved(self) -> "SandboxRoots":
        return SandboxRoots(
            workspace=self.workspace.resolve(),
            data_root=self.data_root.resolve() if self.data_root else None,
            secrets_root=self.secrets_root.resolve() if self.secrets_root else None,
            config_root=self.config_root.resolve() if self.config_root else None,
            extra_denied=tuple(p.resolve() for p in self.extra_denied),
            readonly=tuple(p.resolve() for p in self.readonly),
            virtual_workspace=self.virtual_workspace.rstrip("/"),
            virtual_readonly=tuple(p.rstrip("/") for p in self.virtual_readonly if p),
        )


@dataclass
class ToolDecision:
    action: str  # allow, deny, confirm
    reason: str = ""
    auto: bool = False
    explicit_confirm: bool = False


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def resolve_in_workspace(raw: str | None, roots: SandboxRoots) -> Path | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    vws = (roots.virtual_workspace or "").rstrip("/")
    if vws and (text == vws or text.startswith(vws + "/")):
        rel = text[len(vws):].lstrip("/")
        candidate = roots.workspace / rel if rel else roots.workspace
    else:
        mapped = None
        for idx, vro in enumerate(roots.virtual_readonly or ()):
            vro_clean = vro.rstrip("/")
            if vro_clean and (text == vro_clean or text.startswith(vro_clean + "/")):
                if roots.readonly:
                    target_ro = roots.readonly[idx] if idx < len(roots.readonly) else roots.readonly[0]
                    rel = text[len(vro_clean):].lstrip("/")
                    mapped = target_ro / rel if rel else target_ro
                break
        if mapped is not None:
            candidate = mapped
        else:
            candidate = Path(text)
            if not candidate.is_absolute():
                candidate = roots.workspace / candidate
    try:
        return candidate.resolve()
    except OSError:
        return None


def path_forbidden(path: Path, roots: SandboxRoots) -> str | None:
    roots = roots.resolved()
    resolved = path if path.is_absolute() else (roots.workspace / path)
    try:
        resolved = resolved.resolve()
    except OSError:
        return "无法解析路径"
    if _is_relative_to(resolved, roots.workspace):
        return None
    # Anything outside the session workspace is denied, including the
    # sibling secrets directory, other sessions, and the data root.
    if roots.secrets_root and (
        resolved == roots.secrets_root or _is_relative_to(resolved, roots.secrets_root)
    ):
        return "不能读取密钥目录"
    if roots.config_root and (
        resolved == roots.config_root or _is_relative_to(resolved, roots.config_root)
    ):
        return "不能读取运行时配置目录"
    if roots.data_root and (
        resolved == roots.data_root or _is_relative_to(resolved, roots.data_root)
    ):
        return "不能访问其他会话或数据目录"
    home = Path.home().resolve()
    sensitive = (
        home / ".ssh",
        home / ".gnupg",
        home / ".claude",
        home / ".config",
        home / ".aws",
        home / "Library" / "Keychains",
    )
    for item in (*sensitive, *roots.extra_denied):
        try:
            target = item.resolve()
        except OSError:
            continue
        if resolved == target or _is_relative_to(resolved, target):
            return "不能访问敏感目录"
    return "路径必须落在本会话工作目录内"


_PATH_KEYS = ("path", "file", "file_path", "notebook_path", "filename", "target", "directory", "dir")


def extract_paths(arguments: dict) -> list[str]:
    found: list[str] = []
    if not isinstance(arguments, dict):
        return found
    for key in _PATH_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value)
    for key in ("paths", "files", "glob"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value)
        elif isinstance(value, list):
            found.extend(str(item) for item in value if item)
    # Grep / Glob often use `pattern` for the query and `path` for the root.
    return found


def bash_command(arguments: dict) -> str:
    if not isinstance(arguments, dict):
        return ""
    for key in ("command", "cmd", "bash"):
        value = arguments.get(key)
        if isinstance(value, str):
            return value.strip()
    return ""


def _leading_command(command: str) -> str:
    text = command.strip()
    if not text:
        return ""
    # Only consider the first pipeline/list segment for auto-allow.
    first = re.split(r"\s*(?:&&|\|\||;|\n|\|)\s*", text, maxsplit=1)[0].strip()
    try:
        parts = shlex.split(first, posix=True)
    except ValueError:
        return first.lower()
    return " ".join(parts[:2]).lower() if parts else ""


_ALWAYS_DENIED_CMDS = frozenset({
    "env", "printenv", "unset",
    "nc", "netcat", "ncat", "ssh", "scp", "sftp", "ftp", "telnet",
    "sudo", "su", "chown", "chgrp", "mkfs",
    "osascript", "launchctl", "crontab",
    "docker", "podman", "kubectl", "dd",
})
_HOST_ONLY_DENIED_CMDS = frozenset({"curl", "wget"})
_SENSITIVE_PROBE_CMDS = frozenset({
    "nc", "ncat", "nmap", "lsof", "ss", "netstat", "telnet",
    "ssh", "scp", "ftp", "printenv", "env",
})
_SUBSHELL_DANGEROUS_RE = re.compile(
    r"(?:\$\(|`)\s*(?:env|printenv|sudo|su|nc|ncat|netcat|ssh|scp|ftp|lsof|ss|netstat)\b",
    re.I,
)


def _iter_command_positions(command: str) -> list[tuple[str, list[str]]]:
    """Extract (cmd_name, args) per shell statement, ignoring words inside quoted strings."""
    tokens = _shell_tokens(command)
    stmts: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in _SHELL_STMT_SEPS:
            if cur:
                stmts.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        stmts.append(cur)
    parsed: list[tuple[str, list[str]]] = []
    for stmt in stmts:
        clean: list[str] = []
        i = 0
        while i < len(stmt):
            if stmt[i] in _SHELL_WRITE_REDIRS or stmt[i] in {"<", "<<", "<&"}:
                if clean and clean[-1].isdigit():
                    clean.pop()
                i += 2
                continue
            clean.append(stmt[i])
            i += 1
        while clean and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", clean[0]):
            clean.pop(0)
        if not clean:
            continue
        cmd = Path(clean[0].replace("\\", "/")).name.lower().removesuffix(".exe")
        parsed.append((cmd, clean[1:]))
    return parsed


def _bash_has_escaping_parent_ref(command: str) -> bool:
    """Return True if any `cd` or `..` path escapes the session workspace root."""
    eff_cwd = ""
    stack: list[str] = []
    for kind, stmt in _iter_shell_events(command):
        if kind == "push":
            stack.append(eff_cwd)
            continue
        if kind == "pop":
            if stack:
                eff_cwd = stack.pop()
            continue
        cd_target = _parse_cd_target(stmt)
        if cd_target is not None:
            if not cd_target or cd_target == "-" or cd_target.startswith(("/", "\\", "~")) or _WIN_DRIVE_RE.match(cd_target):
                return True
            norm = posixpath.normpath(posixpath.join(eff_cwd or ".", cd_target.replace("\\", "/")))
            if norm == ".." or norm.startswith("../"):
                return True
            eff_cwd = "" if norm == "." else norm
            continue
        quoted = re.findall(r'''["']((?:\.\.(?:/|$)|[^"'\s]*/\.\.(?:/|$))[^"']*)["']''', stmt)
        unquoted = re.sub(r'''["'][^"']*["']''', " ", stmt)
        unquoted_refs = re.findall(
            r'(?<![\w.])\.\.(?:/[^\s"\'`;|<>()]*)?|[^\s"\'`;|<>()]*/\.\.(?:/[^\s"\'`;|<>()]*)?',
            unquoted,
        )
        for raw in (*quoted, *unquoted_refs):
            norm = posixpath.normpath(posixpath.join(eff_cwd or ".", raw.replace("\\", "/")))
            if norm == ".." or norm.startswith("../"):
                return True
    return False


def bash_denied(
    command: str,
    *,
    container_envelope: bool = False,
) -> str | None:
    text = (command or "").strip()
    if not text:
        return "缺少命令"
    if _SUBSHELL_DANGEROUS_RE.search(text):
        return "这条命令不允许自动执行"
    for cmd, args in _iter_command_positions(text):
        if cmd in _ALWAYS_DENIED_CMDS:
            return "这条命令不允许自动执行"
        # Bare `set` or `export` (or `export -p`) dumps host env; `set -e` and `export K=V` are safe.
        if cmd == "set" and not any(a.startswith(("-", "+")) for a in args):
            return "这条命令不允许自动执行"
        if cmd == "export" and (not args or any(a == "-p" for a in args) or not any("=" in a for a in args)):
            return "这条命令不允许自动执行"
        if cmd == "rm" and any(a == "/" for a in args):
            return "这条命令不允许自动执行"
        if not container_envelope and cmd in _HOST_ONLY_DENIED_CMDS:
            return "这条命令不允许自动执行"
    # Keep cwd locked inside the session workspace so relative writes can never land outside.
    eff_cwd = ""
    stack: list[str] = []
    for kind, stmt in _iter_shell_events(text):
        if kind == "push":
            stack.append(eff_cwd)
            continue
        if kind == "pop":
            if stack:
                eff_cwd = stack.pop()
            continue
        cd_target = _parse_cd_target(stmt)
        if cd_target is not None:
            if not cd_target or cd_target == "-" or cd_target.startswith(("/", "\\", "~")) or _WIN_DRIVE_RE.match(cd_target):
                return "不能离开本会话工作目录"
            norm = posixpath.normpath(posixpath.join(eff_cwd or ".", cd_target.replace("\\", "/")))
            if norm == ".." or norm.startswith("../"):
                return "不能离开本会话工作目录"
            eff_cwd = "" if norm == "." else norm
    if "/secrets" in text or "~/.ssh" in text or ".ssh" in text or ".gnupg" in text:
        return "不能访问密钥或敏感目录"
    return None


def bash_auto_allowed(command: str) -> bool:
    text = (command or "").strip()
    if not text or SHELL_META.search(text) or "\n" in text:
        return False
    denied = bash_denied(text)
    if denied or _HOST_INLINE_SCRIPT_BASH.search(text):
        return False
    lowered = text.lower()
    for prefix in SAFE_BASH_PREFIXES:
        if lowered == prefix or lowered.startswith(prefix + " "):
            return True
    return False


_FULL_AUTO_HARD_DENIED_CMDS = frozenset({
    "env", "printenv", "unset",
    "sudo", "su", "mkfs", "dd",
})
_FULL_AUTO_SUBSHELL_DENIED_RE = re.compile(
    r"(?:\$\(|`)\s*(?:env|printenv|sudo|su)\b",
    re.I,
)


def _full_auto_bash_denied(command: str, *, allow_cd_outside: bool = False) -> str | None:
    text = (command or "").strip()
    if not text:
        return "缺少命令"
    if _FULL_AUTO_SUBSHELL_DENIED_RE.search(text):
        return "这条命令不允许执行"
    for cmd, args in _iter_command_positions(text):
        if cmd in _FULL_AUTO_HARD_DENIED_CMDS:
            return "这条命令不允许执行"
        if cmd == "set" and not any(a.startswith(("-", "+")) for a in args):
            return "这条命令不允许执行"
        if cmd == "export" and (not args or any(a == "-p" for a in args) or not any("=" in a for a in args)):
            return "这条命令不允许执行"
        if cmd == "rm" and any(a == "/" for a in args):
            return "这条命令不允许执行"
    if not allow_cd_outside:
        eff_cwd = ""
        stack: list[str] = []
        for kind, stmt in _iter_shell_events(text):
            if kind == "push":
                stack.append(eff_cwd)
                continue
            if kind == "pop":
                if stack:
                    eff_cwd = stack.pop()
                continue
            cd_target = _parse_cd_target(stmt)
            if cd_target is not None:
                if not cd_target or cd_target == "-" or cd_target.startswith(("/", "\\", "~")) or _WIN_DRIVE_RE.match(cd_target):
                    return "不能离开本会话工作目录"
                norm = posixpath.normpath(posixpath.join(eff_cwd or ".", cd_target.replace("\\", "/")))
                if norm == ".." or norm.startswith("../"):
                    return "不能离开本会话工作目录"
                eff_cwd = "" if norm == "." else norm
    return None


def _apply_policy(decision: ToolDecision, user_policy: str | None, *, full_auto: bool = False) -> ToolDecision:
    if not full_auto and user_policy == "confirm" and decision.action == "allow":
        return ToolDecision("confirm", "按你的设置，使用前需要确认")
    return decision

_SENSITIVE_PROBE_RE = re.compile(
    r"(^|[\s;|&])(?:nc|ncat|nmap|lsof|ss|netstat|telnet|ssh|scp|ftp|printenv|env)\b"
    r"|127\.0\.0\.1|localhost|0\.0\.0\.0|host\.docker\.internal|169\.254\.169\.254"
    r"|os\.environ",
    re.I,
)


def bash_requires_explicit_confirm(
    command: str,
    *,
    container_envelope: bool = False,
) -> bool:
    """Commands that probe host network/ports/environment must never inherit broad session allows."""
    text = (command or "").strip()
    if not text:
        return True
    if bash_denied(text, container_envelope=container_envelope):
        return True
    if "/etc" in text or "/proc" in text or "/secrets" in text or "~/.ssh" in text:
        return True
    if ".." in text and _bash_has_escaping_parent_ref(text):
        return True
    if any(cmd in _SENSITIVE_PROBE_CMDS for cmd, _ in _iter_command_positions(text)):
        return True
    if _LOOPBACK_HOST_PROBE_RE.search(text) or re.search(r"\bos\.environ\b", text):
        return True
    if not container_envelope and _PUBLIC_NET_BASH.search(text):
        return True
    return False


_READ_ONLY_TOOLS = frozenset({
    "ListSkills", "ReadSkill", "CheckoutPersonalSkill", "InspectGrantedFiles", "ReadWork", "WorkTemplate", "ReadWorkFile",
    "ReadWorkHistory", "ListWorkTemplates", "SearchWorkLedger", "ReadArchivedWork", "ListSealedLibrary",
    "ReadLampBoard", "ReadBoardMaterial", "ListEnterpriseConnectors", "CheckCredentialSlot",
    "TaskList", "TaskGet", "TaskOutput",
})


_SHELL_STMT_SEPS = frozenset({";", "|", "||", "&", "&&", "\n"})
_SHELL_WRITE_REDIRS = frozenset({">", ">>", ">|", "<>", "&>", "&>>", ">&"})
_SHELL_OPERATORS = _SHELL_STMT_SEPS | _SHELL_WRITE_REDIRS | frozenset({"<", "<<", "<&", "(", ")"})
_NULL_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin", "nul", "nul:"})
_WRITE_ALL_CMDS = frozenset({
    "rm", "rmdir", "mkdir", "touch", "truncate", "unlink",
    "chmod", "chown", "chgrp", "mv", "tee", "del", "erase", "rd", "md", "move",
})
_WRITE_DEST_CMDS = frozenset({"cp", "ln", "install", "copy", "xcopy"})
_INLINE_WRITE_RES = (
    re.compile(r"""open\s*\(\s*["']([^"']+)["']\s*,\s*["'][^"']*[wax+]""", re.I),
    re.compile(r"""Path\s*\(\s*["']([^"']+)["']\s*\)(?:\.[A-Za-z_]\w*\([^)]*\))*\.(?:write_text|write_bytes|mkdir|unlink|rmdir|rename|replace|touch)\s*\("""),
    re.compile(r"""(?:os\.(?:remove|unlink|mkdir|makedirs|rmdir|removedirs|rename|replace)|shutil\.(?:rmtree|move))\s*\(\s*["']([^"']+)["']"""),
    re.compile(r"""(?:os\.(?:rename|replace)|shutil\.(?:copy|copy2|copytree|move))\s*\([^,]+,\s*["']([^"']+)["']"""),
    re.compile(r"""fs\.(?:writeFile|writeFileSync|appendFile|appendFileSync|mkdir|mkdirSync|rm|rmSync|unlink|unlinkSync)\s*\(\s*["']([^"']+)["']"""),
    re.compile(r"""fs\.(?:rename|renameSync|copyFile|copyFileSync)\s*\([^,]+,\s*["']([^"']+)["']"""),
)
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


def _shell_tokens(command: str) -> list[str]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return re.findall(r"[^\s;|<>()&\"'`]+", command)


def _is_outside_workspace_target(raw: str, roots: SandboxRoots, *, base: Path | None = None) -> bool:
    """Return True when `raw` (POSIX or Windows path) resolves outside `roots.workspace`."""
    text = (raw or "").strip().strip("'\"")
    if not text or text in _SHELL_OPERATORS or text.lower() in _NULL_SINKS:
        return False
    if (text.startswith("&") and text[1:].isdigit()) or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        return False
    ws = roots.workspace.resolve()
    anchor = (base or ws).resolve()
    home = str(Path.home().resolve())
    text = text.replace("${PWD}", str(anchor)).replace("$PWD", str(anchor))
    text = text.replace("${HOME}", home).replace("$HOME", home)
    # Cross-platform guard: a Windows drive path (e.g. C:\temp\a) on POSIX or outside ws is outside.
    if _WIN_DRIVE_RE.match(text):
        ws_norm = str(ws).replace("\\", "/").lower().rstrip("/")
        cand_norm = text.replace("\\", "/").lower()
        return not (cand_norm == ws_norm or cand_norm.startswith(ws_norm + "/"))
    try:
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = anchor / candidate
        return not _is_relative_to(candidate, ws)
    except (OSError, RuntimeError, ValueError):
        return True


def _advance_workspace_cwd(stmt: str, current: Path, ws: Path) -> tuple[bool, Path]:
    """If `stmt` is a `cd`, return (True, next_cwd_or_unchanged); else (False, current)."""
    cd_target = _parse_cd_target(stmt)
    if cd_target is None:
        return False, current
    if not cd_target or cd_target == "-" or cd_target.startswith(("~", "/", "\\")) or _WIN_DRIVE_RE.match(cd_target):
        return True, current
    try:
        candidate = (current / cd_target).resolve()
        if _is_relative_to(candidate, ws):
            return True, candidate
    except (OSError, RuntimeError, ValueError):
        pass
    return True, current


def _bash_writes_outside_workspace(command: str, roots: SandboxRoots) -> bool:
    """Lightweight cross-platform check for explicit writes/deletes targeting paths outside the session workspace."""
    ws = roots.workspace.resolve()
    eff_cwd = ws
    cwd_stack: list[Path] = []
    for kind, stmt in _iter_shell_events(command):
        if kind == "push":
            cwd_stack.append(eff_cwd)
            continue
        if kind == "pop":
            if cwd_stack:
                eff_cwd = cwd_stack.pop()
            continue
        is_cd, next_cwd = _advance_workspace_cwd(stmt, eff_cwd, ws)
        if is_cd:
            eff_cwd = next_cwd
            continue
        tokens = _shell_tokens(stmt)
        # 1. Output redirections (`> /tmp/x`, `>> ~/x`, `> C:/temp/x`).
        for idx, tok in enumerate(tokens):
            if tok in _SHELL_WRITE_REDIRS and idx + 1 < len(tokens):
                target = tokens[idx + 1]
                if tok == ">&" and (target.isdigit() or target == "-"):
                    continue
                if _is_outside_workspace_target(target, roots, base=eff_cwd):
                    return True
        for match in re.finditer(r"""(?:^|[\s;()|&])(?:\d*&?>>?\|?)\s*([^\s;&|<>\"'`]+|\"[^\"]+\"|'[^']+')""", stmt):
            target = match.group(1).strip("'\"")
            if not target.startswith("&") and _is_outside_workspace_target(target, roots, base=eff_cwd):
                return True

        # 2. Mutating shell commands in this statement.
        clean: list[str] = []
        i = 0
        while i < len(tokens):
            if tokens[i] in _SHELL_WRITE_REDIRS or tokens[i] in {"<", "<<", "<&"}:
                if clean and clean[-1].isdigit():
                    clean.pop()
                i += 2
                continue
            clean.append(tokens[i])
            i += 1
        while clean and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", clean[0]):
            clean.pop(0)
        if clean:
            cmd = Path(clean[0].replace("\\", "/")).name.lower().removesuffix(".exe")
            args = clean[1:]
            if cmd in _WRITE_ALL_CMDS:
                if any(not a.startswith("-") and _is_outside_workspace_target(a, roots, base=eff_cwd) for a in args):
                    return True
            elif cmd in _WRITE_DEST_CMDS:
                dest = None
                positionals: list[str] = []
                for j, a in enumerate(args):
                    if a == "-t" and j + 1 < len(args):
                        dest = args[j + 1]
                    elif a.startswith("--target-directory="):
                        dest = a.partition("=")[2]
                    elif not a.startswith("-") and not (j > 0 and args[j - 1] in {"-t", "-m", "-o", "-g"}):
                        positionals.append(a)
                target = dest or (positionals[-1] if positionals else None)
                if target and _is_outside_workspace_target(target, roots, base=eff_cwd):
                    return True
            elif cmd in {"sed", "perl"} and any(a == "-i" or a.startswith("-i") for a in args):
                if any(not a.startswith("-") and not re.match(r"^[sy]/", a) and ("/" in a or "\\" in a or a.startswith(("~", ".", "$"))) and _is_outside_workspace_target(a, roots, base=eff_cwd) for a in args):
                    return True
            elif cmd == "dd":
                if any(a.startswith("of=") and _is_outside_workspace_target(a[3:], roots, base=eff_cwd) for a in args):
                    return True
            elif cmd in {"tar", "unzip"}:
                for j, a in enumerate(args):
                    if a in {"-C", "-d"} and j + 1 < len(args) and _is_outside_workspace_target(args[j + 1], roots, base=eff_cwd):
                        return True
                    if a.startswith("--directory=") and _is_outside_workspace_target(a.partition("=")[2], roots, base=eff_cwd):
                        return True
            elif cmd in {"pip", "pip3", "uv", "python", "python3"} and "install" in args:
                for j, a in enumerate(args):
                    if a in {"-t", "--target", "--prefix"} and j + 1 < len(args) and _is_outside_workspace_target(args[j + 1], roots, base=eff_cwd):
                        return True
                    if a.startswith(("--target=", "--prefix=")) and _is_outside_workspace_target(a.partition("=")[2], roots, base=eff_cwd):
                        return True

        # 3. Common inline Python / Node write or delete calls.
        if any(_is_outside_workspace_target(m.group(1), roots, base=eff_cwd) for rx in _INLINE_WRITE_RES for m in rx.finditer(stmt)):
            return True
    return False


def _outside_shell_path(command: str, roots: SandboxRoots) -> bool:
    """Check explicit local paths before applying any automatic or saved approval."""
    ws = roots.workspace.resolve()
    eff_cwd = ws
    cwd_stack: list[Path] = []
    for kind, stmt in _iter_shell_events(command):
        if kind == "push":
            cwd_stack.append(eff_cwd)
            continue
        if kind == "pop":
            if cwd_stack:
                eff_cwd = cwd_stack.pop()
            continue
        cd_target = _parse_cd_target(stmt)
        if cd_target is not None:
            if not cd_target or cd_target == "-" or _is_outside_workspace_target(cd_target, roots, base=eff_cwd):
                return True
            _, eff_cwd = _advance_workspace_cwd(stmt, eff_cwd, ws)
            continue
        for word in _shell_tokens(stmt):
            if not word or word in _SHELL_OPERATORS:
                continue
            value = word.partition("=")[2] if word.startswith("-") and "=" in word else word
            if not value or value.startswith("-") or value.lower() in _NULL_SINKS:
                continue
            if "/" not in value and not value.startswith(("~", ".")):
                try:
                    if len(value.encode()) > 255 or not (eff_cwd / value).is_symlink():
                        continue
                except OSError:
                    return True
            if _is_outside_workspace_target(value, roots, base=eff_cwd):
                return True
    try:
        escaping = [e.name for e in ws.iterdir() if e.is_symlink() and not _is_relative_to(e, ws)]
    except OSError:
        escaping = []
    if any(re.search(rf"""(^|[\s"'`(=,:;]){re.escape(name)}(?:/|$|[\s"'`),;])""", command) for name in escaping):
        return True
    for m in re.finditer(r"""(?:^|[\s"'`(=,:;])((?:~/|/(?:etc|proc|sys|root|home|Users|secrets|private|var|tmp)/)[^\s"'`),;]*)""", command):
        if _is_outside_workspace_target(m.group(1), roots):
            return True
    return False


_MGMT_READ_ACTIONS = frozenset({
    "list",
    "get",
    "get_overview",
    "runs",
    "list_submissions",
    "inspect_mcp_source",
    "list_accounts",
    "list_groups",
})
_MGMT_EXPLICIT_CONFIRM_ACTIONS = frozenset({
    "update_account",
    "delete",
    "delete_system",
    "set_execution_policy",
    "publish",
    "set_access",
    "set_mandatory",
    "update_group",
})


def session_allow_key(name: str, arguments: dict | None = None) -> str:
    """Scoped allow key: Bash is always scoped to its command pattern, never blanket 'Bash'."""
    from pulla.harness.tools_catalog import command_pattern, short_name as _short

    registered = name.removeprefix("mcp__pulla__")
    if registered.startswith("mcp__"):
        return registered
    short = _short(name)
    if short == "Bash":
        pat = command_pattern(name, arguments or {})
        return f"cmd:Bash:{pat}"
    if short in {"ManageMyWorkspace", "ManageEnterprise"}:
        mod = str((arguments or {}).get("module") or "").strip().lower()
        act = str((arguments or {}).get("action") or "").strip().lower()
        return f"mgmt:{short}:{mod}:{act}"
    return short


def decide_tool(
    name: str,
    arguments: dict,
    roots: SandboxRoots,
    *,
    allow_bash: bool,
    allow_fs: bool,
    permission_level: str = "default",
    session_allows: set[str] | None = None,
    enterprise_readonly: bool = False,
    tool_policy: dict | None = None,
    command_allows: list | None = None,
    container_envelope: bool = False,
    file_access=None,
) -> ToolDecision:
    """Return allow / deny / confirm for one tool call."""
    from pulla.harness.tools_catalog import command_pattern, policy_for, short_name as _short

    session_allows = session_allows or set()
    short = name.removeprefix("mcp__pulla__")
    args = arguments or {}
    strict = permission_level == "strict"
    full_auto = permission_level == "full_auto"
    automatic = permission_level in {"permissive", "full_auto"}
    user_policy = policy_for(name, tool_policy)
    if user_policy == "deny":
        return _apply_policy(ToolDecision("deny", "你已关闭这个工具"), user_policy, full_auto=full_auto)
    if short.startswith("mcp__"):
        if enterprise_readonly:
            return _apply_policy(ToolDecision("allow", "已授权的只读 MCP", auto=True), user_policy, full_auto=full_auto)
        if strict:
            return ToolDecision("confirm", "逐步确认模式下使用写入工具需要确认", explicit_confirm=True)
        if automatic or name in session_allows or short in session_allows:
            return _apply_policy(ToolDecision("allow", "已授权的 MCP 工具", auto=True), user_policy, full_auto=full_auto)
        return ToolDecision("confirm", "此 MCP 工具可能修改数据，请确认")
    if short == "RequestFileAccess":
        if file_access is not None:
            needed = file_access.needs(name, args)
            if not needed:
                return ToolDecision("allow", "指定目录已授权", auto=True)
            for target, mode in needed:
                if file_access.is_denied(target, mode):
                    return ToolDecision(
                        "deny",
                        f"用户已拒绝访问「{target}」，请勿重复申请，改用本会话已有文件或向用户说明缺少该材料",
                    )
                if full_auto and mode == "write":
                    return ToolDecision("deny", "不允许写入会话目录之外的路径")
        if full_auto:
            return ToolDecision("allow", "全自动模式自动放行", auto=True)
        src = str(args.get("source") or "").strip() or "其他位置"
        sub = str(args.get("path") or "").strip()
        why = str(args.get("reason") or "").strip()
        target = f"{src}/{sub}" if sub else src
        msg = f"申请本轮只读访问「{target}」" + (f"：{why}" if why else "")
        return ToolDecision("confirm", msg, explicit_confirm=True)

    # Path tools first — always enforce workspace boundary before any session_allow shortcut.
    if short in {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep", "LS", "ReadWorkspaceFile", "WriteWorkspaceFile", "ListWorkspace"}:
        is_write = short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile"}
        if not allow_fs and is_write:
            return _apply_policy(ToolDecision("deny", "当前会话不能写入通用文件系统"), user_policy, full_auto=full_auto)
        if file_access is not None:
            needed = file_access.needs(name, args)
            for target, mode in needed:
                if file_access.is_denied(target, mode):
                    return ToolDecision(
                        "deny",
                        f"用户已拒绝访问「{target}」，请勿重复申请，改用本会话已有文件或向用户说明缺少该材料",
                    )
                if full_auto and mode == "write":
                    return ToolDecision("deny", "不允许写入会话目录之外的路径")
            if needed and not full_auto:
                return ToolDecision("confirm", "访问会话目录之外的文件需要授权", explicit_confirm=True)
        elif not (full_auto and not is_write):
            for raw in extract_paths(args):
                path = resolve_in_workspace(raw, roots)
                if path is None:
                    return _apply_policy(ToolDecision("deny", "无法解析路径"), user_policy, full_auto=full_auto)
                if any(_is_relative_to(path, ro) for ro in roots.readonly):
                    if is_write:
                        return _apply_policy(ToolDecision("deny", "shared/ 是个人跨会话资料库，会话里只读"), user_policy, full_auto=full_auto)
                    return ToolDecision("confirm", "读取个人共享文件需要授权", explicit_confirm=True)
                reason = path_forbidden(path, roots)
                if reason:
                    return _apply_policy(ToolDecision("deny", reason), user_policy, full_auto=full_auto)
        if not is_write:
            return _apply_policy(ToolDecision("allow", "读和搜索自动放行", auto=True), user_policy, full_auto=full_auto)
        if permission_level == "strict":
            return ToolDecision("confirm", "逐步确认模式下写入需要确认", explicit_confirm=True)
        return _apply_policy(ToolDecision("allow", "工作目录内写入自动放行", auto=True), user_policy, full_auto=full_auto)

    if short in {"Bash", "BashOutput", "KillShell"}:
        if not allow_bash:
            return _apply_policy(ToolDecision("deny", "当前会话未开放命令执行"), user_policy, full_auto=full_auto)
        if strict and short != "Bash":
            return ToolDecision("confirm", "逐步确认模式下使用命令需要确认", explicit_confirm=True)
        if short != "Bash":
            if automatic or name in session_allows or short in session_allows:
                return _apply_policy(ToolDecision("allow", "本会话已允许", auto=True), user_policy, full_auto=full_auto)
            return _apply_policy(ToolDecision("confirm", "需要确认后才能查看或停止命令"), user_policy, full_auto=full_auto)
        command = bash_command(args)
        if container_envelope and _LOOPBACK_HOST_PROBE_RE.search(command):
            return _apply_policy(
                ToolDecision(
                    "deny",
                    "容器隔离环境禁止探测本机或宿主机回环地址（127.0.0.1 / localhost / host.docker.internal），请勿访问宿主服务，改用当前工作区文件或内置工具。",
                ),
                user_policy,
                full_auto=full_auto,
            )
        if not container_envelope and _bash_writes_outside_workspace(command, roots):
            return _apply_policy(ToolDecision("deny", "不允许写入会话目录之外的路径"), user_policy, full_auto=full_auto)
        if full_auto:
            hard_denied = _full_auto_bash_denied(command, allow_cd_outside=file_access is not None)
            if hard_denied:
                return _apply_policy(ToolDecision("deny", hard_denied), user_policy, full_auto=True)
            if file_access is not None:
                for target, mode in file_access.needs(name, args):
                    if file_access.is_denied(target, mode):
                        return ToolDecision(
                            "deny",
                            f"用户已拒绝访问「{target}」，请勿重复申请，改用本会话已有文件或向用户说明缺少该材料",
                        )
                    if mode == "write":
                        return ToolDecision("deny", "不允许写入会话目录之外的路径")
            return _apply_policy(ToolDecision("allow", "全自动模式", auto=True), user_policy, full_auto=True)
        denied = bash_denied(command, container_envelope=container_envelope)
        if file_access is not None and denied == "不能离开本会话工作目录":
            denied = None  # Directory grants and Landlock enforce the actual I/O.
        if denied and ("密钥" in denied or "敏感" in denied or "离开" in denied):
            return _apply_policy(ToolDecision("deny", denied), user_policy, full_auto=full_auto)
        explicit_confirm = bash_requires_explicit_confirm(
            command,
            container_envelope=container_envelope,
        )
        if file_access is not None:
            needed = file_access.needs(name, args)
            for target, mode in needed:
                if file_access.is_denied(target, mode):
                    return ToolDecision(
                        "deny",
                        f"用户已拒绝访问「{target}」，请勿重复申请，改用本会话已有文件或向用户说明缺少该材料",
                    )
            if needed:
                return ToolDecision("confirm", "访问会话目录之外的文件需要授权", explicit_confirm=True)
        if not container_envelope and _outside_shell_path(command, roots):
            return ToolDecision("confirm", "命令涉及会话目录外的路径，请核对后授权本次执行", explicit_confirm=True)
        if strict or explicit_confirm:
            return ToolDecision("confirm", denied or "此命令需要逐次确认", explicit_confirm=True)
        is_public_net = bool(_PUBLIC_NET_BASH.search(command))
        # Sensitive probes (ports/host/env/traversal) ALWAYS require explicit per-call confirmation.
        # Public network commands inside container_envelope respect session_allows & command_allows once approved!
        if not explicit_confirm:
            pattern = command_pattern(name, args)
            for item in command_allows or []:
                if item.get("pattern") == pattern and _short(item.get("tool") or "") in {_short(name), short}:
                    return ToolDecision("allow", "按你的设置，这类命令已允许", auto=True)
            scoped = session_allow_key(name, args)
            if scoped in session_allows:
                return ToolDecision("allow", "本会话已允许同类命令", auto=True)
        is_host_inline = (not container_envelope) and bool(_HOST_INLINE_SCRIPT_BASH.search(command))
        if automatic:
            if is_host_inline:
                return _apply_policy(
                    ToolDecision("confirm", "本机模式下执行脚本需要确认；选「本会话都允许」后本会话同类命令不再逐条询问"),
                    user_policy,
                    full_auto=full_auto,
                )
            return _apply_policy(ToolDecision("allow", "宽松模式", auto=True), user_policy, full_auto=full_auto)
        if container_envelope and is_public_net and not denied and not explicit_confirm:
            return _apply_policy(
                ToolDecision("confirm", "涉及外部网络访问，请确认是否放行；选「本会话都允许」后本会话同类网络请求不再逐条询问"),
                user_policy,
                full_auto=full_auto,
            )
        # Container capability envelope: inside the isolated per-account Docker container,
        # local workspace commands (Python/Node/pipes/PDF/CSV tools) auto-run without nagging,
        # while network/env/localhost/traversal probes still require explicit human confirmation.
        if container_envelope and not denied and not explicit_confirm and permission_level != "strict":
            return _apply_policy(ToolDecision("allow", "容器能力包络内工作区命令自动放行", auto=True), user_policy, full_auto=full_auto)
        if bash_auto_allowed(command) and not explicit_confirm and permission_level != "strict":
            return _apply_policy(ToolDecision("allow", "沙箱内安全清单", auto=True), user_policy, full_auto=full_auto)
        confirm_reason = denied or (
            "本机模式下执行脚本需要确认；选「本会话都允许」后本会话同类命令不再逐条询问"
            if is_host_inline
            else "命令需要确认"
        )
        return _apply_policy(
            ToolDecision("confirm", confirm_reason, explicit_confirm=bool(explicit_confirm)),
            user_policy,
            full_auto=full_auto,
        )

    if short in {"ManageMyWorkspace", "ManageEnterprise"}:
        mod = str(args.get("module") or "").strip().lower()
        act = str(args.get("action") or "").strip().lower()
        if act in _MGMT_READ_ACTIONS:
            return _apply_policy(ToolDecision("allow", "管理模块只读查询", auto=True), user_policy, full_auto=full_auto)
        if act in _MGMT_EXPLICIT_CONFIRM_ACTIONS or not act:
            return ToolDecision(
                "confirm",
                f"高危管理操作（{mod or short}.{act or '?'}）必须由本人逐次确认",
                explicit_confirm=True,
            )
        if not strict:
            scoped = session_allow_key(name, args)
            if scoped in session_allows:
                return ToolDecision("allow", "本会话已允许同类管理操作", auto=True)
        return ToolDecision(
            "confirm",
            f"管理变更操作（{mod or short}.{act}）需要你的确认",
            explicit_confirm=strict,
        )

    browser_read = short == "Browser" and args.get("action") in {
        "status", "observe", "read", "screenshot", "tabs", "network", "console", "response", "help",
    }
    read_only = browser_read or (short in _READ_ONLY_TOOLS and not args.get("copy_sha256") and not args.get("copy_files"))
    task_tool = short in {"Agent", "Task", "TaskOutput", "TaskStop", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}
    if task_tool and not (allow_fs or allow_bash):
        return ToolDecision("deny", "当前会话未开放子任务能力")
    if strict and not read_only:
        return ToolDecision("confirm", "逐步确认模式下此操作需要确认", explicit_confirm=True)
    pattern = command_pattern(name, args)
    for item in command_allows or []:
        if item.get("pattern") == pattern and _short(item.get("tool") or "") in {_short(name), short}:
            return ToolDecision("allow", "按你的设置，这类工具已允许", auto=True)
    if name in session_allows or short in session_allows:
        return ToolDecision("allow", "本会话已允许", auto=True)

    if task_tool:
        return _apply_policy(ToolDecision("allow", "原生子任务与后台任务", auto=True), user_policy, full_auto=full_auto)

    if permission_level == "default" and (short in {"SearchWeb", "FetchWeb", "WebFetch", "WebSearch", "BrowserExecute"}
                                          or (short == "Browser" and not browser_read and args.get("action") != "handoff")):
        return ToolDecision("confirm", "此操作可能访问外部网络，请确认")
    if name.startswith("mcp__") and not (enterprise_readonly or automatic or read_only):
        return ToolDecision("confirm", "使用此工具需要确认")

    # Built-in in-process tools with no path (ListSkills, ReadSkill, template, work).
    return _apply_policy(ToolDecision("allow", "会话内建工具", auto=True), user_policy, full_auto=full_auto)


def sandbox_settings(*, allow_bash: bool) -> dict:
    """SDK sandbox options. Unknown fields are ignored by older SDKs."""
    return {
        "enabled": True,
        "autoAllowBashIfSandboxed": bool(allow_bash),
        "allowUnsandboxedCommands": False,
    }
