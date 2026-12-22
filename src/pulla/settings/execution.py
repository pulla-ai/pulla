"""Session consent and account/enterprise execution preferences in the harness database."""

from contextlib import contextmanager

from pulla.persist import now, table_columns
from pulla.templates.access import Forbidden
from pulla.work.errors import Missing


PERSONAL_MODES = ("strict", "default", "permissive")
MODES = (*PERSONAL_MODES, "full_auto")


def add_execution_settings(db):
    cols = table_columns(db, "chat_session")
    for column in ("permission_level", "full_auto_accepted_at"):
        if column not in cols:
            db.execute(f"ALTER TABLE chat_session ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE TABLE IF NOT EXISTS chat_execution_preference (actor TEXT PRIMARY KEY, permission_level TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS chat_execution_policy (id INTEGER PRIMARY KEY, allow_full_auto INTEGER NOT NULL)")
    db.execute("INSERT INTO chat_execution_policy (id,allow_full_auto) VALUES (1,1) ON CONFLICT DO NOTHING")


def _valid_consent(consent):
    return (
        isinstance(consent, dict) and consent.get("terms_accepted") is True
        and type(consent.get("confirm_steps")) is int and consent["confirm_steps"] >= 2
    )


class ExecutionSettings:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _preferences(db, actor):
        row = db.execute(
            """SELECT COALESCE(p.permission_level,'default'), e.allow_full_auto, e.revision
               FROM chat_execution_policy e LEFT JOIN chat_execution_preference p ON p.actor=?
               WHERE e.id=1""", (actor,)
        ).fetchone()
        return {"default_permission_level": row[0], "allow_full_auto": bool(row[1]), "policy_revision": row[2]}

    def preferences(self, actor):
        with self.store.tx(False) as db:
            return self._preferences(db, actor)

    @staticmethod
    def _set_default(db, actor, mode):
        if mode not in PERSONAL_MODES:
            raise ValueError("个人默认模式仅支持逐步确认、标准或少打扰")
        db.execute(
            """INSERT INTO chat_execution_preference (actor,permission_level) VALUES (?,?)
               ON CONFLICT(actor) DO UPDATE SET permission_level=excluded.permission_level""", (actor, mode)
        )

    def set_default(self, actor, mode):
        with self.store.tx() as db:
            self._set_default(db, actor, mode)
            return self._preferences(db, actor)

    def set_enterprise(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("allow_full_auto 必须为布尔值")
        with self.store.tx() as db:
            db.execute("UPDATE chat_execution_policy SET allow_full_auto=?, revision=revision+? WHERE id=1 AND allow_full_auto<>?",
                       (int(enabled), int(not enabled), int(enabled)))
            if not enabled:
                db.execute("""UPDATE chat_session SET permission_level='default', full_auto_accepted_at=''
                              WHERE permission_level='full_auto'""")
        return {"allow_full_auto": enabled}

    def _session(self, db, actor, sid):
        row = db.execute("SELECT permission_level,full_auto_accepted_at FROM chat_session WHERE actor=? AND id=?",
                         (actor, sid)).fetchone()
        if row is None:
            raise Missing("没有这个会话")
        prefs = self._preferences(db, actor)
        mode, accepted = row
        effective = mode or prefs["default_permission_level"]
        if effective == "full_auto" and not (prefs["allow_full_auto"] and accepted):
            effective = "default"
        return {**prefs, "permission_level": mode, "effective_permission_level": effective, "full_auto_accepted_at": accepted}

    def session(self, actor, sid):
        with self.store.tx(False) as db:
            return self._session(db, actor, sid)

    @staticmethod
    def _check_consent(policy, consent):
        if not policy["allow_full_auto"]:
            raise Forbidden("企业管理员已关闭全自动执行")
        if not _valid_consent(consent):
            raise ValueError("开启全自动执行需要完成确认步骤并同意条款")
        if consent.get("policy_revision", policy["policy_revision"]) != policy["policy_revision"]:
            raise Forbidden("企业执行策略已更新，请重新确认全自动执行")

    def validate_draft(self, actor, consent):
        policy = self.preferences(actor)
        self._check_consent(policy, consent)
        return policy

    def switch(self, actor, sid, mode, consent=None, *, make_default=False):
        if mode not in ("", *MODES) or type(make_default) is not bool:
            raise ValueError("执行模式设置无效")
        with self.store.tx() as db:
            previous = self._session(db, actor, sid)
            accepted = ""
            if mode == "full_auto":
                self._check_consent(previous, consent)
                accepted = previous["full_auto_accepted_at"] or now()
            if make_default:
                self._set_default(db, actor, mode)
            db.execute("UPDATE chat_session SET permission_level=?, full_auto_accepted_at=? WHERE actor=? AND id=?",
                       (mode, accepted, actor, sid))
            return self._session(db, actor, sid)

    def turn_level(self, actor, sid, initial):
        current = self.session(actor, sid)
        mode = current["effective_permission_level"]
        if mode == "full_auto" and initial["full_auto_accepted_at"] != current["full_auto_accepted_at"]:
            mode = "default"
        return min(initial["effective_permission_level"], mode, key=MODES.index)

    @contextmanager
    def authorize_session_auto(self, actor, sid, turn_id, accepted_at):
        with self.store.tx() as db:
            active = db.execute(
                """SELECT 1 FROM chat_session s JOIN chat_turn t ON t.session_id=s.id AND t.actor=s.actor
                   JOIN chat_execution_policy p ON p.id=1
                   WHERE s.actor=? AND s.id=? AND t.id=? AND t.status='running'
                     AND s.permission_level='full_auto' AND s.full_auto_accepted_at=? AND p.allow_full_auto=1""",
                (actor, sid, turn_id, accepted_at),
            ).fetchone()
            yield bool(active and accepted_at)

    @contextmanager
    def authorize_dispatch(self, actor, sid, turn_id, kind, order_id, accepted_at):
        # Serialize revocation with the durable dispatch claim, never with external I/O.
        with self.store.tx() as db:
            active = db.execute(
                """SELECT 1 FROM chat_session s JOIN chat_turn t ON t.session_id=s.id AND t.actor=s.actor
                   JOIN chat_execution_policy p ON p.id=1
                   WHERE s.actor=? AND s.id=? AND t.id=? AND t.status='running' AND s.work_kind=? AND s.work_id=?
                     AND s.permission_level='full_auto' AND s.full_auto_accepted_at=? AND p.allow_full_auto=1""",
                (actor, sid, turn_id, kind, order_id, accepted_at),
            ).fetchone()
            yield bool(active and accepted_at)
