"""SQLite store for template conversations, drafts, published versions and materials."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pulla import blobs
from pulla.persist import table_columns
from pulla.persist import DatabaseStore
from pulla.work.errors import Conflict, Missing
from pulla.work.hashing import pack

MAX_MATERIAL = 2 * 1024**2
TEXT_SUFFIXES = {
    ".txt", ".py", ".sh", ".sql", ".jsonl", ".js", ".ts",
    ".md",
    ".csv",
    ".tsv",
    ".json",
    ".yaml",
    ".yml",
    ".log",
    ".xml",
    ".html",
    ".htm",
    ".rst",
    ".ini",
    ".cfg",
    ".conf",
}


def now():
    return datetime.now(UTC).isoformat()


def add_personal_credential_fields(db):
    if "personal_credential_fields" not in table_columns(db, "enterprise_connector"):
        db.execute("ALTER TABLE enterprise_connector ADD COLUMN personal_credential_fields TEXT NOT NULL DEFAULT '[]'")


def add_connector_runtime_options(db):
    columns = table_columns(db, "enterprise_connector")
    for name, field in (("allow_insecure_http", "INTEGER NOT NULL DEFAULT 0"),
                        ("skip_tls_verify", "INTEGER NOT NULL DEFAULT 0"),
                        ("common_source", "TEXT NOT NULL DEFAULT ''")):
        if name not in columns:
            db.execute(f"ALTER TABLE enterprise_connector ADD COLUMN {name} {field}")


def add_trial_diagnostics(db):
    if "http_status" not in table_columns(db, "sealed_library"):
        db.execute("ALTER TABLE sealed_library ADD COLUMN http_status INTEGER")
    # A failed step trial supersedes an earlier shared verification only for this binding.
    db.execute("""CREATE TABLE IF NOT EXISTS handler_trial_failure(
                  template_id TEXT, name TEXT, digest TEXT, failed_at TEXT NOT NULL,
                  PRIMARY KEY(template_id,name,digest))""")


def add_latest_trial(db):
    db.execute("""CREATE TABLE IF NOT EXISTS latest_trial(
        actor TEXT, resource_id TEXT, name TEXT, body TEXT NOT NULL,
        PRIMARY KEY(actor,resource_id,name))""")


class TemplateStore(DatabaseStore):
    schema_upgrades = (add_personal_credential_fields, add_connector_runtime_options, add_trial_diagnostics, add_latest_trial)

    def record_trial(self, actor, resource_id, name, record):
        record = {**record, "name": name, "environment": "test", "tested_at": now()}
        with self.tx() as db:
            db.execute("""INSERT INTO latest_trial VALUES(?,?,?,?) ON CONFLICT(actor,resource_id,name)
                          DO UPDATE SET body=excluded.body""", (actor, resource_id, name, pack(record)))

    def last_trial(self, actor, resource_id, name):
        with self.tx(False) as db:
            row = db.execute("SELECT body FROM latest_trial WHERE actor=? AND resource_id=? AND name=?",
                             (actor, resource_id, name)).fetchone()
            if not row:
                raise Missing("当前账号还没有这项试跑记录")
            return json.loads(row[0])

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS template (
                    id TEXT PRIMARY KEY,
                    kind TEXT,
                    title TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    current_version INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    created_by TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS template_kind ON template(kind);
                CREATE TABLE IF NOT EXISTS template_draft (
                    template_id TEXT NOT NULL,
                    draft_no INTEGER NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    PRIMARY KEY(template_id, draft_no)
                );
                CREATE TABLE IF NOT EXISTS template_version (
                    kind TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    template_id TEXT NOT NULL,
                    body TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    published_by TEXT NOT NULL,
                    PRIMARY KEY(kind, version)
                );
                CREATE TABLE IF NOT EXISTS draft_cursor(template_id TEXT PRIMARY KEY, undo TEXT, redo TEXT);
                CREATE TABLE IF NOT EXISTS handler_test(template_id TEXT, name TEXT, digest TEXT, receipt TEXT,
                    PRIMARY KEY(template_id,name,digest));
                CREATE TABLE IF NOT EXISTS material (
                    sha TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    bytes BLOB NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    uploaded_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS template_material (
                    template_id TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    PRIMARY KEY(template_id, sha)
                );
                CREATE TABLE IF NOT EXISTS conversation (
                    id TEXT PRIMARY KEY,
                    template_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_turn (
                    conversation_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(conversation_id, seq)
                );
                CREATE TABLE IF NOT EXISTS enterprise_connector (
                    id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                    description TEXT NOT NULL, base_url_test TEXT NOT NULL, base_url_prod TEXT NOT NULL,
                    allowed_hosts TEXT NOT NULL, credential_slot TEXT NOT NULL, credential_fields TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, created_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sealed_library (
                    name TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    driver TEXT NOT NULL,
                    spec TEXT NOT NULL,
                    source_template_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    created_by TEXT NOT NULL
                );
                """
            )
            if "source_path" not in table_columns(db, "template_material"):
                db.execute("ALTER TABLE template_material ADD COLUMN source_path TEXT")
            if "editor" not in table_columns(db, "template_draft"):
                db.execute("ALTER TABLE template_draft ADD COLUMN editor TEXT DEFAULT 'human'")
            columns = table_columns(db, "sealed_library")
            for col, default in (("connector_id", ""), ("param_schema", "[]"), ("default_output_file", ""), ("verified_at", ""), ("verified_snapshot", "")):
                if col not in columns:
                    db.execute(f"ALTER TABLE sealed_library ADD COLUMN {col} TEXT NOT NULL DEFAULT '{default}'")
            db.execute("CREATE INDEX IF NOT EXISTS sealed_library_connector ON sealed_library(connector_id)")
            self._ready = True


    def create_template(self, db, actor: str, title: str = "") -> dict:
        template_id = str(uuid4())
        timestamp = now()
        db.execute(
            "INSERT INTO template VALUES(?,?,?,?,?,?,?,?,?)",
            (template_id, None, title or "", "draft", None, timestamp, timestamp, None, actor),
        )
        conversation_id = str(uuid4())
        db.execute(
            "INSERT INTO conversation VALUES(?,?,?,?)",
            (conversation_id, template_id, timestamp, actor),
        )
        db.execute(
            "INSERT INTO template_draft(template_id,draft_no,body,created_at,created_by) VALUES(?,?,?,?,?)",
            (template_id, 1, pack({"kind": "", "title": title or "", "slots": [], "routes": [], "goals": {}, "sources": {}}), timestamp, actor),
        )
        return self._load(db, template_id)

    def _load(self, db, template_id: str) -> dict:
        row = db.execute("SELECT * FROM template WHERE id=?", (template_id,)).fetchone()
        if not row:
            raise Missing("没有这份工单模板")
        return dict(row)

    def get(self, db, template_id: str) -> dict:
        return self._load(db, template_id)

    def list(self, db, *, include_archived: bool = False) -> list[dict]:
        if include_archived:
            rows = db.execute("SELECT * FROM template ORDER BY updated_at DESC").fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM template WHERE status != 'archived' ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def current_draft_no(self, db, template_id: str) -> int:
        row = db.execute(
            "SELECT MAX(draft_no) FROM template_draft WHERE template_id=?",
            (template_id,),
        ).fetchone()
        if not row or row[0] is None:
            raise Missing("没有这份模板的草稿")
        return int(row[0])

    def current_draft(self, db, template_id: str) -> dict:
        no = self.current_draft_no(db, template_id)
        return self.draft_at(db, template_id, no)

    def draft_at(self, db, template_id: str, draft_no: int) -> dict:
        row = db.execute(
            "SELECT * FROM template_draft WHERE template_id=? AND draft_no=?",
            (template_id, draft_no),
        ).fetchone()
        if not row:
            raise Missing("没有这一版草稿")
        item = dict(row)
        item["body"] = json.loads(item["body"])
        return item

    def list_drafts(self, db, template_id: str) -> list[dict]:
        rows = db.execute(
            "SELECT template_id, draft_no, created_at, created_by FROM template_draft "
            "WHERE template_id=? ORDER BY draft_no DESC",
            (template_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def save_draft(self, db, template_id: str, actor: str, body: dict, *, track=True, editor="human") -> dict:
        self._load(db, template_id)
        current = self.current_draft(db, template_id)
        published = db.execute("SELECT kind FROM template_version WHERE template_id=? LIMIT 1", (template_id,)).fetchone()
        if published and published[0] != body.get("kind"):
            raise Conflict("已发布模板的标识不可更改")
        if current["body"] == body:
            return current
        if track:
            undo, _ = self.cursor(db, template_id)
            self.save_cursor(db, template_id, [*undo, current["draft_no"]], [])
        nxt = current["draft_no"] + 1
        timestamp = now()
        db.execute(
            "INSERT INTO template_draft(template_id,draft_no,body,created_at,created_by) VALUES(?,?,?,?,?)",
            (template_id, nxt, pack(body), timestamp, actor),
        )
        db.execute("UPDATE template_draft SET editor=? WHERE template_id=? AND draft_no=?",(editor, template_id, nxt))
        title = (body.get("title") or "").strip() or self._load(db, template_id)["title"]
        kind = (body.get("kind") or "").strip() or None
        db.execute(
            "UPDATE template SET title=?, kind=?, updated_at=? WHERE id=?",
            (title, kind, timestamp, template_id),
        )
        return self.draft_at(db, template_id, nxt)

    def cursor(self, db, tid):
        row = db.execute("SELECT undo,redo FROM draft_cursor WHERE template_id=?", (tid,)).fetchone()
        return (json.loads(row[0]),json.loads(row[1])) if row else ([],[])

    def save_cursor(self, db, tid, undo, redo):
        db.execute("INSERT INTO draft_cursor(template_id,undo,redo) VALUES(?,?,?) ON CONFLICT(template_id) DO UPDATE SET undo=excluded.undo,redo=excluded.redo", (tid,json.dumps(undo),json.dumps(redo)))

    def rewind(self, db, tid, actor, revision, *, reverse=False):
        current = self.current_draft_no(db,tid)
        if current != revision:
            raise Conflict("草稿已更新，请重新载入")
        undo, redo = self.cursor(db,tid)
        source, destination = (redo,undo) if reverse else (undo,redo)
        if not source:
            raise Conflict("没有可恢复的草稿修订")
        target = self.draft_at(db,tid,source.pop())
        self.save_draft(db,tid,actor,target["body"],track=False)
        destination.append(current)
        self.save_cursor(db,tid,undo,redo)

    def conversation(self, db, template_id: str) -> dict:
        row = db.execute(
            "SELECT * FROM conversation WHERE template_id=? ORDER BY created_at DESC LIMIT 1",
            (template_id,),
        ).fetchone()
        if not row:
            raise Missing("没有这场模板对话")
        return dict(row)

    def start_conversation(self, db, template_id: str, actor: str) -> dict:
        self._load(db, template_id)
        conversation_id = str(uuid4())
        db.execute(
            "INSERT INTO conversation VALUES(?,?,?,?)",
            (conversation_id, template_id, now(), actor),
        )
        return self.conversation(db, template_id)

    def turns(self, db, conversation_id: str) -> list[dict]:
        rows = db.execute(
            "SELECT * FROM conversation_turn WHERE conversation_id=? ORDER BY seq",
            (conversation_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["body"] = json.loads(item["body"])
            result.append(item)
        return result

    def add_turn(self, db, conversation_id: str, role: str, body: dict) -> dict:
        row = db.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM conversation_turn WHERE conversation_id=?",
            (conversation_id,),
        ).fetchone()
        seq = int(row[0]) + 1
        timestamp = now()
        db.execute(
            "INSERT INTO conversation_turn VALUES(?,?,?,?,?)",
            (conversation_id, seq, role, pack(body), timestamp),
        )
        return {"conversation_id": conversation_id, "seq": seq, "role": role, "body": body, "created_at": timestamp}

    def put_material(self, db, template_id: str, actor: str, filename: str, body: bytes, media_type: str = "") -> dict:
        self._load(db, template_id)
        text, media_type = _require_text_material(filename, body, media_type)
        sha = hashlib.sha256(body).hexdigest()
        timestamp = now()
        db.execute(
            "INSERT INTO material VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (sha, Path(filename).name, media_type, blobs.store(db, sha, body) if hasattr(db, "raw") else body, timestamp, actor),
        )
        db.execute(
            "INSERT INTO template_material(template_id,sha,source_path) VALUES(?,?,?) ON CONFLICT(template_id,sha) DO UPDATE SET source_path=excluded.source_path",
            (template_id, sha, filename),
        )
        db.execute(
            "UPDATE template SET updated_at=? WHERE id=?",
            (timestamp, template_id),
        )
        return {
            "sha256": sha,
            "filename": filename,
            "media_type": media_type,
            "size": len(body),
            "text": text,
        }

    def material(self, db, template_id: str, sha: str) -> dict:
        row = db.execute(
            "SELECT m.*, COALESCE(t.source_path,m.filename) AS source_path FROM material m JOIN template_material t ON t.sha=m.sha "
            "WHERE t.template_id=? AND m.sha=?",
            (template_id, sha),
        ).fetchone()
        if not row:
            raise Missing("没有这份来源材料")
        item = dict(row)
        item["filename"] = item.pop("source_path")
        item["text"] = (blobs.path_for(db, sha).read_bytes() if hasattr(db, "raw") else bytes(item["bytes"])).decode("utf-8")
        item["sha256"] = item.pop("sha")
        item.pop("bytes")
        return item

    def list_materials(self, db, template_id: str) -> list[dict]:
        size = "m.bytes" if hasattr(db, "raw") else "length(m.bytes)"
        rows = db.execute(
            f"SELECT m.sha, COALESCE(t.source_path,m.filename) AS filename, m.media_type, {size} AS size, m.uploaded_at, m.uploaded_by "
            "FROM material m JOIN template_material t ON t.sha=m.sha "
            "WHERE t.template_id=? ORDER BY m.uploaded_at",
            (template_id,),
        ).fetchall()
        return [
            {
                "sha256": row["sha"],
                "filename": row["filename"],
                "media_type": row["media_type"],
                "size": row["size"],
                "uploaded_at": row["uploaded_at"],
                "uploaded_by": row["uploaded_by"],
            }
            for row in rows
        ]

    def publish(self, db, template_id: str, actor: str, body: dict, version: int) -> dict:
        row = self._load(db, template_id)
        kind = (body.get("kind") or "").strip()
        if not kind:
            raise Conflict("发布前必须有 kind")
        clash = db.execute(
            "SELECT id FROM template WHERE kind=? AND id!=? AND current_version IS NOT NULL",
            (kind, template_id),
        ).fetchone()
        if clash:
            raise Conflict(f"kind「{kind}」已有已发布的模板")
        existing = db.execute(
            "SELECT 1 FROM template_version WHERE kind=? AND version=?",
            (kind, version),
        ).fetchone()
        if existing:
            raise Conflict(f"模板 {kind}/{version} 已发布，不可改写")
        timestamp = now()
        db.execute(
            "INSERT INTO template_version VALUES(?,?,?,?,?,?)",
            (kind, version, template_id, pack(body), timestamp, actor),
        )
        db.execute(
            "UPDATE template SET kind=?, title=?, status=?, current_version=?, updated_at=? WHERE id=?",
            (kind, (body.get("title") or row["title"]), "published", version, timestamp, template_id),
        )
        return self.version(db, kind, version)

    def version(self, db, kind: str, version: int) -> dict:
        row = db.execute(
            "SELECT * FROM template_version WHERE kind=? AND version=?",
            (kind, version),
        ).fetchone()
        if not row:
            raise Missing("没有这个已发布版本")
        item = dict(row)
        item["body"] = json.loads(item["body"])
        return item

    def list_versions(self, db, template_id: str, *, bodies=True) -> list[dict]:
        row = self._load(db, template_id)
        if not row["kind"]:
            return []
        fields = "kind,version,template_id,published_at,published_by" + (",body" if bodies else "")
        rows = db.execute(
            f"SELECT {fields} FROM template_version WHERE template_id=? ORDER BY version DESC",
            (template_id,),
        ).fetchall()
        result = []
        for item in rows:
            entry = dict(item)
            if bodies:
                entry["body"] = json.loads(entry["body"])
            result.append(entry)
        return result

    def next_version(self, db, kind: str) -> int:
        row = db.execute(
            "SELECT COALESCE(MAX(version), 0) FROM template_version WHERE kind=?",
            (kind,),
        ).fetchone()
        return int(row[0]) + 1

    def disable(self, db, template_id: str, actor: str):
        item = self._load(db, template_id)
        if item["status"] == "archived":
            raise Missing("没有这份工单模板")
        db.execute(
            "UPDATE template SET status=?, updated_at=? WHERE id=?",
            ("disabled", now(), template_id),
        )
        return self._load(db, template_id)

    def enable(self, db, template_id: str, actor: str):
        item = self._load(db, template_id)
        if item["status"] == "archived":
            raise Missing("没有这份工单模板")
        if not item["current_version"] or not item["kind"]:
            raise Conflict("尚未发布的草稿无法直接启用，请先发布版本")
        db.execute(
            "UPDATE template SET status=?, updated_at=? WHERE id=?",
            ("published", now(), template_id),
        )
        return self._load(db, template_id)

    def archive_template(self, db, template_id: str) -> dict:
        item = self._load(db, template_id)
        db.execute(
            "UPDATE template SET status='archived', updated_at=? WHERE id=?",
            (now(), template_id),
        )
        return self._load(db, template_id)

    def touch(self, db, kind: str):
        db.execute(
            "UPDATE template SET last_used_at=? WHERE kind=?",
            (now(), kind),
        )

    def order_counts(self, db, kinds_versions: list[tuple[str, int]]) -> dict[tuple[str, int], int]:
        # Counts are maintained by the work engine; this store only keeps template metadata.
        return {item: 0 for item in kinds_versions}

    def delete_template(self, db, template_id: str, *, include_versions: bool = False) -> dict:
        item = self._load(db, template_id)
        conversations = [row["id"] for row in db.execute(
            "SELECT id FROM conversation WHERE template_id = ?", (template_id,)
        )]
        for conversation_id in conversations:
            db.execute("DELETE FROM conversation_turn WHERE conversation_id = ?", (conversation_id,))
        db.execute("DELETE FROM conversation WHERE template_id = ?", (template_id,))
        db.execute("DELETE FROM template_draft WHERE template_id = ?", (template_id,))
        db.execute("DELETE FROM draft_cursor WHERE template_id = ?", (template_id,))
        db.execute("DELETE FROM handler_test WHERE template_id = ?", (template_id,))
        db.execute("DELETE FROM handler_trial_failure WHERE template_id = ?", (template_id,))
        db.execute("DELETE FROM latest_trial WHERE resource_id=?", (template_id,))
        if include_versions:
            db.execute("DELETE FROM template_version WHERE template_id = ?", (template_id,))
        shas = [row["sha"] for row in db.execute(
            "SELECT sha FROM template_material WHERE template_id = ?", (template_id,)
        )]
        db.execute("DELETE FROM template_material WHERE template_id = ?", (template_id,))
        for sha in shas:
            still = db.execute("SELECT 1 FROM template_material WHERE sha = ? LIMIT 1", (sha,)).fetchone()
            if still is None:
                db.execute("DELETE FROM material WHERE sha = ?", (sha,))
        db.execute("DELETE FROM template WHERE id = ?", (template_id,))
        return item

    def find_by_kind(self, db, kind: str) -> dict | None:
        row = db.execute("SELECT * FROM template WHERE kind=?", (kind,)).fetchone()
        return dict(row) if row else None

    def upsert_library_tool(
        self,
        db,
        actor: str,
        name: str,
        *,
        title: str = "",
        description: str = "",
        spec: dict,
        source_template_id: str | None = None,
    ) -> dict:
        key = (name or "").strip()
        if not key:
            raise ValueError("工具标识不能为空")
        stamp = now()
        existing = db.execute("SELECT created_at, created_by FROM sealed_library WHERE name=?", (key,)).fetchone()
        created_at = existing["created_at"] if existing else stamp
        created_by = existing["created_by"] if existing else actor
        db.execute(
            """
            INSERT INTO sealed_library(
                name, title, description, kind, driver, spec, source_template_id, created_at, updated_at, created_by
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
                title=excluded.title,
                description=excluded.description,
                kind=excluded.kind,
                driver=excluded.driver,
                spec=excluded.spec,
                source_template_id=excluded.source_template_id,
                updated_at=excluded.updated_at
            """,
            (
                key,
                (title or key).strip(),
                (description or "").strip(),
                spec.get("kind") or "action",
                spec.get("driver") or "http_declarative",
                pack(spec),
                source_template_id,
                created_at,
                stamp,
                created_by,
            ),
        )
        return self.get_library_tool(db, key)

    _library_select = """SELECT l.*, c.name AS connector_name FROM sealed_library l
                         LEFT JOIN enterprise_connector c ON c.id=l.connector_id"""

    @staticmethod
    def _library_item(row):
        item = dict(row)
        item["spec"] = json.loads(item["spec"])
        item["param_schema"] = json.loads(item["param_schema"])
        return item

    def get_library_tool(self, db, name: str) -> dict:
        row = db.execute(self._library_select + " WHERE l.name=?", (name,)).fetchone()
        if not row:
            raise Missing("企业连接器里没有这个工具")
        return self._library_item(row)

    def list_library_tools(self, db, *, kind=None, connector_id=None) -> list[dict]:
        query, args = self._library_select + " WHERE 1=1", []
        if kind:
            query += " AND l.kind=?"
            args.append(kind)
        if connector_id is not None:
            query += " AND l.connector_id=?"
            args.append(connector_id)
        rows = db.execute(query + " ORDER BY l.verified_at DESC, l.updated_at DESC, l.name", args)
        return [self._library_item(row) for row in rows]

    def delete_library_tool(self, db, name: str) -> None:
        cur = db.execute("DELETE FROM sealed_library WHERE name=?", (name,))
        if cur.rowcount == 0:
            raise Missing("企业连接器里没有这个工具")


def _require_text_material(filename: str, body: bytes, media_type: str) -> tuple[str, str]:
    if not 0 < len(body) <= MAX_MATERIAL:
        raise ValueError("单份材料必须在 1 字节至 2 MiB 之间")
    suffix = Path(filename or "").suffix.lower()
    lowered = (media_type or "").lower()
    if lowered.startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"}:
        raise ValueError("第一版只支持文本类材料，暂不识别截图和图片")
    if suffix in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip"}:
        raise ValueError("第一版只支持文本类材料（聊天记录、文档、表格的文本形式）")
    if suffix and suffix not in TEXT_SUFFIXES and not lowered.startswith("text/") and lowered not in {
        "application/json",
        "application/yaml",
        "application/x-yaml",
        "application/xml",
    }:
        # Empty suffix is allowed if the bytes are valid UTF-8 text.
        if suffix:
            raise ValueError("第一版只支持文本类材料，例如 txt、md、csv、json、yaml")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("第一版只支持 UTF-8 文本材料") from exc
    if "\x00" in text:
        raise ValueError("第一版只支持文本类材料")
    media_type = media_type or ("text/plain; charset=utf-8" if suffix in {"", ".txt"} else "text/plain; charset=utf-8")
    return text, media_type
