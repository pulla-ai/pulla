"""Regression and E2E tests for SessionStore and cross-store schema migrations.

Covers in-place upgrades from v0.4.0 / v0.4.2, self-healing of damaged v0.4.3
databases (where v6 was shifted and v9 was already recorded without
``work_relay.model_note``), fresh installs, PostgreSQL upgrade parity,
end-to-end work-order confirmation/continuation relays on upgraded databases,
and an append-only registry guard across every store.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from pulla.auth import AccountStore, migrate_token_configs, migrate_tokens
from pulla.mcp.store import McpStore, add_connector_scope, separate_connector_sources
from pulla.persist import now, table_columns
from pulla.server.app import create_app
from pulla.sessions.store import (
    SessionStore,
    add_async_receipt_notifications,
    add_connector_studio,
    add_execution_settings,
    add_intended_template,
    add_step_guidance_seen,
    add_turn_timings,
    add_work_inbox,
    add_work_relay_model_note,
    repair_session_schema_v043,
)
from pulla.skills.store import SkillStore, _migrate_file_payloads, _migrate_work_kinds
from pulla.templates.access import Access
from pulla.templates.store import (
    TemplateStore,
    add_connector_runtime_options,
    add_personal_credential_fields,
    add_trial_diagnostics,
)
from pulla.work.declaration import load_pack
from pulla.work.store import Store, _async_dispatch_table, _async_dispatch_v045, _ledger_excerpts, _ledger_indexes


def _seed_legacy_sessions_db(
    db_path: Path,
    *,
    max_version: int,
    include_async_notifications: bool = False,
    legacy_session_id: str = "legacy-sess-1",
    legacy_workspace: str = "/tmp/legacy-ws",
) -> None:
    """Create an authentic pre-fix SQLite sessions database lacking work_relay.model_note.

    - max_version=7 -> v0.4.0 / v0.4.1 state (v1..v7 recorded)
    - max_version=8 -> v0.4.2 state (v1..v8 recorded, async_receipt_notification exists)
    - max_version=9 -> damaged v0.4.3 state (v1..v9 recorded, work_relay STILL lacks model_note)
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations("
            "module TEXT, version INTEGER, applied_at TEXT NOT NULL, PRIMARY KEY(module,version))"
        )
        # Run v1 base schema via a temporary SessionStore helper on the raw connection.
        bootstrap = SessionStore(db_path)
        bootstrap.initialize(conn)
        add_connector_studio(conn)
        add_execution_settings(conn)
        add_intended_template(conn)

        # Authentic v0.4.0–v0.4.2 add_work_inbox DDL: work_relay WITHOUT model_note.
        for field in ("work_queue", "work_suggestion"):
            if field not in table_columns(conn, "chat_session"):
                conn.execute(f"ALTER TABLE chat_session ADD COLUMN {field} TEXT")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS work_relay (
                session_id TEXT NOT NULL, actor TEXT NOT NULL, relay_id TEXT NOT NULL,
                kind TEXT NOT NULL, order_id TEXT NOT NULL, revision INTEGER NOT NULL,
                instruction TEXT NOT NULL, turn_id TEXT, created_at TEXT NOT NULL,
                PRIMARY KEY(session_id, actor, relay_id))"""
        )
        add_turn_timings(conn)
        add_step_guidance_seen(conn)
        if include_async_notifications:
            add_async_receipt_notifications(conn)

        stamp = now()
        for version in range(1, max_version + 1):
            conn.execute(
                "INSERT OR REPLACE INTO schema_migrations(module, version, applied_at) VALUES(?,?,?)",
                ("pulla.sessions.store", version, stamp),
            )

        # Seed existing session, message, and work_relay rows to verify zero data loss.
        conn.execute(
            """INSERT INTO chat_session(
                id, actor, kind, title, created_at, updated_at, workspace, source
            ) VALUES(?,?,?,?,?,?,?,?)""",
            (legacy_session_id, "alice", "chat", "历史月结会话", stamp, stamp, legacy_workspace, "chat"),
        )
        conn.execute(
            "INSERT INTO chat_message(session_id, seq, role, body, created_at) VALUES(?,?,?,?,?)",
            (legacy_session_id, 1, "user", json.dumps({"text": "请继续上月对账"}, ensure_ascii=False), stamp),
        )
        conn.execute(
            """INSERT INTO work_relay(
                session_id, actor, relay_id, kind, order_id, revision, instruction, turn_id, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (legacy_session_id, "alice", "ord-legacy:2:confirm", "finance_reconciliation", "ord-legacy", 2, "历史确认接续", "turn-legacy-1", stamp),
        )
        assert "model_note" not in table_columns(conn, "work_relay")
    finally:
        conn.close()


