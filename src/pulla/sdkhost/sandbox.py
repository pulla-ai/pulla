"""Working-directory sandbox and PreToolUse policy.

Defense order: workspace cwd → OS / SDK sandbox → permission rules →
PreToolUse path and command checks → interactive confirmation when needed.

This module does not import the Claude Agent SDK, so policy tests can run
without the optional extra.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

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
    "mkdir",
    "cp",
    "mv",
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
        python\s+-c|python3\s+-c|perl\s+-e|ruby\s+-e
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
    except (OSError, ValueError):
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
        if resolved == target or _is_relative_to(resolved, target) or target == resolved:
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


def bash_denied(command: str, *, container_envelope: bool = False) -> str | None:
    text = (command or "").strip()
    if not text:
        return "缺少命令"
    if _ALWAYS_DENIED_BASH.search(text):
        return "这条命令不允许自动执行"
    if not container_envelope and _HOST_ONLY_DENIED_BASH.search(text):
        return "这条命令不允许自动执行"
    # Block obvious traversal and home/secrets reads in the raw text.
    if re.search(r"(^|\s)cd\s+(\.\./|/|~)", text):
        return "不能离开本会话工作目录"
    if "../" in text or "/secrets" in text or "~/.ssh" in text:
        # Still allow a confirm rather than a hard deny for some of these;
        # hard-deny the clearly sensitive ones.
        if "secrets" in text or ".ssh" in text or ".gnupg" in text:
            return "不能访问密钥或敏感目录"
    return None


def bash_auto_allowed(command: str) -> bool:
    text = (command or "").strip()
    if not text or SHELL_META.search(text):
        # A simple `ls | wc` is still potentially fine, but keep auto-allow
        # conservative: no shell metacharacters.
        if "|" in text or ";" in text or "&&" in text:
            return False
    denied = bash_denied(text)
    if denied or _HOST_INLINE_SCRIPT_BASH.search(text):
        return False
    lowered = text.lower()
    for prefix in SAFE_BASH_PREFIXES:
        if lowered == prefix or lowered.startswith(prefix + " "):
            return True
    return False


def _apply_policy(decision: ToolDecision, user_policy: str | None) -> ToolDecision:
    if user_policy == "confirm" and decision.action == "allow":
        return ToolDecision("confirm", "按你的设置，使用前需要确认")
    return decision

_SENSITIVE_PROBE_RE = re.compile(
    r"(^|[\s;|&])(?:nc|ncat|nmap|lsof|ss|netstat|telnet|ssh|scp|ftp|printenv|env)\b"
    r"|127\.0\.0\.1|localhost|0\.0\.0\.0|host\.docker\.internal|169\.254\.169\.254"
    r"|os\.environ",
    re.I,
)


def bash_requires_explicit_confirm(command: str, *, container_envelope: bool = False) -> bool:
    """Commands that probe host network/ports/environment must never inherit broad session allows."""
    text = (command or "").strip()
    if not text:
        return True
    if bash_denied(text, container_envelope=container_envelope):
        return True
    if "../" in text or "/etc" in text or "/proc" in text:
        return True
    if _SENSITIVE_PROBE_RE.search(text):
        return True
    if not container_envelope and _PUBLIC_NET_BASH.search(text):
        return True
    return False


def session_allow_key(name: str, arguments: dict | None = None) -> str:
    """Scoped allow key: Bash is always scoped to its command pattern, never blanket 'Bash'."""
    from pulla.harness.tools_catalog import command_pattern, short_name as _short

    short = _short(name)
    if short == "Bash":
        pat = command_pattern(name, arguments or {})
        return f"cmd:Bash:{pat}"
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
    short = name.split("__")[-1] if name.startswith("mcp__") else name
    args = arguments or {}
    user_policy = policy_for(name, tool_policy)
    if user_policy == "deny":
        return _apply_policy(ToolDecision("deny", "你已关闭这个工具"), user_policy)
    if short == "RequestFileAccess":
        if file_access is not None and not file_access.needs(name, args):
            return ToolDecision("allow", "指定目录已授权", auto=True)
        src = str(args.get("source") or "").strip() or "其他位置"
        sub = str(args.get("path") or "").strip()
        why = str(args.get("reason") or "").strip()
        target = f"{src}/{sub}" if sub else src
        msg = f"申请本轮只读访问「{target}」" + (f"：{why}" if why else "")
        return ToolDecision("confirm", msg)

    # Path tools first — always enforce workspace boundary before any session_allow shortcut.
    if short in {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep", "LS", "ReadWorkspaceFile", "WriteWorkspaceFile", "ListWorkspace"}:
        if not allow_fs and short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile"}:
            return _apply_policy(ToolDecision("deny", "当前会话不能写入通用文件系统"), user_policy)
        for raw in extract_paths(args):
            if file_access is not None:
                mode = "write" if short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile"} else "read"
                if not file_access.permitted(raw, mode):
                    return ToolDecision("confirm", "访问会话目录之外的文件需要授权")
                continue
            path = resolve_in_workspace(raw, roots)
            if path is None:
                return _apply_policy(ToolDecision("deny", "无法解析路径"), user_policy)
            if any(_is_relative_to(path, ro) for ro in roots.readonly):
                if short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile"}:
                    return _apply_policy(ToolDecision("deny", "shared/ 是个人跨会话资料库，会话里只读"), user_policy)
                continue
            reason = path_forbidden(path, roots)
            if reason:
                return _apply_policy(ToolDecision("deny", reason), user_policy)
        if name in session_allows or short in session_allows:
            return ToolDecision("allow", "本会话已允许", auto=True)
        if short in {"Read", "Glob", "Grep", "LS", "ReadWorkspaceFile", "ListWorkspace"}:
            return _apply_policy(ToolDecision("allow", "读和搜索自动放行", auto=True), user_policy)
        if short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile"}:
            if permission_level == "strict":
                return _apply_policy(ToolDecision("confirm", "严格模式下写入需要确认"), user_policy)
            return _apply_policy(ToolDecision("allow", "工作目录内写入自动放行", auto=True), user_policy)

    if short in {"Bash", "BashOutput", "KillShell"}:
        if not allow_bash:
            return _apply_policy(ToolDecision("deny", "当前会话未开放命令执行"), user_policy)
        if short != "Bash":
            if name in session_allows or short in session_allows:
                return ToolDecision("allow", "本会话已允许", auto=True)
            return _apply_policy(ToolDecision("confirm", "需要确认后才能查看或停止命令"), user_policy)
        command = bash_command(args)
        if container_envelope and _LOOPBACK_HOST_PROBE_RE.search(command):
            return _apply_policy(
                ToolDecision(
                    "deny",
                    "容器隔离环境禁止探测本机或宿主机回环地址（127.0.0.1 / localhost / host.docker.internal），请勿访问宿主服务，改用当前工作区文件或内置工具。",
                ),
                user_policy,
            )
        denied = bash_denied(command, container_envelope=container_envelope)
        if file_access is not None and denied == "不能离开本会话工作目录":
            denied = None  # Directory grants and Landlock enforce the actual I/O.
        if denied and ("密钥" in denied or "敏感" in denied or "离开" in denied):
            return _apply_policy(ToolDecision("deny", denied), user_policy)
        explicit_confirm = bash_requires_explicit_confirm(command, container_envelope=container_envelope)
        if file_access is not None:
            explicit_confirm = bool(denied or _SENSITIVE_PROBE_RE.search(command))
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
        if permission_level == "permissive":
            if denied or explicit_confirm:
                return _apply_policy(
                    ToolDecision(
                        "confirm",
                        denied or "涉及网络/环境或工作区外探测，需要逐次确认",
                        explicit_confirm=bool(explicit_confirm),
                    ),
                    user_policy,
                )
            if is_host_inline:
                return _apply_policy(
                    ToolDecision("confirm", "本机模式下执行脚本需要确认；选「本会话都允许」后本会话同类命令不再逐条询问"),
                    user_policy,
                )
            return _apply_policy(ToolDecision("allow", "宽松模式", auto=True), user_policy)
        if container_envelope and is_public_net and not denied and not explicit_confirm:
            return _apply_policy(
                ToolDecision("confirm", "涉及外部网络访问，请确认是否放行；选「本会话都允许」后本会话同类网络请求不再逐条询问"),
                user_policy,
            )
        # Container capability envelope: inside the isolated per-account Docker container,
        # local workspace commands (Python/Node/pipes/PDF/CSV tools) auto-run without nagging,
        # while network/env/localhost/traversal probes still require explicit human confirmation.
        if container_envelope and not denied and not explicit_confirm and permission_level != "strict":
            return _apply_policy(ToolDecision("allow", "容器能力包络内工作区命令自动放行", auto=True), user_policy)
        if bash_auto_allowed(command) and not explicit_confirm and permission_level != "strict":
            return _apply_policy(ToolDecision("allow", "沙箱内安全清单", auto=True), user_policy)
        confirm_reason = denied or (
            "本机模式下执行脚本需要确认；选「本会话都允许」后本会话同类命令不再逐条询问"
            if is_host_inline
            else "命令需要确认"
        )
        return _apply_policy(
            ToolDecision("confirm", confirm_reason, explicit_confirm=bool(explicit_confirm)),
            user_policy,
        )

    pattern = command_pattern(name, args)
    for item in command_allows or []:
        if item.get("pattern") == pattern and _short(item.get("tool") or "") in {_short(name), short}:
            return ToolDecision("allow", "按你的设置，这类工具已允许", auto=True)
    if name in session_allows or short in session_allows:
        return ToolDecision("allow", "本会话已允许", auto=True)

    if short in {"Agent", "Task", "TaskOutput", "TaskStop", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}:
        if not allow_fs and not allow_bash:
            return _apply_policy(ToolDecision("deny", "当前会话未开放子任务能力"), user_policy)
        return _apply_policy(ToolDecision("allow", "原生子任务与后台任务", auto=True), user_policy)

    if name.startswith("mcp__") or short.startswith("mcp__"):
        if enterprise_readonly:
            return _apply_policy(ToolDecision("allow", "企业只读 MCP 自动放行", auto=True), user_policy)
        if permission_level == "permissive":
            return _apply_policy(ToolDecision("allow", "宽松模式", auto=True), user_policy)
        # In-process Pulla tools (skills, templates, work, browser) are
        # decided by auto_allow on the tool spec; the caller passes that
        # as enterprise_readonly or session_allows, or we confirm.
        return _apply_policy(ToolDecision("confirm", "MCP 工具需要确认"), user_policy)

    # Built-in in-process tools with no path (ListSkills, ReadSkill, template, work).
    return _apply_policy(ToolDecision("allow", "会话内建工具", auto=True), user_policy)


def sandbox_settings(*, allow_bash: bool) -> dict:
    """SDK sandbox options. Unknown fields are ignored by older SDKs."""
    return {
        "enabled": True,
        "autoAllowBashIfSandboxed": bool(allow_bash),
        "allowUnsandboxedCommands": False,
        "network": {"allowed": False},
    }
