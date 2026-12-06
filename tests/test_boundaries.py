"""The work-order engine must stay free of harness, SDK and company adapters."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "pulla"

FORBIDDEN_PREFIXES = (
    "claude_agent_sdk",
    "anthropic",
    "app.",
    "pulla.harness",
    "pulla.executor",
    "pulla.packs",
    "pulla.skill",
)

# A company system client has no place in the engine.
FORBIDDEN_SUBSTRINGS = ("company_client", "ticket_client")


def py_files(package: str):
    return sorted((ROOT / package).rglob("*.py"))


def imports_of(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_work_engine_does_not_import_harness_or_company_adapters():
    found = []
    for path in py_files("work"):
        for name in imports_of(path):
            if name.startswith(FORBIDDEN_PREFIXES) or any(s in name for s in FORBIDDEN_SUBSTRINGS):
                found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []


def test_executor_does_not_import_the_sdk_or_company_adapters():
    found = []
    for path in py_files("executor"):
        for name in imports_of(path):
            if name.startswith(("claude_agent_sdk", "app.")):
                found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []


def test_harness_adapter_does_not_import_claude_agent_sdk_at_module_level():
    found = []
    for path in py_files("harness"):
        for name in imports_of(path):
            if name.startswith("claude_agent_sdk"):
                found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []


def test_issue_triage_pack_does_not_import_company_clients():
    found = []
    for path in py_files("packs"):
        for name in imports_of(path):
            if name.startswith(("app.", "requests", "httpx")):
                found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []


def test_periphery_does_not_import_sdk_or_company_adapters():
    found = []
    for package in ("accounts", "container", "sessions", "skills", "mcp", "schedule", "settings", "browser", "server"):
        for path in py_files(package):
            for name in imports_of(path):
                if name.startswith(("claude_agent_sdk", "app.")):
                    found.append(f"{path.relative_to(ROOT)} imports {name}")
    for path in [ROOT / "persist.py", ROOT / "secrets.py"]:
        if path.exists():
            for name in imports_of(path):
                if name.startswith(("claude_agent_sdk", "app.")):
                    found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []


def test_only_sdkhost_may_import_claude_agent_sdk():
    found = []
    for path in ROOT.rglob("*.py"):
        if "sdkhost" in path.parts:
            continue
        for name in imports_of(path):
            if name.startswith("claude_agent_sdk"):
                found.append(f"{path.relative_to(ROOT)} imports {name}")
    assert found == []
