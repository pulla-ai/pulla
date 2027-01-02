"""Windows AppContainer sandbox transport for Claude Agent SDK.

Lives under pulla.sdkhost per package boundary (only sdkhost imports claude_agent_sdk).
Runs the signed base Python interpreter with windows_sandbox.py so no unsigned console-script
.exe launcher is needed (avoids Smart App Control WinError 4551 and source-install missing shims).
"""

from __future__ import annotations

from typing import Any

from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from claude_agent_sdk.types import _configure_can_use_tool

from pulla.container import windows_sandbox


async def _empty_prompt_stream():
    if False:
        yield {}


class WindowsSandboxCLITransport(SubprocessCLITransport):
    """Prepend windows_sandbox.py script arguments after the Python interpreter."""

    def _build_command(self) -> list[str]:
        cmd = super()._build_command()
        script = str(windows_sandbox.__file__)
        return [cmd[0], "-I", "-S", script, *cmd[1:]]


def make_windows_sandbox_client(client_cls: type, options: Any):
    """Create a Claude SDK client whose subprocess transport wraps CLI in AppContainer."""
    opts = _configure_can_use_tool(options)
    transport = WindowsSandboxCLITransport(prompt=_empty_prompt_stream(), options=opts)
    return client_cls(options=options, transport=transport)
