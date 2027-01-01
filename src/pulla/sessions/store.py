"""Persistent chat sessions. Template-assistant conversations are not stored here."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from uuid import uuid4
import threading

from pulla.persist import postgres_enabled, table_columns
from pulla.persist import SqliteStore, load, now, row_dict
from pulla.work.errors import Missing, Conflict
from pulla.settings.execution import ExecutionSettings, add_execution_settings

CHAT = "chat"


def _summary(value, limit: int = 400) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item))
        text = "\n".join(p for p in parts if p)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _compact_trace(trace: list) -> list:
    """Keep a short, persistable record of each tool step for the timeline."""
    out = []
    for item in trace or []:
        if not isinstance(item, dict):
            continue
        arguments = item.get("arguments") or {}
        safe_args = {}
        if isinstance(arguments, dict):
            for key, value in arguments.items():
                if str(key).lower() in {"api_key", "auth_token", "password", "secret", "token"}:
                    continue
                safe_args[key] = value if isinstance(value, (int, float, bool)) or value is None else _summary(value, 300)
        out.append(
            {
                "name": item.get("name") or "",
                "arguments": safe_args,
                "ok": item.get("ok", True),
                "error": _summary(item.get("error"), 200) if item.get("error") else None,
                "output": _summary(item.get("output")),
                "duration_ms": item.get("duration_ms"),
                **{key: item[key] for key in ("order_id", "started_at") if item.get(key)},
            }
        )
    return out


def add_connector_studio(db):
    if "connector_id" not in table_columns(db, "chat_session"):
        db.execute("ALTER TABLE chat_session ADD COLUMN connector_id TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS chat_studio_recent ON chat_session(actor, source, updated_at)")


def add_intended_template(db):
    if "intended_template_kind" not in table_columns(db, "chat_session"):
        db.execute("ALTER TABLE chat_session ADD COLUMN intended_template_kind TEXT NOT NULL DEFAULT ''")
    if "revision" not in table_columns(db, "chat_execution_policy"):
        db.execute("ALTER TABLE chat_execution_policy ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")


def add_work_inbox(db):
    for field in ("work_queue", "work_suggestion"):
        if field not in table_columns(db, "chat_session"):
            db.execute(f"ALTER TABLE chat_session ADD COLUMN {field} TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS work_relay (
        session_id TEXT NOT NULL, actor TEXT NOT NULL, relay_id TEXT NOT NULL,
        kind TEXT NOT NULL, order_id TEXT NOT NULL, revision INTEGER NOT NULL,
        instruction TEXT NOT NULL, model_note TEXT NOT NULL DEFAULT '',
        turn_id TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY(session_id, actor, relay_id))""")


def add_work_relay_model_note(db):
    if "model_note" not in table_columns(db, "work_relay"):
        db.execute("ALTER TABLE work_relay ADD COLUMN model_note TEXT NOT NULL DEFAULT ''")


def add_turn_timings(db):
    db.execute("""CREATE TABLE IF NOT EXISTS turn_timing (
        turn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, at TEXT NOT NULL,
        manual_relay_retry INTEGER NOT NULL DEFAULT 0, measurements TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS turn_timing_recency ON turn_timing(at)")


def add_step_guidance_seen(db):
    if "step_guidance_seen" not in table_columns(db, "chat_session"):
        db.execute("ALTER TABLE chat_session ADD COLUMN step_guidance_seen TEXT")


def add_async_receipt_notifications(db):
    db.execute("""CREATE TABLE IF NOT EXISTS async_receipt_notification (
        id TEXT PRIMARY KEY,
        actor TEXT NOT NULL,
        session_id TEXT NOT NULL DEFAULT '',
        work_kind TEXT NOT NULL,
        work_id TEXT NOT NULL,
        step TEXT NOT NULL,
        step_label TEXT NOT NULL DEFAULT '',
        request_id TEXT NOT NULL,
        receipt_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(actor, work_kind, work_id, receipt_id))""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS async_receipt_notif_actor "
        "ON async_receipt_notification(actor, created_at DESC)"
    )


def repair_session_schema_v043(db):
    """Idempotently repair DBs upgraded through 0.4.3 while v6 was shifted."""
    add_work_inbox(db)
    add_turn_timings(db)
    add_step_guidance_seen(db)
    add_async_receipt_notifications(db)
    add_work_relay_model_note(db)


