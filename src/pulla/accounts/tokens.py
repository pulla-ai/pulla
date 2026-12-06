"""Personal MCP credentials and short-lived grants for individual interactive cards."""

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pulla.persist import now, table_columns
from pulla.work.errors import Missing

PREFIX = "pulla_pat_"
PUBLIC = (
    "id, label, prefix, allow_admin, expires_at, last_used_at, last_client, created_at"
)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def migrate_tokens(db):
    db.execute("""CREATE TABLE IF NOT EXISTS personal_access_token (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES account(name) ON DELETE CASCADE,
        label TEXT NOT NULL, prefix TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
        allow_admin INTEGER NOT NULL DEFAULT 0, expires_at TEXT, last_used_at TEXT,
        last_client TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, revoked_at TEXT)""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_pat_actor ON personal_access_token(actor)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS mcp_card_grant (
        id TEXT PRIMARY KEY, token_id TEXT NOT NULL REFERENCES personal_access_token(id) ON DELETE CASCADE,
        key_digest TEXT NOT NULL, target TEXT NOT NULL, approved_at TEXT, expires_at TEXT NOT NULL,
        UNIQUE(token_id, key_digest, target))""")


def migrate_token_configs(db):
    columns = table_columns(db, "personal_access_token")
    if "sealed_token" not in columns:
        db.execute("ALTER TABLE personal_access_token ADD COLUMN sealed_token TEXT")
    if "config_digest" not in columns:
        db.execute("ALTER TABLE personal_access_token ADD COLUMN config_digest TEXT")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_pat_config_digest
        ON personal_access_token(config_digest) WHERE config_digest IS NOT NULL""")


def public_token(row):
    return {**dict(row), "allow_admin": bool(row["allow_admin"])}


class PersonalTokens:
    def create_pat(self, actor, label="", expires_days=90, allow_admin=False):
        if not isinstance(label, str) or len(label) > 120:
            raise ValueError("备注最多 120 个字")
        if expires_days is not None and (
            type(expires_days) is not int or not 1 <= expires_days <= 3650
        ):
            raise ValueError("请填写有效天数或选择长期有效")
        if type(allow_admin) is not bool:
            raise ValueError("管理权限开关无效")
        token = PREFIX + secrets.token_urlsafe(32)
        stamp = datetime.now(UTC)
        tid = uuid4().hex
        expires = (
            (stamp + timedelta(days=expires_days)).isoformat() if expires_days else None
        )
        with self.tx() as db:
            account = db.execute(
                "SELECT * FROM account WHERE name=?", (actor,)
            ).fetchone()
            if not account:
                raise Missing("账号不存在")
            if allow_admin and not self.effective_roles(account, actor):
                from pulla.templates.access import Forbidden

                raise Forbidden("当前账号没有管理权限")
            db.execute(
                """INSERT INTO personal_access_token
                (id,actor,label,prefix,digest,allow_admin,expires_at,created_at,sealed_token)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    tid,
                    actor,
                    label.strip(),
                    token[:14],
                    digest(token),
                    int(allow_admin),
                    expires,
                    stamp.isoformat(),
                    self.secrets.encrypt_text(token),
                ),
            )
            row = db.execute(
                f"SELECT {PUBLIC} FROM personal_access_token WHERE id=?", (tid,)
            ).fetchone()
        return {**public_token(row), "token": token}

    def pat_config(self, actor, tid):
        with self.tx() as db:
            row = db.execute(
                """SELECT sealed_token FROM personal_access_token
                WHERE id=? AND actor=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?)""",
                (tid, actor, now()),
            ).fetchone()
            if not row:
                raise Missing("这份接入凭证不存在或已失效")
            if row["sealed_token"] is not None:
                token = self.secrets.decrypt_text(row["sealed_token"])
            else:
                # Older clients still authenticate with the original digest. Give the owner
                # one repeatable setup value on the same row, sharing scope, expiry and revocation.
                token = PREFIX + secrets.token_urlsafe(32)
                db.execute(
                    "UPDATE personal_access_token SET sealed_token=?,config_digest=?,prefix=? WHERE id=?",
                    (self.secrets.encrypt_text(token), digest(token), token[:14], tid),
                )
        return {"id": tid, "token": token, "prefix": token[:14]}

    def list_pats(self, actor):
        with self.tx(False) as db:
            return [
                public_token(row)
                for row in db.execute(
                    f"SELECT {PUBLIC} FROM personal_access_token WHERE actor=? AND revoked_at IS NULL ORDER BY created_at DESC",
                    (actor,),
                )
            ]

    @staticmethod
    def _revoke_pats(db, actor, tid=None):
        sql = """UPDATE personal_access_token SET revoked_at=?,sealed_token=NULL,config_digest=NULL
                 WHERE actor=? AND revoked_at IS NULL"""
        args = [now(), actor]
        if tid is not None:
            sql += " AND id=?"
            args.append(tid)
        return db.execute(sql, args).rowcount

    def revoke_pats(self, actor, tid=None):
        with self.tx() as db:
            return self._revoke_pats(db, actor, tid)

    def resolve_pat(self, token, client=""):
        if not re.fullmatch(r"pulla_pat_[a-zA-Z0-9_-]{43}", token):
            return None
        stamp = datetime.now(UTC)
        hashed = digest(token)
        with self.tx(False) as db:
            row = db.execute(
                """SELECT id,actor,allow_admin,last_used_at,last_client FROM personal_access_token
                WHERE (digest=? OR config_digest=?) AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?)""",
                (hashed, hashed, stamp.isoformat()),
            ).fetchone()
        if not row:
            return None
        client = " ".join(client.split())[:80]
        cutoff = (stamp - timedelta(seconds=60)).isoformat()
        if (
            not row["last_used_at"]
            or row["last_used_at"] < cutoff
            or (client and row["last_client"] != client)
        ):
            with self.tx() as db:
                db.execute(
                    """UPDATE personal_access_token SET last_used_at=?,
                    last_client=CASE WHEN ?='' THEN last_client ELSE ? END WHERE id=? AND revoked_at IS NULL
                    AND (last_used_at IS NULL OR last_used_at<? OR (?<>'' AND last_client<>?))""",
                    (
                        stamp.isoformat(),
                        client,
                        client,
                        row["id"],
                        cutoff,
                        client,
                        client,
                    ),
                )
        return dict(row)

    def card_grant(self, token_id, key, target):
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
            from pulla.templates.access import Forbidden

            raise Forbidden("请本人在交互卡或 Pulla 网页中核对后操作")
        with self.tx() as db:
            stamp = datetime.now(UTC)
            db.execute(
                "DELETE FROM mcp_card_grant WHERE expires_at<=?", (stamp.isoformat(),)
            )
            args = (token_id, digest(key), target)
            row = db.execute(
                "SELECT id,approved_at FROM mcp_card_grant WHERE token_id=? AND key_digest=? AND target=?",
                args,
            ).fetchone()
            if row:
                return dict(row)
            gid = uuid4().hex
            db.execute(
                "INSERT INTO mcp_card_grant(id,token_id,key_digest,target,expires_at) VALUES(?,?,?,?,?)",
                (gid, *args, (stamp + timedelta(minutes=15)).isoformat()),
            )
            return {"id": gid, "approved_at": None}

    def inspect_card(self, actor, gid, *, approve=False):
        with self.tx(write=approve) as db:
            row = db.execute(
                """SELECT g.target,g.expires_at,g.approved_at,p.label,p.last_client
                FROM mcp_card_grant g JOIN personal_access_token p ON p.id=g.token_id
                WHERE g.id=? AND p.actor=? AND p.revoked_at IS NULL AND g.expires_at>?
                AND (p.expires_at IS NULL OR p.expires_at>?)""",
                (gid, actor, now(), now()),
            ).fetchone()
            if not row:
                raise Missing("此卡片授权已失效或属于其他账号")
            if approve:
                db.execute(
                    "UPDATE mcp_card_grant SET approved_at=? WHERE id=?", (now(), gid)
                )
            return {**dict(row), "approved": approve or bool(row["approved_at"])}
