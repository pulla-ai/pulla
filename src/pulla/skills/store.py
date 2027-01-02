"""Enterprise skill versions and account skill inventory."""

from __future__ import annotations

from hashlib import sha256

from pulla import blobs
from pulla.skills.parse import parse_skill
from pulla.persist import table_columns
from pulla.persist import SqliteStore, now, require_name, row_dict
from pulla.work.errors import Conflict, Missing


class SkillNameConflict(Conflict):
    code = "skill_name_exists"


def _migrate_file_payloads(db):
    if not hasattr(db, "raw"):
        return
    db.execute("ALTER TABLE skill_file ADD COLUMN blob_sha text, ADD COLUMN byte_size bigint")
    db.execute("ALTER TABLE skill_file ALTER COLUMN data SET DEFAULT ''::bytea")
    while rows := db.execute("SELECT scope,owner,name,version,path,data FROM skill_file WHERE blob_sha IS NULL LIMIT 16").fetchall():
        for scope, owner, name, version, path, body in rows:
            digest = sha256(body).hexdigest()
            size = blobs.store(db, digest, body)
            db.execute("UPDATE skill_file SET blob_sha=?,byte_size=?,data=? WHERE scope=? AND owner=? AND name=? AND version=? AND path=?",
                       (digest, size, b"", scope, owner, name, version, path))
    db.execute("ALTER TABLE skill_file ALTER COLUMN blob_sha SET NOT NULL, ALTER COLUMN byte_size SET NOT NULL")


def _index_work_kinds(db, name, body):
    db.execute("DELETE FROM current_skill_kind WHERE name=?", (name,))
    for kind in set(parse_skill(body)["work_kinds"]):
        db.execute("INSERT INTO current_skill_kind(name,work_kind) VALUES(?,?)", (name, kind))


def _migrate_work_kinds(db):
    db.execute("CREATE TABLE IF NOT EXISTS current_skill_kind(name TEXT, work_kind TEXT, PRIMARY KEY(name,work_kind))")
    db.execute("CREATE INDEX IF NOT EXISTS idx_skill_kind ON current_skill_kind(work_kind,name)")
    for name, body in db.execute("SELECT m.name,v.body FROM enterprise_skill_meta m JOIN enterprise_skill_version v "
                                 "ON v.name=m.name AND v.version=m.current_version"):
        _index_work_kinds(db, name, body)


