"""Sandbox policy does not need the Claude Agent SDK package."""

from pathlib import Path

from pulla.sdkhost.sandbox import SandboxRoots, bash_auto_allowed, bash_denied, decide_tool, path_forbidden, resolve_in_workspace


def _roots(tmp_path: Path) -> SandboxRoots:
    data = tmp_path / "data"
    workspace = data / "sessions" / "s1"
    secrets = data / "secrets"
    other = data / "sessions" / "s2"
    config = data / "sdk-config"
    for path in (workspace, secrets, other, config):
        path.mkdir(parents=True)
    (secrets / "model.json").write_text("{}", encoding="utf-8")
    (other / "secret.txt").write_text("nope", encoding="utf-8")
    (workspace / "note.txt").write_text("ok", encoding="utf-8")
    return SandboxRoots(workspace=workspace, data_root=data, secrets_root=secrets, config_root=config)


def test_workspace_read_is_allowed_and_secrets_are_denied(tmp_path):
    roots = _roots(tmp_path)
    assert path_forbidden(roots.workspace / "note.txt", roots) is None
    assert "密钥" in (path_forbidden(roots.secrets_root / "model.json", roots) or "")
    assert path_forbidden(roots.data_root / "sessions" / "s2" / "secret.txt", roots)
    traversal = resolve_in_workspace("../secrets/model.json", roots)
    assert traversal is not None
    assert path_forbidden(traversal, roots)


def test_safe_bash_is_auto_allowed_and_env_dump_is_denied():
    assert bash_auto_allowed("ls -la")
    assert bash_auto_allowed("git status")
    assert not bash_auto_allowed("env")
    assert not bash_auto_allowed("printenv")
    assert bash_denied("printenv")
    assert bash_denied("curl https://example.com")
    assert bash_denied("cat ../secrets/model.json")


def test_decide_tool_respects_profile_and_permission_level(tmp_path):
    roots = _roots(tmp_path)
    allowed = decide_tool("Read", {"path": "note.txt"}, roots, allow_bash=True, allow_fs=True)
    assert allowed.action == "allow"
    denied = decide_tool(
        "Read",
        {"path": str(roots.secrets_root / "model.json")},
        roots,
        allow_bash=True,
        allow_fs=True,
    )
    assert denied.action == "deny"
    confirm = decide_tool("Bash", {"command": "python3 script.py"}, roots, allow_bash=True, allow_fs=True)
    assert confirm.action == "confirm"
    no_bash = decide_tool("Bash", {"command": "ls"}, roots, allow_bash=False, allow_fs=True)
    assert no_bash.action == "deny"
