"""On-disk secrets for model keys and MCP subscription credentials.

Personal MCP access configurations can be retrieved by their signed-in owner.
Model and connector credentials are write-only through the HTTP API.
This module does not open or source a .env file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile

SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def _clean(part: str, label: str) -> str:
    text = (part or "").strip()
    if not text or not SAFE.fullmatch(text) or text in {".", ".."}:
        raise ValueError(f"{label}不合法")
    return text


class SecretBox:
    def __init__(self, root):
        self.root = Path(root)
        # Upgrade historical credential files (including backups) before serving requests.
        if self.root.is_dir():
            for path in list(self.root.glob("*.json")) + list((self.root / "mcp").glob("*/*.json")):
                self._read(path)


    def _prepare(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass

    def _write(self, path: Path, payload: dict):
        self._prepare(path)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".saving-", delete=False) as file:
                temp = Path(file.name)
                token = self.encrypt_text(json.dumps(payload, ensure_ascii=False))
                json.dump({"_sealed_v2": token}, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def _read(self, path: Path) -> dict:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("凭证文件已损坏，请从备份恢复") from exc
        if not isinstance(data, dict):
            raise ValueError("凭证文件格式无效")
        if "_sealed_v2" in data:
            return json.loads(self.decrypt_text(data["_sealed_v2"]))
        if "_sealed_v1" in data:
            data = json.loads(self._work_cipher().decrypt(data["_sealed_v1"].encode()))
        self._write(path, data)
        return data

    def encrypt_text(self, value: str) -> str:
        return self._cipher().encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt_text(self, value: str) -> str:
        from cryptography.fernet import InvalidToken
        try:
            return self._cipher(create=False).decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, FileNotFoundError) as exc:
            raise ValueError("无法解密凭证，请恢复部署密钥") from exc

    def _cipher(self, create=True):
        from cryptography.fernet import Fernet
        key = os.environ.get("PULLA_SECRET_KEY")
        if key:
            if len(key.encode()) < 32:
                raise ValueError("PULLA_SECRET_KEY 至少需要 32 字节")
            return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
        return self._work_cipher(create=create)

    def model_path(self) -> Path:
        return self.root / "model.json"

    def mcp_path(self, actor: str, service: str) -> Path:
        return self.root / "mcp" / _clean(actor, "账号") / f"{_clean(service, '服务')}.json"

    def get_model(self) -> dict:
        return self._read(self.model_path())

    def put_model(self, **fields):
        current = self.get_model()
        for key, value in fields.items():
            if value is None:
                continue
            if value == "" and key in current:
                del current[key]
                continue
            current[key] = value
        self._write(self.model_path(), current)
        return {k: v for k, v in current.items() if k != "api_key"}

    def get_mcp(self, actor: str, service: str) -> dict:
        return self._read(self.mcp_path(actor, service))

    def put_mcp(self, actor: str, service: str, credentials: dict | None):
        if credentials is None:
            return
        path = self.mcp_path(actor, service)
        current = self._read(path)
        for key, value in dict(credentials).items():
            if value is None:
                continue
            if value == "":
                current.pop(str(key), None)
            else:
                current[str(key)] = value
        self._write(path, current)

    def delete_mcp(self, actor: str, service: str):
        path = self.mcp_path(actor, service)
        if path.is_file():
            path.unlink()

    def mcp_keys(self, actor: str, service: str) -> list[str]:
        return sorted(self.get_mcp(actor, service).keys())

    def _work_cipher(self, *, create=False):
        from cryptography.fernet import Fernet
        key_path = self.root / ".work-key"
        if create and not key_path.exists():
            self._prepare(key_path)
            # Publish a complete 0600 key atomically, including across server processes.
            with tempfile.NamedTemporaryFile(dir=self.root) as temp:
                temp.write(Fernet.generate_key())
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, key_path)
                except FileExistsError:
                    pass
        return Fernet(key_path.read_bytes())

    def get_json(self, name: str) -> dict:
        path = self.root / f"{_clean(name, '凭证槽')}.json"
        return self._read(path)

    def put_json(self, name: str, payload: dict) -> None:
        self._write(self.root / f"{_clean(name, '凭证槽')}.json", payload)
        if name.startswith(("work-test-", "work-prod-")):
            from pulla.work.connector_cache import invalidate
            slot = name.split("-", 2)[2].partition("--actor--")[0]
            invalidate(self.root, slot)

    def delete_work_slot(self, slot: str):
        from pulla.work.connector_cache import invalidate
        from pulla.work.connector_slots import slot_key
        for env in ("test", "prod"):
            stem = slot_key(env, slot)
            (self.root / (stem + ".json")).unlink(missing_ok=True)
            for path in self.root.glob(stem + "--actor--*.json"):
                path.unlink(missing_ok=True)
        invalidate(self.root, slot)

    def seal_existing_work_slot(self, slot: str):
        for env in ("test", "prod"):
            self.get_json(f"work-{env}-{_clean(slot, '凭证槽')}")
