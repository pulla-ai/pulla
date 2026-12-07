"""Locate the CLI that shipped with the installed Claude Agent SDK package.

Never fall back to a user-global `claude` on PATH: that binary may be an
older Claude Code install.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def bundled_cli() -> str | None:
    try:
        import claude_agent_sdk
    except ImportError:
        return None
    root = Path(claude_agent_sdk.__file__).resolve().parent
    names = {"claude", "claude-agent", "embedded-claude"}
    matches: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name not in names and path.name not in {n + ".exe" for n in names}:
            continue
        if path.stat().st_mode & 0o111 or path.suffix == ".exe":
            matches.append(path)
    # Prefer a clearly bundled binary over a generic name deeper in the tree.
    preferred = [p for p in matches if "claude-code" in str(p) or "cli" in str(p) or p.name in {"claude", "claude.exe"}]
    chosen = preferred[0] if preferred else (matches[0] if matches else None)
    return str(chosen) if chosen else None


def bundled_version() -> str:
    import subprocess
    from importlib.metadata import version
    installed = version("claude-agent-sdk")
    if installed != "0.2.189":
        raise RuntimeError(f"SDK 版本 {installed} 与项目锁定的 0.2.189 不符，请运行 uv sync --extra server --extra harness")
    path = bundled_cli()
    if not path:
        raise RuntimeError("缺少 SDK 自带 CLI，请重新安装 pulla[harness]")
    return subprocess.check_output([path, "--version"], text=True, timeout=10).strip()
