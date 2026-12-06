"""Local accounts: name + password login, opaque bearer tokens.

Passwords are stored as salted PBKDF2-SHA256 hashes. Tokens are random and
only their SHA-256 digest is stored. No password or token is ever logged.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from urllib.parse import unquote

from pulla.persist import table_columns
from pulla.accounts.directory import Directory
from pulla.accounts.tokens import PersonalTokens, migrate_token_configs, migrate_tokens
from pulla.secrets import SecretBox
from pulla.persist import SqliteStore, now

ITERATIONS = 200_000
TOKEN_DAYS = 30
COOKIE = "pulla_token"
MAX_NAME = 40


class AuthError(Exception):
    pass


def _hash_password(password: str, salt: bytes) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return digest.hex()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def clean_name(name: str) -> str:
    text = " ".join((name or "").split())
    if not text:
        raise ValueError("请填写账号名")
    if len(text) > MAX_NAME:
        raise ValueError("账号名太长")
    return text


class AccountStore(Directory, PersonalTokens, SqliteStore):
    schema_upgrades = (migrate_tokens, migrate_token_configs)

    @cached_property
    def secrets(self) -> SecretBox:
        return SecretBox(self.path.parent / "secrets")

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS account (
                    name TEXT PRIMARY KEY,
                    salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS onboarding(actor TEXT PRIMARY KEY, dismissed INTEGER DEFAULT 0, started INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS account_token (
                    digest TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                """
            )
            cols = table_columns(db, "account")
            if "is_admin" not in cols:
                db.execute("ALTER TABLE account ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
            if "designer" not in cols:
                db.execute("ALTER TABLE account ADD COLUMN designer INTEGER")
            self.initialize_directory(db, cols)
            self._ready = True

    def designer_override(self, name):
        with self.tx(write=False) as db:
            row = db.execute("SELECT designer FROM account WHERE name=?", (name,)).fetchone()
            return bool(row[0]) if row and row[0] is not None else None

    def set_designer(self, name, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("请选择是否授予模板设计权限")
        with self.tx() as db:
            row = db.execute("SELECT * FROM account WHERE name=?", (name,)).fetchone()
            if row is None:
                raise ValueError("账号不存在")
            roles = set(self.effective_roles(row, name))
            if enabled:
                roles.add("template_admin")
            else:
                roles.discard("template_admin")
            from pulla.persist import dump
            db.execute("UPDATE account SET roles=?,roles_managed=1,designer=? WHERE name=?",
                       (dump(sorted(roles)), enabled, name))

    def exists(self, name: str) -> bool:
        with self.tx(write=False) as db:
            return db.execute("SELECT 1 FROM account WHERE name = ?", (name,)).fetchone() is not None

    def has_accounts(self) -> bool:
        with self.tx(write=False) as db:
            return db.execute("SELECT 1 FROM account LIMIT 1").fetchone() is not None

    def names(self) -> list[str]:
        with self.tx(write=False) as db:
            return [row[0] for row in db.execute("SELECT name FROM account ORDER BY created_at")]

    def admin_names(self) -> set[str]:
        with self.tx(write=False) as db:
            return {row[0] for row in db.execute("SELECT name FROM account WHERE is_admin = 1")}

    def setup_first_admin(self, name: str, password: str) -> str:
        from pulla.work.errors import Conflict

        name = clean_name(name)
        if len(password or "") < 8:
            raise ValueError("密码至少 8 位")
        salt = os.urandom(16)
        stamp = now()
        with self.tx() as db:
            (count,) = db.execute("SELECT COUNT(*) FROM account").fetchone()
            if count > 0:
                raise Conflict("实例已完成管理员初始化，请直接登录")
            db.execute("INSERT INTO onboarding(actor) VALUES(?)", (name,))
            db.execute(
                """
                INSERT INTO account(name, salt, password_hash, is_admin, roles, created_at, updated_at)
                VALUES (?, ?, ?, 1, '["super_admin"]', ?, ?)
                """,
                (name, salt.hex(), _hash_password(password, salt), stamp, stamp),
            )
        return name

    def set_password(self, name: str, password: str) -> None:
        name = clean_name(name)
        if len(password or "") < 8:
            raise ValueError("密码至少 8 位")
        salt = os.urandom(16)
        stamp = now()
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO account(name, salt, password_hash, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET salt = excluded.salt,
                    password_hash = excluded.password_hash, updated_at = excluded.updated_at
                """,
                (name, salt.hex(), _hash_password(password, salt), stamp, stamp),
            )
            # A new password signs out every existing token for this account.
            db.execute("DELETE FROM account_token WHERE name = ?", (name,))
            self._revoke_pats(db, name)

    def verify(self, name: str, password: str) -> bool:
        with self.tx(write=False) as db:
            row = db.execute("SELECT salt, password_hash FROM account WHERE name = ?", (name,)).fetchone()
        if not row:
            # Spend the same time so a missing account is not distinguishable.
            _hash_password(password or "", b"pulla-missing-ac")
            return False
        expected = row["password_hash"]
        actual = _hash_password(password or "", bytes.fromhex(row["salt"]))
        return hmac.compare_digest(expected, actual)

    def issue(self, name: str) -> str:
        token = secrets.token_urlsafe(32)
        created = datetime.now(UTC)
        with self.tx() as db:
            db.execute(
                "INSERT INTO account_token(digest, name, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_token_digest(token), name, created.isoformat(), (created + timedelta(days=TOKEN_DAYS)).isoformat()),
            )
        return token

    def resolve(self, token: str) -> str | None:
        if not token:
            return None
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT name, expires_at FROM account_token WHERE digest = ?", (_token_digest(token),)
            ).fetchone()
        if not row:
            return None
        if row["expires_at"] < datetime.now(UTC).isoformat():
            return None
        return row["name"]

    def revoke(self, token: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM account_token WHERE digest = ?", (_token_digest(token),))


def request_token(request) -> str:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (request.cookies.get(COOKIE) or "").strip()


def request_actor(request, accounts: AccountStore | None, *, legacy_header: bool = True) -> str:
    """Who is calling: a login token first, then the legacy actor header.

    The legacy header keeps existing local scripts (``X-Pulla-Actor: admin``)
    working. Non-ASCII names may be sent percent-encoded.
    """
    token = request_token(request)
    if token and accounts is not None:
        name = accounts.resolve(token)
        if name:
            return name
    if legacy_header and os.environ.get("PULLA_ALLOW_INSECURE_HEADER_AUTH") == "1" and (accounts is None or not accounts.names()):
        raw = request.headers.get("X-Pulla-Actor") or request.query_params.get("actor") or ""
        return unquote(raw).strip()
    return ""


def bootstrap_admins(accounts: AccountStore, admins, secrets_dir: Path, environ=None) -> Path | None:
    """Give each --admin account a password on first start.

    PULLA_ADMIN_PASSWORD (already set in the process environment) is used if
    present; otherwise a random password is generated. Either way the initial
    password is written only to a 0600 file in the local secrets folder.
    Returns that file's path when it was written.
    """
    env = environ if environ is not None else os.environ
    written = []
    for name in sorted(admins or []):
        if accounts.exists(name):
            continue
        password = env.get("PULLA_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        accounts.set_password(name, password)
        written.append(f"{name}\t{password}")
    if not written:
        return None
    secrets_dir = Path(secrets_dir)
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    path = secrets_dir / "bootstrap-password"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("# Pulla 管理员初始密码。登录后请到「个人设置」改密码，然后删除本文件。\n")
        handle.write("\n".join(written) + "\n")
    return path
