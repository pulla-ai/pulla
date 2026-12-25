"""Account environment variables (云电脑「环境变量」).

Stored in accounts/<actor>/config/env.json (0600, layout owned by
pulla.accounts). Values are treated as secrets: the HTTP API only ever
returns names and timestamps, never values.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

from pulla.persist import now

NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_VALUE = 16 * 1024
MAX_VARS = 64

# Names the runtime owns; an account must not override them.
RESERVED_EXACT = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD", "TMPDIR", "TMP", "TEMP",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES", "PROGRAMW6432", "MSYSTEM", "MSYS",
    "HOSTNAME", "TERM", "LANG", "LC_ALL", "TZ", "LD_PRELOAD", "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "PYTHONPATH", "NODE_OPTIONS",
}
RESERVED_PREFIX = ("ANTHROPIC_", "CLAUDE_", "PULLA_", "DOCKER_", "OTEL_", "LD_", "DYLD_", "BASH_", "PYTHON", "NODE_")

_LOCK = threading.Lock()


class EnvError(ValueError):
    pass


def check_name(name: str) -> str:
    text = str(name or "").strip()
    if not NAME.fullmatch(text):
        raise EnvError("变量名只能用字母、数字和下划线，且不能以数字开头")
    upper = text.upper()
    if upper in RESERVED_EXACT or upper.startswith(RESERVED_PREFIX):
        raise EnvError(f"「{text}」由系统使用，不能在这里设置")
    return text


def _env_path(data_dir, actor: str, *, create: bool = False) -> Path:
    try:
        from pulla.accounts.paths import account_env_path

        return account_env_path(data_dir, actor, create=create)
    except ImportError:  # pragma: no cover - accounts module always ships now
        from hashlib import sha256

        root = Path(data_dir).resolve() / "accounts" / sha256(actor.encode()).hexdigest()[:16] / "config"
        if create:
            root.mkdir(parents=True, exist_ok=True)
        return root / "env.json"


class AccountEnv:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()

    def _load(self, actor: str) -> dict:
        path = _env_path(self.data_dir, actor)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for key, value in data.items():
            # Accept both {NAME: "v"} and {NAME: {"value": "v", "updated_at": ...}}.
            if isinstance(value, dict):
                if isinstance(value.get("value"), str):
                    out[key] = {"value": value["value"], "updated_at": value.get("updated_at") or ""}
            elif isinstance(value, str):
                out[key] = {"value": value, "updated_at": ""}
        return out

    def _save(self, actor: str, data: dict) -> None:
        path = _env_path(self.data_dir, actor, create=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def names(self, actor: str) -> list[dict]:
        """Public listing: names only. Values never leave this module."""
        data = self._load(actor)
        return [{"name": key, "set": True, "updated_at": data[key]["updated_at"]} for key in sorted(data)]

    def values(self, actor: str) -> dict[str, str]:
        """For the runtime only (injected into the CLI / container process)."""
        out = {}
        for key, item in self._load(actor).items():
            try:
                check_name(key)
            except EnvError:
                continue
            out[key] = item["value"]
        return out

    def put(self, actor: str, name: str, value: str) -> dict:
        name = check_name(name)
        if not isinstance(value, str):
            raise EnvError("变量值必须是文本")
        if len(value.encode("utf-8")) > MAX_VALUE:
            raise EnvError("变量值太长（上限 16 KB）")
        if "\x00" in value:
            raise EnvError("变量值不能包含空字符")
        with _LOCK:
            data = self._load(actor)
            if name not in data and len(data) >= MAX_VARS:
                raise EnvError(f"最多保存 {MAX_VARS} 个环境变量")
            data[name] = {"value": value, "updated_at": now()}
            self._save(actor, data)
        return {"name": name, "set": True, "updated_at": data[name]["updated_at"]}

    def delete(self, actor: str, name: str) -> dict:
        name = str(name or "").strip()
        with _LOCK:
            data = self._load(actor)
            if name not in data:
                raise EnvError(f"没有这个变量：{name}")
            data.pop(name)
            self._save(actor, data)
        return {"ok": True, "name": name}
