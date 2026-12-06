"""The only Pulla package allowed to import `claude_agent_sdk`.

Ordinary sessions and the template assistant share this host: the same
runtime, the same working-directory sandbox, and the same Claude Agent SDK
container (a per-session CLI subprocess). Profiles differ only by system
prompt and the tools/permissions they attach.
"""

from __future__ import annotations


def available() -> bool:
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return False
    return True


def bundled_cli() -> str | None:
    from pulla.sdkhost.cli import bundled_cli as _bundled

    return _bundled()
