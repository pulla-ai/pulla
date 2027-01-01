"""Assemble ClaudeAgentOptions for a Pulla session.

Imported only from `pulla.sdkhost`. Host-level policy (sandbox, hooks,
permissions and resume) is applied here.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from pulla.harness.runtime import ModelCredential, TurnRequest
from pulla.sdkhost.cli import bundled_cli
from pulla.sdkhost.env import cli_environ
from pulla.sdkhost.sandbox import SandboxRoots, sandbox_settings


FS_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep")
BASH_TOOLS = ("Bash",)
TASK_TOOLS = ("Agent", "Task")
# Network tools:
# * The CLI's own WebSearch is a server-side tool of one model vendor and is
#   missing behind 火山方舟 / other Anthropic-compatible endpoints; its
#   WebFetch summarises with a second vendor model call. Both stay off.
# * Basic lookups go through Pulla's in-process SearchWeb / FetchWeb
#   (pulla.browser.net: SSRF guard, size/time limits, per-request system
#   proxy, multi-engine fallback). Interactive or logged-in pages go through
#   the built-in Browser. Bash can also connect from the account sandbox.
# PULLA_SDK_WEBTOOLS=1 re-enables the CLI tools for a vendor-native endpoint.
NETWORK_BUILTINS = ("WebFetch", "WebSearch")
ALWAYS_DISALLOWED = (
    "TeamCreate",
    "SendMessage",
    "WebFetch",
    "WebSearch",
    "Skill",
    "NotebookEdit",
    "EnterPlanMode",
    "ExitPlanMode",
)
# Exported for compatibility with tests inspecting default restrictions.
DISALLOWED = ALWAYS_DISALLOWED


def model_betas(credential: ModelCredential) -> list[str]:
    """Optional Anthropic beta flags (e.g. context-1m-2025-08-07)."""
    raw = os.environ.get("PULLA_MODEL_BETAS")
    if raw is not None:
        return [item.strip() for item in raw.split(",") if item.strip()]
    if os.environ.get("PULLA_ENABLE_1M_CONTEXT") == "1":
        model = (credential.model or "").lower()
        if "claude" in model and any(ver in model for ver in ("sonnet-4", "sonnet-5", "opus-4", "opus-5")):
            return ["context-1m-2025-08-07"]
    return []


def _supported(cls, kwargs: dict) -> dict:
    try:
        signature = inspect.signature(cls)
        names = set(signature.parameters)
    except (TypeError, ValueError):
        return kwargs
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()):
        return kwargs
    return {key: value for key, value in kwargs.items() if key in names}


def build_options(
    request: TurnRequest,
    *,
    credential: ModelCredential,
    mcp_servers: dict | None = None,
    hooks: dict | None = None,
    can_use_tool: Callable | None = None,
    stderr: Callable | None = None,
) -> Any:
    from claude_agent_sdk import ClaudeAgentOptions

    workspace = Path(request.workspace).resolve()
    access = request.file_access
    local = access is not None and not access.docker
    if local:
        from pulla.accounts.paths import actor_dirname
        config_root = access.data_dir / "sdk-config" / actor_dirname(access.actor)
        if config_root.resolve() != config_root:
            raise ValueError("SDK 目录不能是链接")
    else:
        config_root = Path(request.config_root or (workspace.parent.parent / "sdk-config")).resolve()
    config_root.mkdir(parents=True, exist_ok=True)
    try:
        config_root.chmod(0o700)
    except OSError:
        pass

    env = cli_environ(credential, config_dir=config_root)
    tmp_dir = config_root / "tmp" if local else config_root
    if tmp_dir.resolve() != tmp_dir:
        raise ValueError("SDK 临时目录不能是链接")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(tmp_dir)
    if local:
        env["CLAUDE_CODE_TMPDIR"] = str(tmp_dir)
    is_chat = request.profile == "chat"
    allowed: list[str] = []
    disallowed = list(ALWAYS_DISALLOWED)
    if os.environ.get("PULLA_SDK_WEBTOOLS") == "1":
        disallowed = [name for name in disallowed if name not in NETWORK_BUILTINS]

    if is_chat and request.allow_fs:
        # Preserve native Claude Code toolset (including subagents & background tasks)
        # while gating disallowed/restricted tools through disallowed_tools + PreToolUse.
        tools: Any = {"type": "preset", "preset": "claude_code"}
        allowed.extend(["Read", "Glob", "Grep", "Agent", "Task", "TaskOutput", "TaskStop", "TodoWrite"])
        if request.permission_level != "strict":
            allowed.extend(["Write", "Edit"])
        if not request.allow_bash:
            disallowed.extend(["Bash", "BashOutput", "KillShell"])
    else:
        tools = []
        if request.allow_fs:
            tools.extend(FS_TOOLS)
            allowed.extend(["Read", "Glob", "Grep"])
            if request.permission_level != "strict":
                allowed.extend(["Write", "Edit"])
        if request.allow_bash:
            tools.append("Bash")
        disallowed.extend(TASK_TOOLS)

    if local:
        # The local shell is a separate, credential-free sandboxed MCP tool.
        tools = list(FS_TOOLS) if request.allow_fs else []
        if is_chat and request.allow_fs:
            tools.extend(["Agent", "Task", "TaskOutput", "TaskStop", "TodoWrite",
                          "TaskCreate", "TaskList", "TaskGet", "TaskUpdate", "AskUserQuestion"])
        disallowed.extend(["Bash", "BashOutput", "KillShell", "PowerShell", "Monitor"])

    for spec in request.tools:
        tool_name = f"mcp__pulla__{spec.name}"
        if tool_name not in allowed and spec.auto_allow:
            allowed.append(tool_name)

    if is_chat and os.environ.get("PULLA_SDK_CLAUDE_CODE_PRESET") == "1":
        system_prompt: Any = {
            "type": "preset",
            "preset": "claude_code",
            "append": request.system_prompt,
        }
    else:
        system_prompt = request.system_prompt

    betas = model_betas(credential)
    kwargs = dict(
        system_prompt=system_prompt,
        cwd=str(workspace),
        cli_path=bundled_cli(),
        env=env,
        model=credential.model,
        mcp_servers=mcp_servers or {},
        tools=tools,
        disallowed_tools=list(dict.fromkeys(disallowed)),
        # Whole-tool allow rules bypass the SDK permission callback.
        allowed_tools=[] if can_use_tool else allowed,
        permission_mode="default",
        can_use_tool=can_use_tool,
        setting_sources=[],
        strict_mcp_config=True,
        # A tool image (up to 5 MB) can be echoed as base64 in both the
        # tool result and its metadata on a single CLI JSON line.
        max_buffer_size=16 * 1024 * 1024,
        include_partial_messages=True,
        skills=[],
        hooks=hooks or {},
        stderr=stderr,
        sandbox=sandbox_settings(allow_bash=request.allow_bash),
        # NativeSession matches each streamed input UUID against its CLI acknowledgement.
        extra_args={"replay-user-messages": None},
    )
    if credential.effort:
        kwargs["effort"] = credential.effort
    if betas:
        kwargs["betas"] = betas
    # The CLI rejects passing --session-id together with --resume unless
    # --fork-session is also set, AND rejects reusing an existing --session-id
    # whose .jsonl transcript already exists on disk (e.g. after a failed first
    # turn, rewind, or clear-context). Always mint a fresh UUID when starting a
    # new CLI transcript, and resume the persisted sdk_session_id thereafter.
    if request.sdk_session_id:
        kwargs["resume"] = request.sdk_session_id
    else:
        kwargs["session_id"] = str(uuid4())
    # Drop unset optional values that some versions reject.
    if not kwargs["cli_path"]:
        kwargs.pop("cli_path")
    if not kwargs["stderr"]:
        kwargs.pop("stderr")
    if not kwargs["can_use_tool"]:
        kwargs.pop("can_use_tool")
    if not kwargs["mcp_servers"]:
        # Still pass an empty dict when supported — it prevents the CLI from
        # loading user MCP config together with setting_sources=[].
        pass
    if local:
        from pulla.container.local_sandbox import cli_wrapper
        kwargs["cli_path"] = cli_wrapper(access, config_root, kwargs.get("cli_path"), env)
        kwargs["sandbox"] = {"enabled": False}  # Applied to the whole CLI by the launcher.
    return ClaudeAgentOptions(**_supported(ClaudeAgentOptions, kwargs))


def workspace_roots(request: TurnRequest) -> SandboxRoots:
    workspace = Path(request.workspace).resolve()
    data_root = (Path(request.data_root) if request.data_root else workspace.parent.parent).resolve()
    secrets_root = (Path(request.secrets_root) if request.secrets_root else data_root / "secrets").resolve()
    config_root = (Path(request.config_root) if request.config_root else data_root / "sdk-config").resolve()
    return SandboxRoots(
        workspace=workspace,
        data_root=data_root,
        secrets_root=secrets_root,
        config_root=config_root,
    )
