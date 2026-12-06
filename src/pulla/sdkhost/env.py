"""Build a curated environment for the SDK CLI and keep secrets out of bash."""

from __future__ import annotations

import os
import re
from pathlib import Path

from pulla.harness.runtime import ModelCredential, looks_like_ark_plan

# Variables the CLI actually needs to start. Everything else is dropped.
_KEEP = {
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "ALL_PROXY",
    "all_proxy",
}

_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)

# Names we never copy from the parent process into the CLI environment.
_BLOCK = {
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "PULLA_API_KEY",
    "PULLA_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SESSION_TOKEN",
}


def curated_environ(src: dict | None = None) -> dict[str, str]:
    env = src if src is not None else os.environ
    clean: dict[str, str] = {}
    for name, value in env.items():
        if name in _BLOCK or _SECRET_NAME.search(name):
            continue
        if name in _KEEP and value is not None:
            clean[name] = str(value)
    return clean


def cli_environ(
    credential: ModelCredential,
    *,
    config_dir: Path,
    parent: dict | None = None,
) -> dict[str, str]:
    """Environment for the SDK CLI process.

    Credential values are included because the CLI must authenticate. A
    PreToolUse hook must still stop bash from dumping this environment.
    """
    env = curated_environ(parent)
    env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    # Do not inherit a user-global Claude config.
    env.pop("CLAUDE_CODE_OTEL", None)
    env["ANTHROPIC_BASE_URL"] = credential.base_url.rstrip("/")
    env["ANTHROPIC_MODEL"] = credential.model
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = credential.model
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = credential.model
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = credential.model
    env["CLAUDE_CODE_SUBAGENT_MODEL"] = credential.model
    if credential.auth == "auth_token":
        env["ANTHROPIC_AUTH_TOKEN"] = credential.api_key
        # Official Claude Code + Ark Plan setup leaves API_KEY empty so the
        # CLI does not send a conflicting official-Anthropic header.
        env["ANTHROPIC_API_KEY"] = ""
    else:
        env["ANTHROPIC_API_KEY"] = credential.api_key
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
    return env

def redact(text: str, credential: ModelCredential | None) -> str:
    if not text or credential is None or not credential.api_key:
        return text
    if credential.api_key not in text:
        return text
    return text.replace(credential.api_key, "***")