class SkillStore(SqliteStore):
    # v2 was already used on PostgreSQL; keep migration numbering stable on upgrade.
    schema_upgrades = (_migrate_file_payloads, _migrate_work_kinds)

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS enterprise_skill_meta (
                    name TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    current_version INTEGER,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    mandatory INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS enterprise_skill_version (
                    name TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    published_by TEXT NOT NULL,
                    PRIMARY KEY(name, version)
                );
                CREATE TABLE IF NOT EXISTS account_skill (
                    actor TEXT NOT NULL,
                    name TEXT NOT NULL,
                    source TEXT NOT NULL,
                    follow_latest INTEGER NOT NULL DEFAULT 0,
                    pin_version INTEGER,
                    body TEXT,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    forked_from TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(actor, name)
                );
                CREATE TABLE IF NOT EXISTS skill_file (
                    scope TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    name TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    path TEXT NOT NULL,
                    data BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(scope, owner, name, version, path)
                );
                CREATE TABLE IF NOT EXISTS skill_submission (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    name TEXT NOT NULL,
                    target_name TEXT NOT NULL,
                    base_version INTEGER,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    review_note TEXT NOT NULL DEFAULT '',
                    reviewed_by TEXT,
                    reviewed_at TEXT,
                    published_version INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skill_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    skill_name TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    version INTEGER,
                    ok INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_skill_usage_name ON skill_usage(skill_name, created_at);
                CREATE INDEX IF NOT EXISTS idx_skill_usage_actor ON skill_usage(actor, skill_name);
                """
            )
            cols = table_columns(db, "enterprise_skill_meta")
            if "mandatory" not in cols:
                db.execute("ALTER TABLE enterprise_skill_meta ADD COLUMN mandatory INTEGER NOT NULL DEFAULT 0")
            usage_cols = table_columns(db, "skill_usage")
            for field, dtype in (("order_id","TEXT"), ("work_kind","TEXT"), ("order_completed","INTEGER DEFAULT 0")):
                if field not in usage_cols:
                    db.execute(f"ALTER TABLE skill_usage ADD COLUMN {field} {dtype}")
            self._ready = True

    def publish(
        self, actor: str, *, name: str, body: str, title: str = "", description: str = "", mandatory: bool | None = None,
        submission_id=None, review_note="", expected_version=None, files=None,
    ) -> dict:
        name = require_name(name, label="技能名")
        stamp = now()
        with self.tx() as db:
            meta = db.execute("SELECT * FROM enterprise_skill_meta WHERE name = ?", (name,)).fetchone()
            version = (meta["current_version"] or 0) + 1 if meta else 1
            if expected_version is not None and expected_version != version - 1:
                raise Conflict("企业版本已更新，请重新核对投稿")
            if submission_id:
                reviewed = db.execute("""UPDATE skill_submission SET status='approved', review_note=?,reviewed_by=?,
                    reviewed_at=?,published_version=?,updated_at=? WHERE id=? AND status='pending' AND target_name=?""",
                    (review_note, actor, stamp, version, stamp, submission_id, name))
                if not reviewed.rowcount:
                    raise Conflict("这条投稿已经处理过")
            mandatory_val = (
                (1 if mandatory else 0)
                if mandatory is not None
                else (int(meta["mandatory"]) if meta and "mandatory" in meta.keys() else 0)
            )
            db.execute(
                """
                INSERT INTO enterprise_skill_version(name, version, title, description, body, published_at, published_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, version, title, description, body, stamp, actor),
            )
            db.execute(
                """
                INSERT INTO enterprise_skill_meta(name, status, current_version, title, description, mandatory, updated_at)
                VALUES (?, 'published', ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    status='published', current_version=excluded.current_version,
                    title=excluded.title, description=excluded.description,
                    mandatory=excluded.mandatory, updated_at=excluded.updated_at
                """,
                (name, version, title, description, mandatory_val, stamp),
            )
            _index_work_kinds(db, name, body)
            for path, data in (files or {}).items():
                self._write_file(db, "enterprise", "", name, version, path, data, stamp)
        return self.enterprise_version(name, version)

    def record_usage(
        self,
        actor: str,
        *,
        skill_name: str,
        session_id: str = "",
        source: str = "",
        version: int | None = None,
        ok: bool = True,
        order_id=None, work_kind=None, order_completed=False,
    ) -> None:
        stamp = now()
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO skill_usage(actor, session_id, skill_name, source, version, ok, created_at, order_id, work_kind, order_completed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (actor, session_id or "", skill_name, source or "", version, 1 if ok else 0, stamp, order_id, work_kind, int(order_completed)),
            )

    def reconcile_usage(self, work):
        """Older usage rows only recorded goal_met. Recheck those orders once."""
        from pulla.work.outcome import skill_completion
        marker = "pulla.skills.outcome"
        with self.tx(False) as db:
            if db.execute("SELECT 1 FROM schema_migrations WHERE module=? AND version=1", (marker,)).fetchone():
                return
            orders = db.execute("""SELECT DISTINCT actor,work_kind,order_id FROM skill_usage
                                   WHERE order_completed=1 AND source='enterprise' AND order_id IS NOT NULL""").fetchall()
        updates = []
        for actor, kind, oid in orders:
            try:
                completed = skill_completion(work.store(kind).read_view(actor, oid))
            except (Missing, PermissionError, ValueError):
                completed = 0
            if completed != 1:
                updates.append((completed, kind, oid))
        with self.tx() as db:
            for params in updates:
                db.execute("""UPDATE skill_usage SET order_completed=?
                              WHERE work_kind=? AND order_id=? AND order_completed=1""", params)
            db.execute("INSERT INTO schema_migrations VALUES(?,1,?) ON CONFLICT DO NOTHING", (marker, now()))

    def set_order_completed(self, kind, oid, completed):
        with self.tx() as db:
            db.execute("UPDATE skill_usage SET order_completed=? WHERE work_kind=? AND order_id=? AND order_completed != ?",
                       (int(completed), kind, oid, int(completed)))

    def ranked_for(self, kind):
        with self.tx(False) as db:
            rows = db.execute("SELECT skill_name, count(DISTINCT order_id) FROM skill_usage WHERE work_kind=? "
                              "AND ok=1 AND order_completed=1 AND source='enterprise' GROUP BY skill_name "
                              "ORDER BY 2 DESC,1", (kind,))
            return [row[0] for row in rows]

    def usage_summary(self, *, actor: str | None = None, by_source=False) -> dict:
        # Enterprise counters must not include a namesake personal skill or a workspace draft.
        fields = "skill_name,source" if by_source else "skill_name"
        predicate = "actor=?" if actor is not None else "source='enterprise'"
        with self.tx(False) as db:
            rows = db.execute(
                f"""
                SELECT {fields}, COUNT(*) AS loads,
                       COUNT(DISTINCT CASE WHEN order_completed=1 AND ok=1 AND source='enterprise' THEN order_id END) AS completed,
                       SUM(CASE WHEN ok = 1 THEN 1 ELSE 0 END) AS ok_count,
                       SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS fail_count,
                       COUNT(DISTINCT actor) AS unique_actors,
                       MAX(created_at) AS last_used_at
                FROM skill_usage WHERE {predicate} GROUP BY {fields}
                """,
                (actor,) if actor is not None else (),
            ).fetchall()
        out = {}
        for row in rows:
            loads = int(row["loads"] or 0)
            key = (row["skill_name"], row["source"]) if by_source else row["skill_name"]
            out[key] = {
                "name": row["skill_name"],
                "usage_count": loads, "completed_orders": row["completed"],
                "loads": loads,
                "ok_count": int(row["ok_count"] or 0),
                "fail_count": int(row["fail_count"] or 0),
                "unique_actors": int(row["unique_actors"] or 0),
                "last_used_at": row["last_used_at"],
            }
        return out

    def set_mandatory(self, name: str, mandatory: bool) -> dict:
        name = require_name(name, label="技能名")
        with self.tx() as db:
            cur = db.execute(
                "UPDATE enterprise_skill_meta SET mandatory = ?, updated_at = ? WHERE name = ?",
                (1 if mandatory else 0, now(), name),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个企业技能")
        return self.enterprise_meta(name)

    def set_status(self, name: str, status: str) -> dict:
        name = require_name(name, label="技能名")
        if status not in {"published", "disabled"}:
            raise ValueError("状态只能是 published 或 disabled")
        with self.tx() as db:
            cur = db.execute(
                "UPDATE enterprise_skill_meta SET status = ?, updated_at = ? WHERE name = ?",
                (status, now(), name),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个企业技能")
        return self.enterprise_meta(name)

    def enterprise_meta(self, name: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute("SELECT * FROM enterprise_skill_meta WHERE name = ?", (name,)).fetchone()
            if not row:
                raise Missing("没有这个企业技能")
            item = row_dict(row)
            item["mandatory"] = bool(item.get("mandatory"))
            return item

    def enterprise_version(self, name: str, version: int) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM enterprise_skill_version WHERE name = ? AND version = ?",
                (name, version),
            ).fetchone()
            if not row:
                raise Missing("没有这个企业技能版本")
            item = row_dict(row)
            meta = db.execute("SELECT status, current_version, mandatory FROM enterprise_skill_meta WHERE name = ?", (name,)).fetchone()
        item["status"] = meta["status"] if meta else "published"
        item["is_current"] = bool(meta and meta["current_version"] == version)
        item["mandatory"] = bool(meta and meta["mandatory"])
        return item

    def pool_snapshot(self, actor, *, name=None, bodies=True, counts=False):
        """Read only the account's versions plus mandatory skills, never all historical bodies."""
        account_body = 'a.body' if bodies else 'NULL AS body'
        version_body = 'v.body' if bodies else 'NULL AS body'
        personal_count = enterprise_count = ''
        if counts:
            personal_count = ", (SELECT count(*) FROM skill_file f WHERE f.scope='account' AND f.owner=a.actor AND f.name=a.name AND f.version=0) AS file_count"
            enterprise_count = ", (SELECT count(*) FROM skill_file f WHERE f.scope='enterprise' AND f.owner='' AND f.name=v.name AND f.version=v.version) AS file_count"
        args = (actor,) if name is None else (actor, name)
        with self.tx(False) as db:
            account = db.execute(
                f"SELECT a.actor,a.name,a.source,a.follow_latest,a.pin_version,{account_body},a.title,a.description,"
                f"a.enabled,a.forked_from,a.created_at,a.updated_at{personal_count} FROM account_skill a WHERE a.actor=? "
                + ("AND a.name=? " if name is not None else "") + "ORDER BY a.updated_at DESC,a.name", args,
            ).fetchall()
            versions = db.execute(
                f"SELECT m.name,m.current_version,m.mandatory,m.status,v.version,v.title,v.description,{version_body}"
                f"{enterprise_count} FROM enterprise_skill_meta m "
                "LEFT JOIN account_skill a ON a.actor=? AND a.name=m.name "
                "LEFT JOIN enterprise_skill_version v ON v.name=m.name AND v.version=CASE "
                "WHEN (m.mandatory=1 AND m.status='published') OR a.follow_latest=1 THEN m.current_version ELSE a.pin_version END "
                "WHERE ((m.status='published' AND m.mandatory=1) OR a.source='enterprise') "
                + ("AND m.name=? " if name is not None else "") + "ORDER BY m.updated_at DESC,m.name", args,
            ).fetchall()
        return ({r['name']: _account(r) for r in account}, {r['name']: dict(r) for r in versions})

    def work_versions(self, kind, requested, *, bodies=True):
        """Only hydrate versions referenced by the template or indexed front matter."""
        with self.tx(False) as db:
            linked = [row[0] for row in db.execute(
                "SELECT k.name FROM current_skill_kind k JOIN enterprise_skill_meta m ON k.name=m.name "
                "WHERE k.work_kind=? AND m.status='published' ORDER BY m.mandatory DESC,m.updated_at DESC,m.name", (kind,)
            )]
            names = list(dict.fromkeys([*requested, *linked]))
            result = []
            for i in range(0, len(names), 500):
                batch = names[i:i + 500]
                fields = 'v.*' if bodies else 'v.name,v.version,v.title,v.description'
                rows = db.execute(
                    f"SELECT {fields},m.mandatory,m.status FROM enterprise_skill_meta m JOIN enterprise_skill_version v "
                    "ON v.name=m.name AND v.version=m.current_version WHERE m.status='published' "
                    f"AND m.name IN ({','.join('?' for _ in batch)})", batch,
                )
                result.extend({**dict(r), 'mandatory': bool(r['mandatory']), 'is_current': True} for r in rows)
        return linked, result

    def list_enterprise(self, *, include_disabled=False) -> list[dict]:
        sql = "SELECT * FROM enterprise_skill_meta"
        if not include_disabled:
            sql += " WHERE status = 'published'"
        sql += " ORDER BY mandatory DESC, updated_at DESC"
        with self.tx(write=False) as db:
            rows = db.execute(sql).fetchall()
        out = []
        for r in rows:
            item = row_dict(r)
            item["mandatory"] = bool(item.get("mandatory"))
            out.append(item)
        return out

    def versions(self, name: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT name, version, title, description, published_at, published_by FROM enterprise_skill_version WHERE name = ? ORDER BY version DESC",
                (name,),
            ).fetchall()
        return [row_dict(r) for r in rows]

    def put_account(self, actor: str, record: dict, *, create_only=False, protect_personal=False, files=None) -> dict:
        stamp = now()
        record = dict(record)
        record.setdefault("created_at", stamp)
        record["updated_at"] = stamp
        record["actor"] = actor
        record["name"] = require_name(record["name"], label="技能名")
        with self.tx() as db:
            # Decide conflicts in the write itself, including concurrent creates.
            saved = db.execute(
                """
                INSERT INTO account_skill(
                    actor, name, source, follow_latest, pin_version, body, title, description,
                    enabled, forked_from, created_at, updated_at
                ) VALUES (
                    :actor, :name, :source, :follow_latest, :pin_version, :body, :title, :description,
                    :enabled, :forked_from, :created_at, :updated_at
                )
                ON CONFLICT(actor, name) DO UPDATE SET
                    source=excluded.source, follow_latest=excluded.follow_latest,
                    pin_version=excluded.pin_version, body=excluded.body,
                    title=excluded.title, description=excluded.description,
                    enabled=excluded.enabled, forked_from=excluded.forked_from,
                    updated_at=excluded.updated_at
                WHERE :create_only = 0 AND (:protect_personal = 0 OR account_skill.source <> 'personal')
                """,
                {
                    "create_only": int(create_only),
                    "protect_personal": int(protect_personal),
                    "follow_latest": 1 if record.get("follow_latest") else 0,
                    "pin_version": record.get("pin_version"),
                    "body": record.get("body"),
                    "title": record.get("title") or "",
                    "description": record.get("description") or "",
                    "enabled": 1 if record.get("enabled", True) else 0,
                    "forked_from": record.get("forked_from"),
                    "source": record["source"],
                    "actor": actor,
                    "name": record["name"],
                    "created_at": record["created_at"],
                    "updated_at": record["updated_at"],
                },
            )
            if not saved.rowcount:
                if create_only:
                    raise SkillNameConflict(f"已有同名技能「{record['name']}」，请换个名称或编辑已有技能")
                raise Conflict(f"你已有同名个人技能「{record['name']}」，直接替换会覆盖个人原稿。请先改名保留个人版，或显式确认替换")
            if files is not None:
                self._replace_files(db, "account", actor, record["name"], files, 0)
        return self.get_account(actor, record["name"])

    def get_account(self, actor: str, name: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM account_skill WHERE actor = ? AND name = ?",
                (actor, name),
            ).fetchone()
        if not row:
            raise Missing("账号下没有这个技能")
        return _account(row)

    def list_account(self, actor: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT * FROM account_skill WHERE actor = ? ORDER BY updated_at DESC",
                (actor,),
            ).fetchall()
        return [_account(r) for r in rows]

    def delete_account(self, actor: str, name: str):
        with self.tx() as db:
            cur = db.execute("DELETE FROM account_skill WHERE actor = ? AND name = ?", (actor, name))
            if cur.rowcount == 0:
                raise Missing("账号下没有这个技能")

    # ---- helper files of folder skills (scope: account / enterprise / submission) ----

    def replace_files(self, scope: str, owner: str, name: str, files: dict, version: int = 0):
        with self.tx() as db:
            self._replace_files(db, scope, owner, name, files, version)

    def _replace_files(self, db, scope, owner, name, files, version):
        db.execute(
            "DELETE FROM skill_file WHERE scope = ? AND owner = ? AND name = ? AND version = ?",
            (scope, owner, name, version),
        )
        stamp = now()
        for path, data in (files or {}).items():
            self._write_file(db, scope, owner, name, version, path, data, stamp)

    def put_file(self, scope: str, owner: str, name: str, path: str, data: bytes, version: int = 0):
        with self.tx() as db:
            self._write_file(db, scope, owner, name, version, path, data, now())

    @staticmethod
    def _write_file(db, scope, owner, name, version, path, data, stamp):
        if hasattr(db, "raw"):
            digest = sha256(data).hexdigest()
            size = blobs.store(db, digest, data)
            db.execute(
                "INSERT INTO skill_file(scope,owner,name,version,path,updated_at,blob_sha,byte_size) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(scope,owner,name,version,path) DO UPDATE SET "
                "blob_sha=excluded.blob_sha,byte_size=excluded.byte_size,updated_at=excluded.updated_at",
                (scope, owner, name, version, path, stamp, digest, size),
            )
        else:
            db.execute(
                "INSERT INTO skill_file(scope,owner,name,version,path,updated_at,data) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(scope,owner,name,version,path) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
                (scope, owner, name, version, path, stamp, bytes(data)),
            )

    def delete_file(self, scope: str, owner: str, name: str, path: str, version: int = 0):
        with self.tx() as db:
            cur = db.execute(
                "DELETE FROM skill_file WHERE scope = ? AND owner = ? AND name = ? AND version = ? AND path = ?",
                (scope, owner, name, version, path),
            )
            if cur.rowcount == 0:
                raise Missing("技能里没有这个文件")

    def files(self, scope: str, owner: str, name: str, version: int = 0, *, path=None) -> dict[str, bytes]:
        with self.tx(write=False) as db:
            field = "blob_sha" if hasattr(db, "raw") else "data"
            args = (scope, owner, name, version)
            rows = db.execute(
                f"SELECT path, {field} FROM skill_file WHERE scope = ? AND owner = ? AND name = ? AND version = ? "
                + ("ORDER BY path" if path is None else "AND path=?"),
                args if path is None else (*args, path),
            ).fetchall()
            if field == "blob_sha":
                return {path: blobs.path_for(db, digest).read_bytes() for path, digest in rows}
            return {path: bytes(body) for path, body in rows}

    def file_index(self, scope: str, owner: str, name: str, version: int = 0) -> list[dict]:
        with self.tx(write=False) as db:
            size = "byte_size" if hasattr(db, "raw") else "length(data)"
            rows = db.execute(
                f"SELECT path, {size} AS size, updated_at FROM skill_file WHERE scope = ? AND owner = ? AND name = ? AND version = ? ORDER BY path",
                (scope, owner, name, version),
            ).fetchall()
        return [row_dict(r) for r in rows]

    # ---- personal revisions submitted back to the enterprise pool ----

    def add_submission(self, record: dict) -> dict:
        stamp = now()
        record = {**record, "created_at": stamp, "updated_at": stamp}
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO skill_submission(id, actor, name, target_name, base_version, title, description, body, note,
                    status, review_note, reviewed_by, reviewed_at, published_version, created_at, updated_at)
                VALUES (:id, :actor, :name, :target_name, :base_version, :title, :description, :body, :note,
                    'pending', '', NULL, NULL, NULL, :created_at, :updated_at)
                """,
                record,
            )
        return self.submission(record["id"])

    def submission(self, submission_id: str) -> dict:
        with self.tx(write=False) as db:
            row = db.execute("SELECT * FROM skill_submission WHERE id = ?", (submission_id,)).fetchone()
        if not row:
            raise Missing("没有这条提交")
        return row_dict(row)

    def list_submissions(self, *, actor: str | None = None, status: str | None = None) -> list[dict]:
        sql = "SELECT id, actor, name, target_name, base_version, title, description, note, status, review_note, reviewed_by, reviewed_at, published_version, created_at, updated_at FROM skill_submission WHERE 1=1"
        args: list = []
        if actor:
            sql += " AND actor = ?"
            args.append(actor)
        if status:
            sql += " AND status = ?"
            args.append(status)
        sql += " ORDER BY created_at DESC"
        with self.tx(write=False) as db:
            rows = db.execute(sql, args).fetchall()
        return [row_dict(r) for r in rows]

    def review_submission(self, submission_id: str, *, status: str, reviewer: str, note: str = "", version: int | None = None) -> dict:
        stamp = now()
        with self.tx() as db:
            cur = db.execute(
                """
                UPDATE skill_submission SET status = ?, review_note = ?, reviewed_by = ?, reviewed_at = ?,
                    published_version = ?, updated_at = ? WHERE id = ? AND status = 'pending'
                """,
                (status, note, reviewer, stamp, version, stamp, submission_id),
            )
            if cur.rowcount == 0:
                raise Conflict("这条提交已经处理过或不存在")
        return self.submission(submission_id)


def _account(row) -> dict:
    item = row_dict(row)
    item["follow_latest"] = bool(item.get("follow_latest"))
    item["enabled"] = bool(item.get("enabled"))
    return item


# re-export for type checkers
Conflict, Missing