def _migration_versions(db_path: Path, module: str = "pulla.sessions.store") -> list[int]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT version FROM schema_migrations WHERE module=? ORDER BY version", (module,)
        ).fetchall()
        return [int(r[0]) for r in rows]
    finally:
        conn.close()


def _wait_turn_done(sessions, actor: str, sid: str, turn_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = sessions.store.get_turn(actor, sid, turn_id)
        if turn["status"] != "running":
            return turn
        time.sleep(0.02)
    raise AssertionError(f"turn {turn_id} did not finish within {timeout}s")


def test_upgrade_from_v040_adds_model_note_and_preserves_data(tmp_path: Path):
    db_path = tmp_path / "sessions_040.sqlite"
    _seed_legacy_sessions_db(db_path, max_version=7, include_async_notifications=False)

    store = SessionStore(db_path)
    legacy = store.get("alice", "legacy-sess-1")
    assert legacy["title"] == "历史月结会话"
    assert legacy["messages"][0]["body"]["text"] == "请继续上月对账"

    with store.tx(False) as db:
        assert "model_note" in table_columns(db, "work_relay")
        notif_cols = table_columns(db, "async_receipt_notification")
        assert {"id", "actor", "receipt_id", "request_id"} <= notif_cols

    existing_relay = store.work_relay("alice", "legacy-sess-1", key="ord-legacy:2:confirm")
    assert existing_relay is not None
    assert existing_relay["instruction"] == "历史确认接续"
    assert existing_relay["model_note"] == ""

    key = store.prepare_relay(
        "alice",
        "legacy-sess-1",
        {"order_id": "ord-legacy", "kind": "finance_reconciliation", "revision": 3},
        "submit",
        "已确认执行「关账过账」",
        model_note="receipt_id=rcpt_040",
    )
    saved = store.work_relay("alice", "legacy-sess-1", key=key)
    assert saved is not None
    assert saved["model_note"] == "receipt_id=rcpt_040"
    assert _migration_versions(db_path) == list(range(1, 11))


def test_upgrade_from_v042_adds_model_note_and_preserves_data(tmp_path: Path):
    db_path = tmp_path / "sessions_042.sqlite"
    _seed_legacy_sessions_db(db_path, max_version=8, include_async_notifications=True)

    store = SessionStore(db_path)
    assert store.get("alice", "legacy-sess-1")["title"] == "历史月结会话"
    with store.tx(False) as db:
        assert "model_note" in table_columns(db, "work_relay")

    key = store.prepare_relay(
        "alice",
        "legacy-sess-1",
        {"order_id": "ord-legacy", "kind": "finance_reconciliation", "revision": 4},
        "confirm",
        "已确认完成「试算简报」",
        model_note="请继续推进下一步",
    )
    assert store.work_relay("alice", "legacy-sess-1", key=key)["model_note"] == "请继续推进下一步"
    assert _migration_versions(db_path) == list(range(1, 11))


def test_damaged_v043_db_self_heals_idempotently(tmp_path: Path):
    db_path = tmp_path / "sessions_damaged_043.sqlite"
    # Damaged 0.4.3 DB: schema_migrations ALREADY recorded 1..9, yet model_note is missing!
    _seed_legacy_sessions_db(db_path, max_version=9, include_async_notifications=True)
    assert _migration_versions(db_path) == list(range(1, 10))

    # First restart after fix: v10 (repair_session_schema_v043) runs and heals work_relay.model_note.
    store = SessionStore(db_path)
    assert store.get("alice", "legacy-sess-1")["title"] == "历史月结会话"
    with store.tx(False) as db:
        assert "model_note" in table_columns(db, "work_relay")

    # Pre-existing relay preserved with empty default model_note.
    old_relay = store.work_relay("alice", "legacy-sess-1", key="ord-legacy:2:confirm")
    assert old_relay is not None and old_relay["model_note"] == ""

    # New relays with model_note work immediately.
    key = store.prepare_relay(
        "alice",
        "legacy-sess-1",
        {"order_id": "ord-heal", "kind": "finance_reconciliation", "revision": 5},
        "submit",
        "已确认执行「关账过账」",
        model_note="receipt_id=rcpt_healed",
    )
    assert store.work_relay("alice", "legacy-sess-1", key=key)["model_note"] == "receipt_id=rcpt_healed"
    assert _migration_versions(db_path) == list(range(1, 11))

    # Second restart + repeated direct repair call are completely idempotent and preserve data.
    reopened = SessionStore(db_path)
    assert reopened.work_relay("alice", "legacy-sess-1", key=key)["model_note"] == "receipt_id=rcpt_healed"
    with reopened.tx() as db:
        repair_session_schema_v043(db)
    assert reopened.work_relay("alice", "legacy-sess-1", key=key)["model_note"] == "receipt_id=rcpt_healed"


def test_fresh_install_initializes_complete_schema(tmp_path: Path):
    db_path = tmp_path / "fresh.sqlite"
    store = SessionStore(db_path)
    sid = store.create("alice", title="全新会话", workspace=str(tmp_path / "ws"))["id"]

    with store.tx(False) as db:
        assert {"session_id", "actor", "relay_id", "kind", "order_id", "revision", "instruction", "model_note", "turn_id", "created_at"} <= table_columns(db, "work_relay")
        assert {"work_queue", "work_suggestion", "step_guidance_seen", "connector_id", "intended_template_kind"} <= table_columns(db, "chat_session")
        assert {"id", "actor", "receipt_id"} <= table_columns(db, "async_receipt_notification")
        assert {"turn_id", "session_id", "measurements"} <= table_columns(db, "turn_timing")

    key = store.prepare_relay(
        "alice",
        sid,
        {"order_id": "ord-1", "kind": "finance_reconciliation", "revision": 1},
        "open",
        "已确认发起",
        model_note="请先检查账期快照",
    )
    assert store.work_relay("alice", sid, key=key)["model_note"] == "请先检查账期快照"
    assert _migration_versions(db_path) == list(range(1, 11))


def test_postgres_migration_path_heals_damaged_v043(tmp_path: Path):
    """Simulate DatabaseStore._migrate_postgres on a damaged 0.4.3 PostgreSQL DB (v1..v9 recorded, model_note missing)."""
    db_path = tmp_path / "pg_sim.sqlite"
    _seed_legacy_sessions_db(db_path, max_version=9, include_async_notifications=True)

    class FakePostgresConn:
        def __init__(self, path: Path):
            self.raw = sqlite3.connect(path, isolation_level=None)
            self.raw.row_factory = sqlite3.Row
            self.locked: list[str] = []
            self.committed = 0

        def begin(self, write: bool = False):
            self.raw.execute("BEGIN")

        def lock(self, name: str):
            self.locked.append(name)

        def commit(self):
            self.raw.commit()
            self.committed += 1

        def execute(self, sql: str, args=()):
            if "information_schema.columns" in sql:
                table = args[0]
                cols = [r[1] for r in self.raw.execute(f"PRAGMA table_info({table})")]
                return [(c,) for c in cols]
            return self.raw.execute(sql, args)

        def close(self):
            self.raw.close()

    fake_pg = FakePostgresConn(db_path)
    try:
        store = SessionStore(db_path)
        assert "model_note" not in table_columns(fake_pg, "work_relay")
        store._migrate_postgres(fake_pg, "")
        assert "pulla:schema" in fake_pg.locked
        assert "model_note" in table_columns(fake_pg, "work_relay")
        assert _migration_versions(db_path) == list(range(1, 11))

        # Re-running _migrate_postgres is a safe no-op.
        store._migrate_postgres(fake_pg, "")
        assert "model_note" in table_columns(fake_pg, "work_relay")
    finally:
        fake_pg.close()


@pytest.mark.parametrize(
    ("max_version", "include_async"),
    [(7, False), (9, True)],
    ids=["upgraded_v040", "healed_damaged_v043"],
)
def test_e2e_work_order_flow_on_upgraded_db(tmp_path: Path, monkeypatch, max_version: int, include_async: bool):
    """End-to-end verification on upgraded 0.4.0 and damaged 0.4.3 DBs:
    确认发起 -> 确认完成 -> 让助手继续办理 -> 确认执行 (and automatic assistant wake-up).
    """
    legacy_ws = tmp_path / "sessions" / "alice" / "legacy-sess-1"
    legacy_ws.mkdir(parents=True, exist_ok=True)
    _seed_legacy_sessions_db(
        tmp_path / "harness.sqlite",
        max_version=max_version,
        include_async_notifications=include_async,
        legacy_session_id="legacy-sess-1",
        legacy_workspace=str(legacy_ws),
    )

    app = create_app(
        tmp_path,
        access=Access(frozenset({"admin"})),
        environ={},
        include_starter_packs=True,
    )
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    sessions = app.state.harness.sessions

    woken: list[dict] = []

    class FakeAssistant:
        name = "local"

        def run(self, request, controller):
            woken.append({"text": request.text, "system_prompt": request.system_prompt})
            return {"text": f"已收到并继续处理：{request.text[:20]}", "runtime": "local"}

    monkeypatch.setattr(sessions, "_runtime", lambda credential: FakeAssistant())

    # Pre-existing 0.4.0 session data survived upgrade intact.
    legacy_res = alice.get("/api/sessions/legacy-sess-1")
    assert legacy_res.status_code == 200, legacy_res.text
    assert legacy_res.json()["title"] == "历史月结会话"

    # Start a new session and preview a finance_reconciliation order (contains both confirm + external action).
    sid = alice.post("/api/sessions", json={"title": "2026-11 月结测试"}).json()["id"]
    preview_res = alice.post(
        "/api/work/open/preview",
        json={
            "session_id": sid,
            "kind": "finance_reconciliation",
            "intent": "2026-11 财务对账与月结归档",
            "scope": {"period": "2026-11", "entity": "华东主体", "need_close_voucher": True},
        },
    )
    assert preview_res.status_code == 200, preview_res.text
    card_id = preview_res.json()["id"]

    # 1. 「确认发起」 -> HTTP 200, relay persisted & assistant woken.
    open_res = alice.post(
        "/api/work/open",
        json={
            "session_id": sid,
            "card_id": card_id,
            "relay": "已确认发起「财务对账与月结归档」",
            "model_note": "请先读取账期快照并推进流水勾稽。",
        },
    )
    assert open_res.status_code == 200, open_res.text
    opened = open_res.json()
    oid = opened["order_id"]
    assert opened.get("relay_id")
    assert opened.get("relay_turn_id")
    _wait_turn_done(sessions, "alice", sid, opened["relay_turn_id"])
    assert len(woken) == 1

    root = f"/api/work/finance_reconciliation/{oid}"

    # Adopt source_snapshot, deliver reconciliation, skip optional adjustments, deliver close_report (needs confirm).
    from receipt_support import capture_web
    opened = capture_web(alice, opened)
    snap_receipt = opened["steps"][0]["receipts"][-1]["receipt_id"]
    adopt_snap = alice.post(
        f"{root}/steps/source_snapshot/complete",
        json={"receipt_ids": [snap_receipt], "revision": opened["revision"], "summary": "已采纳上期账期快照"},
    )
    assert adopt_snap.status_code == 200, adopt_snap.text

    def _upload(content: bytes) -> str:
        up = alice.post(f"{root}/artifacts", content=content)
        assert up.status_code == 200, up.text
        return up.json()["sha256"]

    rec_res = alice.post(
        f"{root}/steps/reconciliation/deliver",
        json={
            "data": {"summary": "流水勾稽零差异"},
            "files": [
                {"filename": "reconciliation_diff.xlsx", "sha256": _upload(b"xlsx-diff")},
                {"filename": "diff_items.md", "sha256": _upload(b"# diff items\n")},
            ],
        },
    )
    assert rec_res.status_code == 200, rec_res.text

    skip_res = alice.post(
        f"{root}/steps/adjustments/skip",
        json={"reason": "本期无调整项", "revision": rec_res.json()["revision"]},
    )
    assert skip_res.status_code == 200, skip_res.text

    rep_res = alice.post(
        f"{root}/steps/close_report/deliver",
        json={
            "data": {"summary": "试算借贷平衡"},
            "files": [
                {"filename": "trial_balance.xlsx", "sha256": _upload(b"xlsx-tb")},
                {"filename": "month_end_report.md", "sha256": _upload(b"# month end\n")},
            ],
        },
    )
    assert rep_res.status_code == 200, rep_res.text
    rep_view = rep_res.json()

    # 2. 「确认完成」 -> HTTP 200, relay persisted & assistant woken.
    confirm_res = alice.post(
        f"{root}/confirm",
        json={
            "step": "close_report",
            "revision": rep_view["revision"],
            "session_id": sid,
            "relay": "已确认完成「试算简报」",
            "model_note": "请继续准备关账过账提案。",
        },
    )
    assert confirm_res.status_code == 200, confirm_res.text
    confirmed = confirm_res.json()
    assert confirmed.get("relay_id")
    assert confirmed.get("relay_turn_id")
    _wait_turn_done(sessions, "alice", sid, confirmed["relay_turn_id"])
    assert len(woken) == 2

    # 3. 「让助手继续办理」 -> HTTP 202 (no 500), writes work_relay with model_note & wakes assistant.
    cont_res = alice.post(
        f"/api/sessions/{sid}/messages",
        json={
            "text": "请继续办理「关账过账」",
            "continue_work": {
                "kind": "finance_reconciliation",
                "order_id": oid,
                "step": "post_close",
                "revision": confirmed["revision"],
                "request_id": "req_continue_001",
            },
        },
    )
    assert cont_res.status_code == 202, cont_res.text
    cont_turn_id = cont_res.json()["turn_id"]
    _wait_turn_done(sessions, "alice", sid, cont_turn_id)
    assert len(woken) == 3

    # 4. Prepare external action & 「确认执行」 -> HTTP 200, writes receipt_id into work_relay.model_note & auto-wakes assistant!
    prep_res = alice.post(
        f"{root}/actions/post_close/prepare",
        json={"proposal": {"entity": "华东主体", "period": "2026-11", "summary": "正式月结关账"}},
    )
    assert prep_res.status_code == 200, prep_res.text
    token = prep_res.json()["token"]

    submit_res = alice.post(
        f"{root}/actions/post_close/submit",
        json={
            "token": token,
            "session_id": sid,
            "relay": "已确认执行「关账过账」",
            "model_note": "请先读取本次外部回执并决定是否采纳完成本步骤。",
        },
    )
    assert submit_res.status_code == 200, submit_res.text
    submitted = submit_res.json()
    assert submitted.get("receipt") and submitted["receipt"].get("receipt_id")
    assert submitted.get("relay_id")
    assert submitted.get("relay_turn_id")
    _wait_turn_done(sessions, "alice", sid, submitted["relay_turn_id"])
    assert len(woken) == 4

    # Verify the stored work_relay carries model_note with receipt_id and the woken assistant received it.
    relay_row = sessions.store.work_relay("alice", sid, key=submitted["relay_id"])
    assert relay_row is not None
    assert f"receipt_id={submitted['receipt']['receipt_id']}" in relay_row["model_note"]
    assert submitted["receipt"]["receipt_id"] in woken[-1]["text"]


def test_work_store_async_dispatch_upgrade_from_v041_preserves_transaction(tmp_path: Path):
    """Upgrading a v0.4.1 work DB (versions 1..3) runs _async_dispatch_table (v4) atomically."""
    pack = load_pack(
        {
            "kind": "mini_work",
            "title": "极简成果流",
            "domain": "ops",
            "version": 1,
            "slots": [{"id": "s1", "kind": "delivery", "label": "交付", "description": "d", "expected_files": ["a.txt"]}],
            "routes": [{"id": "r1", "label": "r", "steps": ["s1"]}],
        }
    )
    db_path = tmp_path / "work" / "mini_work.sqlite"
    store_init = Store(db_path, pack)
    with store_init.tx() as db:
        # Roll DB back to v0.4.1 state: drop async_dispatch table and version 4 migration row.
        db.execute("DROP TABLE IF EXISTS async_dispatch")
        db.execute("DELETE FROM schema_migrations WHERE module='work' AND version >= 4")

    upgraded = Store(db_path, pack)
    with upgraded.tx(False) as db:
        assert {"dispatch_id", "work_id", "request", "closed_at", "pending_delivery_receipt_id"} <= table_columns(db, "async_dispatch")
    assert _migration_versions(db_path, module="work") == [1, 2, 3, 4, 5]


def test_all_stores_schema_upgrades_append_only_registry():
    """Guard against ever inserting or reordering historical migrations in any store."""
    assert SessionStore.schema_upgrades[:9] == (
        add_connector_studio,
        add_execution_settings,
        add_intended_template,
        add_work_inbox,
        add_turn_timings,
        add_step_guidance_seen,
        add_async_receipt_notifications,
        add_work_relay_model_note,
        repair_session_schema_v043,
    )
    assert Store.schema_upgrades[:4] == (
        _ledger_indexes,
        _ledger_excerpts,
        _async_dispatch_table,
        _async_dispatch_v045,
    )
    assert AccountStore.schema_upgrades[:2] == (
        migrate_tokens,
        migrate_token_configs,
    )
    assert McpStore.schema_upgrades[:2] == (
        add_connector_scope,
        separate_connector_sources,
    )
    assert TemplateStore.schema_upgrades[:3] == (
        add_personal_credential_fields,
        add_connector_runtime_options,
        add_trial_diagnostics,
    )
    assert SkillStore.schema_upgrades[:2] == (
        _migrate_file_payloads,
        _migrate_work_kinds,
    )