class SessionStore(SqliteStore):
    # Append-only migration registry (numbered starting at version 2).
    # Never insert into the middle or reorder existing entries.
    schema_upgrades = (
        add_connector_studio,             # v2
        add_execution_settings,           # v3
        add_intended_template,            # v4
        add_work_inbox,                   # v5
        add_turn_timings,                 # v6
        add_step_guidance_seen,           # v7
        add_async_receipt_notifications,  # v8
        add_work_relay_model_note,        # v9
        repair_session_schema_v043,       # v10
    )

    def __init__(self, path, *, connector_guard=None):
        self.execution = ExecutionSettings(self)
        self.connector_guard = connector_guard
        super().__init__(path)
        self._listeners = {}
        self._listener_lock = threading.Lock()

    @contextmanager
    def subscribe(self, turn_id):
        listener = (asyncio.get_running_loop(), asyncio.Event())
        with self._listener_lock:
            self._listeners.setdefault(turn_id, set()).add(listener)
        try:
            yield listener[1]
        finally:
            with self._listener_lock:
                listeners = self._listeners[turn_id]
                listeners.discard(listener)
                if not listeners:
                    del self._listeners[turn_id]

    def notify_events(self, turn_id):
        with self._listener_lock:
            listeners = tuple(self._listeners.get(turn_id, ()))
        for loop, event in listeners:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    pass  # The client disconnected while the loop was closing.

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_folder (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_session (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    last_freeze TEXT
                );
                CREATE INDEX IF NOT EXISTS chat_session_actor
                    ON chat_session(actor, updated_at DESC);
                CREATE TABLE IF NOT EXISTS chat_message (
                    session_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(session_id, seq)
                );
                CREATE TABLE IF NOT EXISTS chat_turn (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    result TEXT
                );
                CREATE INDEX IF NOT EXISTS chat_turn_session ON chat_turn(session_id, created_at);
                CREATE TABLE IF NOT EXISTS chat_event (
                    turn_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    type TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(turn_id, seq)
                );
                CREATE TABLE IF NOT EXISTS session_upload (session_id TEXT, path TEXT, PRIMARY KEY(session_id,path));
                CREATE TABLE IF NOT EXISTS archive_handoff (
                    id TEXT PRIMARY KEY,
                    recipient TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    work_kind TEXT NOT NULL,
                    work_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(recipient,work_kind,work_id,revision)
                );
                CREATE INDEX IF NOT EXISTS archive_handoff_recent ON archive_handoff(recipient,created_at);
                CREATE TABLE IF NOT EXISTS notification_read (
                    actor TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    read_at TEXT NOT NULL,
                    PRIMARY KEY(actor, item_id)
                );
                CREATE TABLE IF NOT EXISTS notification_dismissed (
                    actor TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    dismissed_at TEXT NOT NULL,
                    PRIMARY KEY(actor, item_id)
                );
                """
            )
            self._migrate(db)
            self._ready = True


    def _migrate(self, db):
        cols = table_columns(db, "chat_session")
        additions = {
            "last_open_card": "ALTER TABLE chat_session ADD COLUMN last_open_card TEXT",
            "builder_id": "ALTER TABLE chat_session ADD COLUMN builder_id TEXT",
            "work_card": "ALTER TABLE chat_session ADD COLUMN work_card TEXT",
            "work_id": "ALTER TABLE chat_session ADD COLUMN work_id TEXT",
            "work_kind": "ALTER TABLE chat_session ADD COLUMN work_kind TEXT",
            "sdk_session_id": "ALTER TABLE chat_session ADD COLUMN sdk_session_id TEXT",
            "browser_used": "ALTER TABLE chat_session ADD COLUMN browser_used INTEGER NOT NULL DEFAULT 0",
            "runtime": "ALTER TABLE chat_session ADD COLUMN runtime TEXT",
            "pinned": "ALTER TABLE chat_session ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
            "source": "ALTER TABLE chat_session ADD COLUMN source TEXT NOT NULL DEFAULT 'chat'",
            "title_locked": "ALTER TABLE chat_session ADD COLUMN title_locked INTEGER NOT NULL DEFAULT 0",
            "folder_id": "ALTER TABLE chat_session ADD COLUMN folder_id TEXT",
            "tags": "ALTER TABLE chat_session ADD COLUMN tags TEXT",
            "usage": "ALTER TABLE chat_session ADD COLUMN usage TEXT",
            "model_preset": "ALTER TABLE chat_session ADD COLUMN model_preset TEXT",
            "builder_sandbox": "ALTER TABLE chat_session ADD COLUMN builder_sandbox INTEGER NOT NULL DEFAULT 0",
        }
        for name, sql in additions.items():
            if name not in cols:
                db.execute(sql)

    def create(self, actor: str, *, title: str = "", workspace: str, kind: str = CHAT, source: str = "chat", opening_card=None) -> dict:
        if kind != CHAT:
            raise ValueError("会话列表只保存普通会话，工单模板助手的对话在模板管理里")
        item = {
            "id": str(uuid4()),
            "actor": actor,
            "kind": CHAT,
            "title": (title or "").strip() or "新会话",
            "created_at": now(),
            "updated_at": now(),
            "workspace": workspace,
            "last_freeze": None,
            "source": source if source in {"chat", "job", "builder", "work_opening", "connector_studio"} else "chat",
            "title_locked": int(bool(opening_card)),
            "intended_template_kind": opening_card["kind"] if opening_card else "",
            "work_card": json.dumps(opening_card, ensure_ascii=False) if opening_card else None,
        }
        with self.tx() as db:
            db.execute(
                """
                INSERT INTO chat_session(id, actor, kind, title, created_at, updated_at, workspace, last_freeze, source, title_locked, intended_template_kind, work_card)
                VALUES (:id, :actor, :kind, :title, :created_at, :updated_at, :workspace, :last_freeze, :source, :title_locked, :intended_template_kind, :work_card)
                """,
                item,
            )
        return item

    def connector_sessions(self, actor):
        with self.tx(False) as db:
            rows = db.execute(
                """SELECT s.id, s.title, s.connector_id, s.updated_at,
                          (SELECT substr(COALESCE(json_extract(body, '$.text'), ''), 1, 80)
                           FROM chat_message m WHERE m.session_id = s.id AND m.role = 'user'
                           ORDER BY m.seq LIMIT 1) AS first_message,
                          EXISTS(SELECT 1 FROM session_upload u WHERE u.session_id = s.id) AS has_uploads
                   FROM chat_session s
                   WHERE s.actor=? AND s.source='connector_studio'
                   ORDER BY s.updated_at DESC""",
                (actor,),
            ).fetchall()
            return [
                {**dict(row), "has_user_messages": row["first_message"] is not None, "has_uploads": bool(row["has_uploads"])}
                for row in rows
            ]

    def bind_connector(self, actor, sid, cid, title):
        """Only a new, unbound conversation can join a system."""
        with self.tx() as db:
            changed = db.execute(
                """UPDATE chat_session SET connector_id=?, title=CASE WHEN title='Connector Studio' THEN ? ELSE title END,
                          updated_at=? WHERE actor=? AND id=? AND source='connector_studio' AND connector_id IS NULL""",
                (cid, title, now(), actor, sid),
            )
            return changed.rowcount == 1

    def record_upload(self, actor: str, session_id: str, path: str):
        self.require_session(actor, session_id)
        with self.tx() as db:
            db.execute('INSERT INTO session_upload(session_id,path) VALUES (?, ?) ON CONFLICT(session_id,path) DO UPDATE SET path=excluded.path', (session_id, path))

    def uploaded_files(self, actor: str, session_id: str) -> list[str]:
        self.require_session(actor, session_id)
        with self.tx(write=False) as db:
            return [row[0] for row in db.execute(
                'SELECT path FROM session_upload WHERE session_id=? ORDER BY rowid DESC', (session_id,))]

    def session_allows(self, actor: str, session_id: str) -> set[str]:
        self.require_session(actor, session_id)
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS session_allow (actor TEXT, session_id TEXT, key TEXT, PRIMARY KEY(actor, session_id, key))")
            return {row[0] for row in db.execute("SELECT key FROM session_allow WHERE actor=? AND session_id=?", (actor, session_id))}

    def remember_allow(self, actor: str, session_id: str, key: str):
        self.session_allows(actor, session_id)
        with self.tx() as db:
            db.execute("INSERT INTO session_allow VALUES(?, ?, ?) ON CONFLICT DO NOTHING", (actor, session_id, key))

    def list(self, actor: str, query: str = "", source: str | None = None) -> list[dict]:
        query = (query or "").strip()
        params: list = [actor, CHAT]
        where = "s.actor = ? AND s.kind = ? AND s.builder_id IS NULL AND s.source NOT IN ('builder','connector_studio')"
        if source == "work":
            where += " AND s.work_id IS NOT NULL AND s.work_id != ''"
        elif source == "job":
            where += " AND s.source = 'job'"
        elif source == "chat":
            where += " AND s.source IN ('chat','work_opening') AND (s.work_id IS NULL OR s.work_id = '')"
        if query:
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where += """ AND (s.title LIKE ? ESCAPE '\\' OR EXISTS (
                SELECT 1 FROM chat_message m WHERE m.session_id = s.id AND m.body LIKE ? ESCAPE '\\'))"""
            params += [like, like]
        with self.tx(write=False) as db:
            rows = db.execute(
                f"""
                SELECT s.*, (
                    SELECT body FROM chat_message
                    WHERE session_id = s.id AND role = 'user'
                    ORDER BY seq ASC LIMIT 1
                ) AS last_body
                FROM chat_session s
                WHERE {where}
                ORDER BY s.pinned DESC, s.updated_at DESC
                """,
                params,
            ).fetchall()
            snippets = {}
            if query:
                for row in rows:
                    if query.lower() in (row["title"] or "").lower():
                        continue
                    for m in db.execute(
                        "SELECT body FROM chat_message WHERE session_id = ? ORDER BY seq", (row["id"],)
                    ):
                        text = str((load(m["body"], {}) or {}).get("text") or "")
                        at = text.lower().find(query.lower())
                        if at >= 0:
                            start = max(0, at - 10)
                            piece = " ".join(text[start : at + len(query) + 18].split())
                            snippets[row["id"]] = ("…" if start else "") + piece + "…"
                            break
        items = []
        for row in rows:
            item = row_dict(row)
            preview = ""
            body = load(item.pop("last_body", None), {}) or {}
            if isinstance(body, dict):
                # Only the user's own first sentence, on one line and short;
                # never an assistant reply or workspace file names.
                first = " ".join(str(body.get("text") or body.get("content") or "").split())
                preview = first if len(first) <= 24 else first[:24] + "…"
            item["preview"] = preview
            item["match"] = snippets.get(item["id"], "")
            item["pinned"] = bool(item.get("pinned"))
            item.pop("archived", None)  # Older databases may still carry the unused flag.
            item["source"] = item.get("source") or "chat"
            item["title_locked"] = bool(item.get("title_locked"))
            item["folder_id"] = item.get("folder_id") or None
            item["tags"] = load(item.get("tags"), [])
            item["usage"] = load(item.get("usage"), None)
            item["model_preset"] = item.get("model_preset") or None
            item.pop("work_queue", None)
            item.pop("work_suggestion", None)
            item["work_card"] = load(item.get("work_card"), None)
            item["last_freeze"] = load(item.get("last_freeze"), None)
            items.append(item)
        return items

    def set_flags(self, actor: str, session_id: str, *, pinned=None, builder_sandbox=None) -> None:
        self.require_session(actor, session_id)
        with self.tx() as db:
            if pinned is not None:
                db.execute("UPDATE chat_session SET pinned = ? WHERE id = ? AND actor = ?", (1 if pinned else 0, session_id, actor))
            if builder_sandbox is not None:
                db.execute(
                    "UPDATE chat_session SET builder_sandbox = ?, sdk_session_id = NULL WHERE id = ? AND actor = ?",
                    (1 if builder_sandbox else 0, session_id, actor),
                )

    def rewind(self, actor: str, session_id: str, seq: int) -> None:
        """Drop the message at ``seq`` and everything after it; forget the CLI transcript."""
        self.get(actor, session_id)
        with self.tx() as db:
            db.execute("DELETE FROM chat_message WHERE session_id = ? AND seq >= ?", (session_id, seq))
            db.execute("UPDATE chat_session SET sdk_session_id = NULL, updated_at = ? WHERE id = ?", (now(), session_id))

    def require_session(self, actor, session_id):
        with self.tx(write=False) as db:
            row = db.execute("SELECT source FROM chat_session WHERE id=? AND actor=?", (session_id, actor)).fetchone()
        if not row:
            raise Missing("没有这个会话")
        if row[0] == "connector_studio" and self.connector_guard:
            self.connector_guard(actor)

    def work_context(self, actor, session_id):
        """Verify a binding without fetching dialogue, tools, or the full opening queue."""
        with self.tx(False) as db:
            row = db.execute("SELECT id,work_id,work_kind,work_card,workspace,source FROM chat_session "
                             "WHERE actor=? AND id=?", (actor, session_id)).fetchone()
        if not row:
            raise Missing("没有这个会话")
        if row["source"] == "connector_studio" and self.connector_guard:
            self.connector_guard(actor)
        return {**dict(row), "work_card": load(row["work_card"], None)}

    @staticmethod
    def _message_page(db, sid, *, limit=None, before=None):
        if limit == 0:
            return {"messages": []}  # metadata-only read
        sql = "SELECT seq,role,body,created_at FROM chat_message WHERE session_id=?"
        args = [sid]
        if before is not None:
            sql += " AND seq<?"
            args.append(before)
        sql += " ORDER BY seq"
        if limit is not None:
            sql += " DESC LIMIT ?"
            args.append(limit + 1)
        rows = db.execute(sql, args).fetchall()
        page = {}
        if limit is not None:
            page["has_older_messages"] = len(rows) > limit
            rows = reversed(rows[:limit])
        page["messages"] = [{**dict(row), "body": load(row["body"], {})} for row in rows]
        return page

    def message_page(self, actor, session_id, *, before, limit):
        self.require_session(actor, session_id)
        with self.tx(False) as db:
            return self._message_page(db, session_id, before=before, limit=limit)

    def get(self, actor: str, session_id: str, *, message_limit=None) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM chat_session WHERE id = ? AND actor = ?",
                (session_id, actor),
            ).fetchone()
            if not row:
                raise Missing("没有这个会话")
            item = row_dict(row)
            item.pop("archived", None)
            if item.get("source") == "connector_studio" and self.connector_guard:
                self.connector_guard(actor)
            item.update(self._message_page(db, session_id, limit=message_limit))
        item["work_card"] = load(item.get("work_card"), None)
        item["last_freeze"] = load(item.get("last_freeze"), None)
        item["work_queue"] = load(item.get("work_queue"), [])
        item["work_suggestion"] = load(item.get("work_suggestion"), None)
        return item

    def rename(self, actor: str, session_id: str, title: str) -> dict:
        self.require_session(actor, session_id)
        title = (title or "").strip()
        if not title:
            raise ValueError("请填写标题")
        with self.tx() as db:
            cur = db.execute(
                "UPDATE chat_session SET title = ?, title_locked = 1, updated_at = ? WHERE id = ? AND actor = ?",
                (title, now(), session_id, actor),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个会话")
        return self.get(actor, session_id)

    def remove_supplement(self, session_id, input_id):
        with self.tx() as db:
            for seq, body in db.execute("SELECT seq,body FROM chat_message WHERE session_id=? AND role='user' ORDER BY seq DESC", (session_id,)):
                message = json.loads(body)
                if message.get("supplement") and message.get("input_id") == input_id:
                    db.execute("DELETE FROM chat_message WHERE session_id=? AND seq=?", (session_id, seq))
                    return

    def delete(self, actor: str, session_id: str, *, if_empty=False) -> dict:
        item = self.get(actor, session_id)
        with self.tx() as db:
            if if_empty:
                eligible = db.execute("""SELECT 1 FROM chat_session s WHERE id=? AND actor=? AND source='work_opening'
                    AND COALESCE(work_id,'')='' AND COALESCE(last_open_card,'')='' AND COALESCE(builder_id,'')=''
                    AND NOT EXISTS(SELECT 1 FROM chat_turn WHERE session_id=s.id)
                    AND NOT EXISTS(SELECT 1 FROM chat_message WHERE session_id=s.id)
                    AND NOT EXISTS(SELECT 1 FROM session_upload WHERE session_id=s.id)""", (session_id, actor)).fetchone()
                if not eligible:
                    raise Conflict("会话已有内容，已保留")
            db.execute("DELETE FROM turn_timing WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM work_relay WHERE session_id=? AND actor=?", (session_id, actor))
            db.execute("DELETE FROM session_upload WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM chat_message WHERE session_id = ?", (session_id,))
            cur = db.execute(
                "DELETE FROM chat_session WHERE id = ? AND actor = ?",
                (session_id, actor),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个会话")
        return {"ok": True, "id": item["id"], "workspace": item["workspace"]}

    def set_freeze(self, actor: str, session_id: str, freeze: dict):
        import json

        with self.tx() as db:
            cur = db.execute(
                "UPDATE chat_session SET last_freeze = ?, updated_at = ? WHERE id = ? AND actor = ?",
                (json.dumps(freeze, ensure_ascii=False), now(), session_id, actor),
            )
            if cur.rowcount == 0:
                raise Missing("没有这个会话")

    def append(self, actor: str, session_id: str, role: str, body: dict) -> dict:
        with self.tx() as db:
            return self._append_message(db, actor, session_id, role, body, now())

    @staticmethod
    def _append_message(db, actor, session_id, role, body, stamp):
        row = db.execute(
            "SELECT id, title, work_id FROM chat_session WHERE id = ? AND actor = ?",
            (session_id, actor),
        ).fetchone()
        if not row:
            raise Missing("没有这个会话")
        if row["work_id"] and role in {"user", "assistant"}:
            body = {**body, "work_id": row["work_id"]}
        seq = db.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM chat_message WHERE session_id = ?",
            (session_id,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_message(session_id, seq, role, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (session_id, seq, role, json.dumps(body, ensure_ascii=False), stamp),
        )
        title = row["title"]
        text = (body.get("text") or "").strip()
        # Only the default title is replaced by the first user message.
        # A title the person already chose is left alone.
        if role == "user" and text and title in {"", "新会话"}:
            title = text[:40]
        db.execute(
            "UPDATE chat_session SET updated_at = ?, title = ? WHERE id = ?",
            (stamp, title, session_id),
        )
        return {"seq": seq, "role": role, "body": body, "created_at": stamp}


    def credential_card(self, actor, session_id, *, add=None, saved=None, dismiss=None):
        # Keep one visible head plus its siblings in the existing session card.
        with self.tx() as db:
            row = db.execute("SELECT work_card FROM chat_session WHERE actor=? AND id=?" +
                             (" FOR UPDATE" if postgres_enabled() else ""), (actor, session_id)).fetchone()
            if not row:
                raise Missing("没有这个会话")
            current = load(row[0], {}) or {}
            if current.get("type") != "credential_slot" and not add:
                return
            cards = [current, *current.pop("pending_slots", [])] if current.get("type") == "credential_slot" else []
            target = (add["slot"], add["environment"]) if add else saved
            if target:
                cards = [c for c in cards if (c["slot"], c["environment"]) != target]
            if dismiss:
                cards = [c for c in cards if c["id"] != dismiss]
            if add:
                cards.append(add)
            value = ({**cards[0], "pending_slots": cards[1:]} if cards else None)
            db.execute("UPDATE chat_session SET work_card=? WHERE actor=? AND id=?",
                       (json.dumps(value, ensure_ascii=False) if value else None, actor, session_id))

    @staticmethod
    def save_card(db, actor, session_id, card, *, queue=None, cancel_opening=False):
        # Entering or leaving a draft changes the tools available to the SDK.
        opening = (card or {}).get("type") == "opening"
        intended = card["kind"] if opening else ("" if cancel_opening or queue is not None else None)
        result = db.execute("""UPDATE chat_session SET work_card=?, work_queue=COALESCE(?,work_queue),
                            intended_template_kind=COALESCE(?,intended_template_kind),
                            sdk_session_id=CASE WHEN (COALESCE(json_extract(work_card,'$.type'),'')='opening')=?
                                                THEN sdk_session_id END WHERE actor=? AND id=?""",
                            (json.dumps(card, ensure_ascii=False) if card else None,
                             json.dumps(queue, ensure_ascii=False) if queue is not None else None,
                             intended, opening, actor, session_id))
        if not result.rowcount:
            raise Missing("没有这个会话")

    def set_work_card(self, actor, session_id, card, *, cancel_opening=False):
        with self.tx() as db:
            self.save_card(db, actor, session_id, card, cancel_opening=cancel_opening)

    def set_builder(self, actor, session_id, tid):
        with self.tx() as db:
            result = db.execute("UPDATE chat_session SET sdk_session_id=NULL, builder_id=?, source='builder', work_id=NULL, work_kind=NULL, work_card=NULL, intended_template_kind='', last_open_card=NULL WHERE actor=? AND id=? AND source<>'connector_studio'", (tid, actor, session_id))
            if not result.rowcount:
                raise Missing("没有这个会话")

    def set_work(self, actor: str, session_id: str, work_id: str | None, work_kind: str | None, *, require_idle=False):
        with self.tx() as db:
            row = db.execute("SELECT source FROM chat_session WHERE actor=? AND id=?" +
                             (" FOR UPDATE" if postgres_enabled() else ""), (actor, session_id)).fetchone()
            if not row:
                raise Missing("没有这个会话")
            if row["source"] == "connector_studio":
                raise Conflict("接入会话专用于企业连接器")
            if require_idle and db.execute("SELECT 1 FROM chat_turn WHERE actor=? AND session_id=? AND status='running'",
                                           (actor, session_id)).fetchone():
                raise Conflict("助手仍在处理当前任务，请等待结束后再切换工单")
            db.execute(
                "UPDATE chat_session SET sdk_session_id = NULL, work_id = ?, work_kind = ?, last_open_card=NULL, work_card=NULL, intended_template_kind='', builder_id=NULL, updated_at = ? WHERE id = ? AND actor = ?",
                (work_id, work_kind, now(), session_id, actor),
            )

    def set_sdk_session(self, actor: str, session_id: str, sdk_session_id: str | None, runtime: str | None = None):
        self.require_session(actor, session_id)
        with self.tx() as db:
            if runtime:
                db.execute(
                    "UPDATE chat_session SET sdk_session_id = ?, runtime = ?, updated_at = ? WHERE id = ? AND actor = ?",
                    (sdk_session_id, runtime, now(), session_id, actor),
                )
            else:
                db.execute(
                    "UPDATE chat_session SET sdk_session_id = ?, updated_at = ? WHERE id = ? AND actor = ?",
                    (sdk_session_id, now(), session_id, actor),
                )

    def mark_browser_used(self, actor: str, session_id: str):
        self.require_session(actor, session_id)
        with self.tx() as db:
            db.execute(
                "UPDATE chat_session SET browser_used = 1, updated_at = ? WHERE id = ? AND actor = ?",
                (now(), session_id, actor),
            )

    def recent_timings(self):
        with self.tx(False) as db:
            return [{"turn_id": row["turn_id"], "session_id": row["session_id"], "at": row["at"],
                     "manual_relay_retry": bool(row["manual_relay_retry"]), **load(row["measurements"], {})}
                    for row in db.execute("SELECT * FROM turn_timing WHERE measurements IS NOT NULL ORDER BY at DESC LIMIT 200")]

    def record_tool_metrics(self, actor, session_id, turn_id, trace, *, timing=None):
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS tool_metric (turn_id TEXT, seq INTEGER, actor TEXT, session_id TEXT, tool TEXT, ms INTEGER, ok INTEGER, at TEXT, PRIMARY KEY(turn_id,seq))")
            for i, item in enumerate(trace):
                db.execute("INSERT INTO tool_metric VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING", (turn_id,i,actor,session_id,str(item.get("name") or "unknown"),max(0,int(item.get("duration_ms") or 0)),int(bool(item.get("ok", False))),now()))
            from datetime import UTC, datetime, timedelta
            since = (datetime.now(UTC) - timedelta(days=30)).isoformat()
            db.execute("DELETE FROM tool_metric WHERE at < ?", (since,))
            db.execute("DELETE FROM turn_timing WHERE at < ?", (since,))
            if timing:
                db.execute("""INSERT INTO turn_timing(turn_id,session_id,at,measurements) VALUES (?,?,?,?)
                              ON CONFLICT(turn_id) DO UPDATE SET measurements=excluded.measurements""",
                           (turn_id, session_id, now(), json.dumps(timing)))

    def tool_metrics(self):
        self.record_tool_metrics("", "", "", [])
        with self.tx(False) as db:
            return [dict(row) for row in db.execute("SELECT actor, tool, COUNT(*) AS calls, SUM(1-ok) AS failures, ROUND(AVG(ms)) AS avg_ms, MAX(ms) AS max_ms FROM tool_metric GROUP BY actor,tool ORDER BY failures DESC, avg_ms DESC LIMIT 200")]

    def recover_running(self):
        result = {"text": "服务已重启，本轮已中断。请核对文件与工单结果后继续。", "error_code": "interrupted", "status": "error"}
        with self.tx() as db:
            rows = [dict(r) for r in db.execute("SELECT id, actor, session_id FROM chat_turn WHERE status='running'")]
            # Interrupted proposals are safe to review again. Revision checks and
            # handoff uniqueness take precedence if the effect already succeeded.
            for row in db.execute("SELECT id,work_suggestion FROM chat_session WHERE work_suggestion IS NOT NULL").fetchall():
                suggestion = load(row["work_suggestion"], {})
                if suggestion.pop("processing", None):
                    db.execute("UPDATE chat_session SET work_suggestion=? WHERE id=? AND work_suggestion=?",
                               (json.dumps(suggestion, ensure_ascii=False), row["id"], row["work_suggestion"]))
            db.execute("UPDATE chat_turn SET status='error', updated_at=?, result=? WHERE status='running'",
                       (now(), json.dumps(result, ensure_ascii=False)))
            for row in rows:
                seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM chat_message WHERE session_id=?", (row['session_id'],)).fetchone()[0]
                db.execute("INSERT INTO chat_message(session_id,seq,role,body,created_at) VALUES (?,?,?,?,?)",
                           (row['session_id'], seq, 'assistant', json.dumps(result, ensure_ascii=False), now()))
        for row in rows:
            self.notify_events(row["id"])
        return rows

    def prepare_relay(self, actor, sid, view, op, instruction, *, relay_id=None, model_note=""):
        if not (sid and instruction and isinstance(instruction, str) and instruction.strip()):
            return None
        oid, kind, rev = view["order_id"], view["kind"], view["revision"]
        key = relay_id or f"{oid}:{rev}:{op}"
        note = str(model_note or "").strip()
        with self.tx() as db:
            db.execute("""INSERT INTO work_relay(session_id,actor,relay_id,kind,order_id,revision,instruction,model_note,created_at)
                          VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                       (sid, actor, key, kind, oid, rev, instruction.strip(), note, now()))
        return key

    def delivered_supplement(self, actor, sid, input_id):
        """Only a delivered event is an acknowledgement. Queued inputs can be rejected."""
        with self.tx(False) as db:
            row = db.execute("""SELECT e.turn_id FROM chat_event e JOIN chat_turn t ON t.id=e.turn_id
                              WHERE t.actor=? AND t.session_id=? AND e.type IN ('supplement','supplement_user')
                                AND json_extract(body,'$.input_id')=? AND json_extract(body,'$.state')='delivered'
                              LIMIT 1""", (actor, sid, input_id)).fetchone()
        return row[0] if row else None

    def record_delivered_relay(self, actor, sid, view, relay_id, instruction, turn_id, *, model_note=""):
        if not (sid and relay_id and turn_id):
            return
        note = str(model_note or "").strip()
        with self.tx() as db:
            db.execute(
                """INSERT INTO work_relay(session_id,actor,relay_id,kind,order_id,revision,instruction,model_note,turn_id,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id,actor,relay_id) DO UPDATE
                   SET turn_id=excluded.turn_id, revision=excluded.revision WHERE work_relay.turn_id IS NULL""",
                (sid, actor, relay_id, view["kind"], view["order_id"], view["revision"],
                 str(instruction or "").strip(), note, turn_id, now()),
            )

    def recent_work_kinds(self, actor):
        with self.tx(False) as db:
            return [r[0] for r in db.execute("""SELECT work_kind FROM chat_session
                WHERE actor=? AND work_id IS NOT NULL AND work_id!='' AND work_kind IS NOT NULL
                GROUP BY work_kind ORDER BY MAX(updated_at) DESC LIMIT 12""", (actor,))]

    def unfinished_relays(self, actor):
        """List only identifiers. Scope retries to the session and its current order revision."""
        with self.tx(False) as db:
            rows = db.execute("""SELECT r.session_id,r.order_id,r.revision,t.status
                FROM work_relay r JOIN chat_session s ON s.id=r.session_id AND s.actor=r.actor AND s.work_id=r.order_id
                LEFT JOIN chat_turn t ON t.id=r.turn_id AND t.actor=r.actor AND t.session_id=r.session_id
                WHERE r.actor=? ORDER BY r.created_at""", (actor,))
            latest = {(r["session_id"], r["order_id"], r["revision"]): r["status"] for r in rows}
        return {key for key, state in latest.items() if state not in ("running", "done")}

    def work_relay(self, actor, sid, *, key=None, oid=None):
        clause, value = ("r.relay_id=?", key) if key else ("r.order_id=?", oid)
        with self.tx(False) as db:
            row = db.execute(f"""SELECT r.*,t.status FROM work_relay r LEFT JOIN chat_turn t
                       ON t.id=r.turn_id AND t.actor=r.actor AND t.session_id=r.session_id
                       WHERE r.actor=? AND r.session_id=? AND {clause}
                       ORDER BY r.created_at DESC LIMIT 1""", (actor, sid, value)).fetchone()
        if row:
            return {**dict(row), "status": row["status"] or ("unknown" if row["turn_id"] else "pending")}

    @staticmethod
    def _latest_work_links(db, turn_id):
        row = db.execute("SELECT body FROM chat_event WHERE turn_id=? AND type='work_links' "
                         "ORDER BY seq DESC LIMIT 1", (turn_id,)).fetchone()
        return load(row["body"], {}).get("items", []) if row else []

    def publish_work_links(self, actor, sid, turn_id, items):
        # An event is a complete snapshot. SSE reconnects and the saved message
        # use the same order, including a final search with no matches.
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM chat_turn WHERE id=? AND actor=? AND session_id=? AND status='running'",
                              (turn_id, actor, sid)).fetchone():
                return False
            links = list(items)
            if links:
                seen = {(r["kind"], r["order_id"]) for r in links}
                for previous in self._latest_work_links(db, turn_id):
                    if (previous.get("kind"), previous.get("order_id")) not in seen:
                        links.append({**previous, "earlier": True})
                    if len(links) >= 60:
                        break
            self.record_event(db, turn_id, "work_links", {"items": links})
        self.notify_events(turn_id)
        return True

    def turn_running(self, db, actor, session_id, *, since=""):
        # Job claims share this database, even before the first chat has been created.
        if not (self._sqlite_migrated or self._ready) and not table_columns(db, "chat_turn"):
            return False
        return db.execute(
            "SELECT 1 FROM chat_turn WHERE actor=? AND session_id=? AND status='running' AND created_at>=?",
            (actor, session_id, since),
        ).fetchone() is not None

    def record_turn(self, actor: str, session_id: str, turn_id: str, status: str = "running", *, user_text: str | None = None, relay=None) -> dict:
        stamp = now()
        with self.tx() as db:
            if relay:
                # Serialize with selecting another queue entry before testing the binding.
                if postgres_enabled():
                    db.execute("SELECT id FROM chat_session WHERE actor=? AND id=? FOR UPDATE",
                               (actor, session_id)).fetchone()
                if relay.get("new_continuation"):
                    db.execute("""INSERT INTO work_relay(session_id,actor,relay_id,kind,order_id,revision,instruction,model_note,created_at)
                                  VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                               (session_id, actor, relay["relay_id"], relay["kind"], relay["order_id"],
                                relay["revision"], user_text, str(relay.get("model_note") or "").strip(), stamp))
                if relay.get("manual_retry"):
                    db.execute("""INSERT INTO turn_timing(turn_id,session_id,at,manual_relay_retry)
                                  VALUES (?,?,?,1)""", (turn_id, session_id, stamp))
                # Claim and create the turn together. A lost response must never schedule it twice.
                claimed = db.execute("""UPDATE work_relay SET turn_id=? WHERE actor=? AND session_id=? AND relay_id=?
                    AND COALESCE(turn_id,'')=? AND EXISTS (SELECT 1 FROM chat_session WHERE actor=? AND id=?
                        AND work_kind=? AND work_id=? AND COALESCE(json_extract(work_card,'$.type'),'') != 'opening')""",
                    (turn_id, actor, session_id, relay["relay_id"], relay["turn_id"] or "",
                     actor, session_id, relay["kind"], relay["order_id"]))
                if not claimed.rowcount:
                    raise Conflict("接续状态已变化，请刷新")
            if self.turn_running(db, actor, session_id):
                raise Conflict("这个会话仍在执行，请先停止或等待结束")
            db.execute(
                """
                INSERT INTO chat_turn(id, session_id, actor, status, created_at, updated_at, result)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (turn_id, session_id, actor, status, stamp, stamp),
            )
            if user_text is not None:
                body = {"text": user_text}
                if relay:
                    body["work_relay_id"] = relay["relay_id"]
                    body["source"] = "work_relay"
                self._append_message(db, actor, session_id, "user", body, stamp)
        return {"id": turn_id, "session_id": session_id, "status": status, "created_at": stamp}

    def finish_turn(self, turn_id: str, status: str, result: dict | None = None, *, message=None,
                    event=None, session_update=None, preserve_stream=False):
        """The first terminal writer owns the reply, SDK resume point and terminal event."""
        stamp = now()
        result = dict(result or {})
        with self.tx() as db:
            turn = db.execute("SELECT session_id,actor FROM chat_turn WHERE id=? AND status='running'", (turn_id,)).fetchone()
            if not turn:
                return False
            if preserve_stream:
                parts = []
                tools = {}
                for row in db.execute("SELECT type,body FROM chat_event WHERE turn_id=? AND type IN ('text_delta','text','tool') ORDER BY seq", (turn_id,)):
                    data = load(row["body"], {})
                    if row["type"] == "tool":
                        index = data.get("index", ("event", len(tools)))
                        tools.setdefault(index, {}).update(data)
                        continue
                    fragment = data.get("text") or ""
                    if row["type"] == "text":
                        parts = [fragment]
                    else:
                        parts.append(fragment)
                result["text"] = "".join(parts).strip() or result.get("text") or "已停止"
                # Only completed calls have a known result.
                result["tool_trace"] = _compact_trace([t for t in tools.values() if t.get("phase") != "start"])
                message = {**result, "status": status}
            changed = db.execute("UPDATE chat_turn SET status=?,updated_at=?,result=? WHERE id=? AND status='running'",
                                 (status, stamp, json.dumps(result, ensure_ascii=False), turn_id))
            if not changed.rowcount:
                return False
            if message is not None:
                if links := self._latest_work_links(db, turn_id):
                    message = {**message, "work_links": links}
                self._append_message(db, turn["actor"], turn["session_id"], "assistant", {**message, "turn_id": turn_id}, stamp)
            if session_update is not None:
                freeze, runtime, sdk_id, bound_id, opening = session_update
                # A tool can switch the order during a turn. Never restore the old CLI transcript then.
                db.execute("""UPDATE chat_session SET last_freeze=?,runtime=COALESCE(?,runtime),
                              sdk_session_id=CASE WHEN COALESCE(work_id,'')=?
                                AND (COALESCE(json_extract(work_card,'$.type'),'')='opening')=?
                                THEN ? ELSE NULL END WHERE id=? AND actor=?""",
                           (json.dumps(freeze, ensure_ascii=False), runtime, bound_id or "", opening, sdk_id, turn["session_id"], turn["actor"]))
            if event:
                seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM chat_event WHERE turn_id=?", (turn_id,)).fetchone()[0]
                db.execute("INSERT INTO chat_event(turn_id,seq,type,body,created_at) VALUES (?,?,?,?,?)",
                           (turn_id, seq, event[0], json.dumps(event[1], ensure_ascii=False), stamp))
        self.notify_events(turn_id)
        return True

    def require_turn(self, actor, session_id, turn_id):
        with self.tx(False) as db:
            if not db.execute("SELECT 1 FROM chat_turn WHERE id=? AND session_id=? AND actor=?", (turn_id, session_id, actor)).fetchone():
                raise Missing("没有这一轮对话")

    def get_turn(self, actor: str, session_id: str, turn_id: str, after: int = 0) -> dict:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT * FROM chat_turn WHERE id = ? AND session_id = ? AND actor = ?",
                (turn_id, session_id, actor),
            ).fetchone()
            if not row:
                raise Missing("没有这一轮对话")
            item = row_dict(row)
            events = db.execute(
                "SELECT seq, type, body, created_at FROM chat_event WHERE turn_id = ? AND seq > ? ORDER BY seq",
                (turn_id, after),
            ).fetchall()
        item["result"] = load(item.get("result"), {})
        item["events"] = [
            {"seq": ev["seq"], "type": ev["type"], "data": load(ev["body"], {}), "created_at": ev["created_at"]}
            for ev in events
        ]
        return item

    @staticmethod
    def record_event(db, turn_id, kind, data):
        stamp = now()
        seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM chat_event WHERE turn_id=?", (turn_id,)).fetchone()[0]
        db.execute("INSERT INTO chat_event(turn_id,seq,type,body,created_at) VALUES(?,?,?,?,?)",
                   (turn_id, seq, kind, json.dumps(data or {}, ensure_ascii=False), stamp))
        return {"seq": seq, "type": kind, "data": data, "created_at": stamp}

    def connector_test_writes(self, actor, session_id, turn_id):
        with self.tx(False) as db:
            rows = db.execute("""SELECT e.turn_id, e.body FROM chat_turn t JOIN chat_event e ON t.id=e.turn_id
                              WHERE t.actor=? AND t.session_id=? AND e.type='connector_test_write'""",
                              (actor, session_id)).fetchall()
        if not rows:
            return {}
        received = sum(bool(item.get("received", item.get("confirmed"))) for _, body in rows if (item := json.loads(body)))
        return {"test_write_count": received, "turn_test_attempts": sum(tid == turn_id for tid, _ in rows),
                "test_unconfirmed": len(rows) - received}

    def append_event(self, turn_id: str, type: str, data: dict) -> dict:
        with self.tx() as db:
            event = self.record_event(db, turn_id, type, data)
        self.notify_events(turn_id)
        return event

    def latest_turn(self, actor: str, session_id: str) -> dict | None:
        with self.tx(write=False) as db:
            row = db.execute(
                """
                SELECT * FROM chat_turn
                WHERE session_id = ? AND actor = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (session_id, actor),
            ).fetchone()
        return row_dict(row) if row else None

    def delete_turns(self, session_id: str):
        with self.tx() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM chat_turn WHERE session_id = ?", (session_id,)).fetchall()]
            for turn_id in ids:
                db.execute("DELETE FROM chat_event WHERE turn_id = ?", (turn_id,))
            db.execute("DELETE FROM chat_turn WHERE session_id = ?", (session_id,))

    def recent_turns(self, actor: str, *, limit: int = 20) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                """
                SELECT t.id AS turn_id, t.session_id, t.status, t.updated_at, s.title, s.source,
                       CASE WHEN s.source='job' THEN substr(json_extract(t.result, '$.text'),1,140) END AS excerpt
                FROM chat_turn t
                JOIN chat_session s ON s.id = t.session_id
                WHERE t.actor = ? AND s.builder_id IS NULL AND s.source NOT IN ('builder','connector_studio') AND t.status IN ('done', 'error')
                ORDER BY t.updated_at DESC
                LIMIT ?
                """,
                (actor, limit),
            ).fetchall()
        return [row_dict(r) for r in rows]

    def send_handoff(self, sender, recipient, kind, oid, revision):
        with self.tx() as db:
            result = db.execute(
                """INSERT INTO archive_handoff(id,recipient,sender,work_kind,work_id,revision,created_at)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(recipient,work_kind,work_id,revision) DO NOTHING""",
                (str(uuid4()), recipient, sender, kind, oid, revision, now()),
            )
            return result.rowcount == 1

    def handoffs(self, actor):
        with self.tx(write=False) as db:
            return db.execute(
                """SELECT id,sender,work_kind,work_id,revision,created_at FROM archive_handoff
                   WHERE recipient=? ORDER BY created_at DESC LIMIT 25""", (actor,)
            ).fetchall()

    def record_async_receipt_notification(
        self,
        actor: str,
        session_id: str,
        kind: str,
        order_id: str,
        step: str,
        step_label: str,
        request_id: str,
        receipt_id: str,
    ) -> bool:
        with self.tx() as db:
            result = db.execute(
                """INSERT INTO async_receipt_notification(
                       id, actor, session_id, work_kind, work_id, step, step_label, request_id, receipt_id, created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(actor, work_kind, work_id, receipt_id) DO NOTHING""",
                (
                    str(uuid4()),
                    actor,
                    str(session_id or ""),
                    kind,
                    order_id,
                    step,
                    str(step_label or step),
                    request_id,
                    receipt_id,
                    now(),
                ),
            )
            return result.rowcount == 1

    def async_receipt_notifications(self, actor: str, *, limit: int = 25) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                """SELECT id, session_id, work_kind, work_id, step, step_label, request_id, receipt_id, created_at
                   FROM async_receipt_notification
                   WHERE actor=? ORDER BY created_at DESC LIMIT ?""",
                (actor, int(limit)),
            ).fetchall()
        return [row_dict(r) for r in rows]

    def read_notification_ids(self, actor: str) -> set[str]:
        with self.tx(write=False) as db:
            rows = db.execute("SELECT item_id FROM notification_read WHERE actor = ?", (actor,)).fetchall()
        return {str(r[0]) for r in rows}

    def mark_notifications_read(self, actor: str, item_ids: list[str]) -> None:
        if not item_ids:
            return
        stamp = now()
        with self.tx() as db:
            for item_id in item_ids:
                db.execute(
                    "INSERT INTO notification_read(actor,item_id,read_at) VALUES(?, ?, ?) ON CONFLICT(actor,item_id) DO UPDATE SET read_at=excluded.read_at",
                    (actor, str(item_id), stamp),
                )

    def dismissed_notification_ids(self, actor: str) -> set[str]:
        with self.tx(write=False) as db:
            rows = db.execute("SELECT item_id FROM notification_dismissed WHERE actor = ?", (actor,)).fetchall()
        return {str(row[0]) for row in rows}

    def dismiss_notifications(self, actor: str, item_ids: list[str]) -> None:
        with self.tx() as db:
            db.executemany(
                "INSERT INTO notification_dismissed(actor, item_id, dismissed_at) VALUES(?, ?, ?) ON CONFLICT DO NOTHING",
                [(actor, item_id, now()) for item_id in item_ids],
            )

    def set_workspace(self, actor: str, session_id: str, workspace: str) -> None:
        self.require_session(actor, session_id)
        with self.tx() as db:
            db.execute(
                "UPDATE chat_session SET workspace = ?, updated_at = ? WHERE id = ? AND actor = ?",
                (workspace, now(), session_id, actor),
            )

    def maybe_autotitle(self, actor: str, session_id: str, user: str, assistant: str) -> None:
        from pulla.sessions.title import suggest_title

        item = self.get(actor, session_id, message_limit=0)
        if item.get("title_locked") or (item.get("source") or "chat") == "job":
            return
        current = (item.get("title") or "").strip()
        first = (user or "").strip()[:40]
        if current not in {"", "新会话", "新对话", first}:
            # Already something other than the first-message placeholder.
            if current != first:
                return
        title = suggest_title(user, assistant)
        if not title or title == current:
            return
        with self.tx() as db:
            db.execute(
                "UPDATE chat_session SET title = ?, updated_at = ? WHERE id = ? AND actor = ? AND title_locked = 0",
                (title, now(), session_id, actor),
            )


    def list_all_rows(self) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute("SELECT id, actor, workspace FROM chat_session").fetchall()
        return [row_dict(row) for row in rows]

    def update_workspace_path(self, session_id: str, workspace: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE chat_session SET workspace = ? WHERE id = ?", (workspace, session_id))

    def list_folders(self, actor: str) -> list[dict]:
        with self.tx(write=False) as db:
            rows = db.execute(
                "SELECT id, name, created_at FROM chat_folder WHERE actor = ? ORDER BY created_at",
                (actor,),
            ).fetchall()
        return [row_dict(row) for row in rows]

    def create_folder(self, actor: str, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("请填写分类名称")
        item = {"id": str(__import__("uuid").uuid4()), "actor": actor, "name": name, "created_at": now()}
        with self.tx() as db:
            db.execute(
                "INSERT INTO chat_folder(id, actor, name, created_at) VALUES (:id, :actor, :name, :created_at)",
                item,
            )
        return item

    def rename_folder(self, actor: str, folder_id: str, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("请填写分类名称")
        with self.tx() as db:
            row = db.execute("SELECT * FROM chat_folder WHERE id = ? AND actor = ?", (folder_id, actor)).fetchone()
            if not row:
                raise Missing("没有这个分类")
            db.execute("UPDATE chat_folder SET name = ? WHERE id = ?", (name, folder_id))
        return {**row_dict(row), "name": name}

    def delete_folder(self, actor: str, folder_id: str) -> dict:
        with self.tx() as db:
            row = db.execute("SELECT * FROM chat_folder WHERE id = ? AND actor = ?", (folder_id, actor)).fetchone()
            if not row:
                raise Missing("没有这个分类")
            db.execute("UPDATE chat_session SET folder_id = NULL WHERE actor = ? AND folder_id = ?", (actor, folder_id))
            db.execute("DELETE FROM chat_folder WHERE id = ?", (folder_id,))
        return {"ok": True, "id": folder_id}

    def set_classification(self, actor: str, session_id: str, *, folder_id=None, tags=None, model_preset=None) -> None:
        self.require_session(actor, session_id)
        fields = []
        values = []
        if folder_id is not None:
            fields.append("folder_id = ?")
            values.append(folder_id or None)
        if tags is not None:
            fields.append("tags = ?")
            values.append(json.dumps(list(tags), ensure_ascii=False))
        if model_preset is not None:
            fields.append("model_preset = ?")
            values.append(model_preset or None)
        if not fields:
            return
        fields.append("updated_at = ?")
        values.extend([now(), session_id, actor])
        with self.tx() as db:
            db.execute(
                f"UPDATE chat_session SET {', '.join(fields)} WHERE id = ? AND actor = ?",
                values,
            )

    def set_usage(self, actor: str, session_id: str, usage: dict) -> None:
        self.require_session(actor, session_id)
        with self.tx() as db:
            db.execute(
                "UPDATE chat_session SET usage = ? WHERE id = ? AND actor = ?",
                (json.dumps(usage, ensure_ascii=False), session_id, actor),
            )

    def step_guidance_seen(self, actor: str, session_id: str) -> dict[str, int]:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT step_guidance_seen FROM chat_session WHERE id = ? AND actor = ?",
                (session_id, actor),
            ).fetchone()
        if not row or not row["step_guidance_seen"]:
            return {}
        raw = load(row["step_guidance_seen"], {})
        return {str(k): int(v) for k, v in raw.items()} if isinstance(raw, dict) else {}

    def mark_step_guidance_seen(self, actor: str, session_id: str, key: str, epoch: int) -> None:
        with self.tx() as db:
            row = db.execute(
                "SELECT step_guidance_seen FROM chat_session WHERE id = ? AND actor = ?",
                (session_id, actor),
            ).fetchone()
            if not row:
                return
            current = load(row["step_guidance_seen"], {})
            if not isinstance(current, dict):
                current = {}
            if current.get(key) == int(epoch):
                return
            current[key] = int(epoch)
            db.execute(
                "UPDATE chat_session SET step_guidance_seen = ? WHERE id = ? AND actor = ?",
                (json.dumps(current, ensure_ascii=False), session_id, actor),
            )

    def clear_step_guidance_seen(self, actor: str, session_id: str, key: str | None = None) -> None:
        with self.tx() as db:
            if key is None:
                db.execute(
                    "UPDATE chat_session SET step_guidance_seen = NULL WHERE id = ? AND actor = ?",
                    (session_id, actor),
                )
                return
            row = db.execute(
                "SELECT step_guidance_seen FROM chat_session WHERE id = ? AND actor = ?",
                (session_id, actor),
            ).fetchone()
            if not row or not row["step_guidance_seen"]:
                return
            current = load(row["step_guidance_seen"], {})
            if isinstance(current, dict) and key in current:
                current.pop(key, None)
                db.execute(
                    "UPDATE chat_session SET step_guidance_seen = ? WHERE id = ? AND actor = ?",
                    (json.dumps(current, ensure_ascii=False), session_id, actor),
                )

    def known_context_limit(self, model_name: str = "", model_preset: str = "") -> int | None:
        """Return the latest SDK-reported context_limit previously observed for this model/preset."""
        with self.tx() as db:
            rows = db.execute(
                "SELECT model_preset, usage FROM chat_session WHERE usage IS NOT NULL ORDER BY updated_at DESC LIMIT 60",
            ).fetchall()
        fallback = None
        for row in rows:
            usage = load(row["usage"], None)
            if not isinstance(usage, dict):
                continue
            limit = usage.get("context_limit")
            if not isinstance(limit, (int, float)) or limit <= 0:
                continue
            verified = bool(usage.get("context_limit_verified")) or int(usage.get("turns") or 0) > 0
            if not verified:
                continue
            if model_name and usage.get("model") == model_name:
                return int(limit)
            if fallback is None and str(row["model_preset"] or "") == str(model_preset or ""):
                fallback = int(limit)
        return fallback
