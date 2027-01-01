"""Persistent work orders. All transitions and their snapshots commit together.

This store knows about packs and the line engine. It does not know about any
Agent SDK or business-system client.
Core advancement actions are executed through the pack's handlers.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import PurePosixPath
import secrets
from uuid import uuid4

from pulla import blobs
from pulla.persist import parse_time, table_columns
from pulla.work import archive, connector_files, line, parameters, preview, view as policy
from pulla.work.outcome import archive_label
from pulla.work.errors import Conflict, Missing, OpeningConfirmationRequired, ModifiedReceipt, NotDispatched, StaleReceipt
from pulla.work.hashing import fingerprint, pack
from pulla.work.file_contract import describe_files, require_files, missing_files as _missing_expected_files
from pulla.work.pack import ActionResult, BusinessPack
from pulla.work.records import RecordStore, deletion_receipt, now

MAX_ARTIFACT = 64 * 1024**2
WEBHOOK_MAX_BODY_BYTES = 16 * 1024**2
ASYNC_INITIAL_POLL_SECONDS = 30
ASYNC_MAX_POLL_SECONDS = 180
ASYNC_TTL_SECONDS = 7 * 86400
ASYNC_MAX_WAKES = 20

ASYNC_DISPATCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS async_dispatch (
    dispatch_id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL,
    request TEXT NOT NULL,
    step TEXT NOT NULL,
    actor TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    handler_name TEXT NOT NULL DEFAULT '',
    capability_title TEXT NOT NULL DEFAULT '',
    callback_token_hash TEXT NOT NULL DEFAULT '',
    last_receipt_sha256 TEXT NOT NULL DEFAULT '',
    next_poll_at TEXT NOT NULL DEFAULT '',
    poll_interval INTEGER NOT NULL DEFAULT 30,
    expires_at TEXT NOT NULL DEFAULT '',
    wake_count INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    pending_delivery_receipt_id TEXT NOT NULL DEFAULT '',
    UNIQUE(work_id, request)
);
CREATE INDEX IF NOT EXISTS async_dispatch_open ON async_dispatch(closed_at, next_poll_at);
"""


class _RawReply:
    """Minimal receipt payload wrapper matching sealed_runner._Reply for webhook ingestion."""

    def __init__(self, raw, *, http_status=200, body=b"", mime="application/json", binary=False, truncated=False, source="webhook"):
        self.raw = raw
        self.http_status = http_status
        self.body = body
        self.mime = mime
        self.filename = None
        self.binary = binary
        self.truncated = truncated
        self.source = source


def _utc_now(now_dt: datetime | None = None) -> datetime:
    if now_dt is None:
        return datetime.now(UTC)
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=UTC)
    return now_dt.astimezone(UTC)


def _iso_after(seconds: int, *, base: datetime | None = None) -> str:
    return (_utc_now(base) + timedelta(seconds=seconds)).isoformat()


def _next_poll_interval(current: int | None) -> int:
    cur = max(ASYNC_INITIAL_POLL_SECONDS, int(current or ASYNC_INITIAL_POLL_SECONDS))
    return min(ASYNC_MAX_POLL_SECONDS, cur * 2 if cur < 60 else cur + 30)


def read_source(pack, doc, step, handler, proposal, *, blob_reader=None):
    """Capture without adopting a receipt or changing the order."""
    output = (step, pack.slot(step).expected_files)
    ctx = handler.blob_context(blob_reader, output=output) if hasattr(handler, "blob_context") else nullcontext()
    with ctx:
        data = handler.capture(doc, proposal) if proposal else handler.capture(doc)
    return {"captured_at": now(), "http_status": getattr(data, "http_status", None),
            **({"truncated": True, "stored_bytes": len(data.body)} if getattr(data, "truncated", False) else {}),
            **({"raw_encoding": "base64"} if getattr(data, "binary", False) else {}),
            **({"effective_inputs": data.effective_inputs} if hasattr(data, "effective_inputs") else {}),
            "evidence": getattr(data, "raw", data), "archived": False}


def _is_async_action_handler(handler) -> bool:
    spec = getattr(handler, "spec", None)
    if isinstance(spec, dict):
        return spec.get("kind") == "action" and spec.get("sync_receipt") is False
    return getattr(handler, "sync_receipt", True) is False


def _decode_pending_receipt_ids(raw: str | None) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                out: list[str] = []
                for item in parsed:
                    rid = str(item or "").strip()
                    if rid and rid not in out:
                        out.append(rid)
                return out
        except ValueError:
            pass
    return [text]


def _encode_pending_receipt_ids(receipt_ids: list[str]) -> str:
    clean: list[str] = []
    for item in receipt_ids:
        rid = str(item or "").strip()
        if rid and rid not in clean:
            clean.append(rid)
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))


def _append_pending_receipt_id(raw: str | None, receipt_id: str) -> str:
    ids = _decode_pending_receipt_ids(raw)
    rid = str(receipt_id or "").strip()
    if rid and rid not in ids:
        ids.append(rid)
    return _encode_pending_receipt_ids(ids)


def _reply_bytes_and_valid(data) -> tuple[bytes, str, bool]:
    raw = getattr(data, "raw", data)
    body = getattr(data, "body", None)
    if body is None:
        body = (raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)).encode()
    sha = hashlib.sha256(body).hexdigest()
    http_status = getattr(data, "http_status", None)
    if http_status is not None and not (200 <= int(http_status) < 300):
        return body, sha, False
    if getattr(data, "truncated", False):
        return body, sha, False
    if getattr(data, "source", None) == "mcp_sealed" and connector_files.mcp_error(raw):
        return body, sha, False
    return body, sha, True


def _decode_webhook_reply(raw_bytes: bytes, content_type: str = "application/json", *, http_status: int | None = 200, source: str = "webhook") -> _RawReply:
    from decimal import InvalidOperation
    from pulla.network import _json_number, _unique_object

    mime = (content_type or "").partition(";")[0].strip().lower()
    binary = False
    if not raw_bytes:
        raw: object = ""
        mime = mime or "application/octet-stream"
    elif not mime or mime.startswith("text/") or mime.endswith(("json", "xml", "javascript")):
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            binary = True
            raw = base64.b64encode(raw_bytes).decode("ascii")
            mime = mime or "application/octet-stream"
        else:
            if mime and not mime.endswith("json"):
                raw = text
            else:
                try:
                    value = json.loads(text, object_pairs_hook=_unique_object, parse_int=_json_number, parse_float=_json_number)
                    json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
                    raw = value
                    mime = mime or "application/json"
                except (ValueError, InvalidOperation, RecursionError):
                    raw = text
                    mime = mime or "text/plain"
    else:
        binary = True
        raw = base64.b64encode(raw_bytes).decode("ascii")
    return _RawReply(raw, http_status=http_status, body=raw_bytes, mime=mime, binary=binary, truncated=False, source=source)


def _ledger_indexes(db):
    if hasattr(db, "raw"):
        db.raw.execute("CREATE INDEX IF NOT EXISTS pulla_ledger_updated ON pulla_work_ledger_index(work_kind,updated DESC,id DESC)")
        db.raw.execute("""CREATE INDEX IF NOT EXISTS pulla_work_continues ON pulla_work
            (work_kind, (body::jsonb #>> '{origin,continues}')) WHERE body!='' AND body IS JSON""")
    else:
        db.execute("CREATE INDEX IF NOT EXISTS ledger_updated ON work_ledger_index(updated DESC,id DESC)")
        db.execute("""CREATE INDEX IF NOT EXISTS work_continues ON work(json_extract(body,'$.origin.continues'))
            WHERE body!='' AND json_valid(body)""")


def _ledger_excerpts(db):
    if hasattr(db, "raw"):
        from pulla.pg import initialize_work
        initialize_work(db, only="work_file_excerpt")
    else:
        from pulla.work.ledger import EXCERPT_SCHEMA
        db.execute(EXCERPT_SCHEMA)


def _async_dispatch_table(db):
    if hasattr(db, "raw"):
        from pulla.pg import initialize_work
        initialize_work(db, only="async_dispatch")
        db.raw.execute(
            "CREATE INDEX IF NOT EXISTS pulla_async_dispatch_open "
            "ON pulla_async_dispatch(work_kind, closed_at, next_poll_at)"
        )
    else:
        for stmt in ASYNC_DISPATCH_SCHEMA.split(";"):
            if stmt.strip():
                db.execute(stmt)


def _async_dispatch_v045(db):
    if hasattr(db, "raw"):
        from pulla.pg import initialize_work
        db.raw.execute(
            "ALTER TABLE pulla_async_dispatch "
            "ADD COLUMN IF NOT EXISTS pending_delivery_receipt_id text NOT NULL DEFAULT ''"
        )
        db.raw.execute(
            """DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_index i
                    JOIN pg_class c ON c.oid = i.indrelid
                    WHERE c.relname = 'pulla_async_dispatch'
                      AND pg_table_is_visible(c.oid)
                      AND i.indisunique
                      AND i.indisvalid
                      AND i.indpred IS NULL
                      AND i.indnkeyatts = 3
                      AND (
                          SELECT array_agg(a.attname::text ORDER BY a.attname)
                          FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
                          JOIN pg_attribute a
                            ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                          WHERE k.ord <= i.indnkeyatts
                      ) = ARRAY['request', 'work_id', 'work_kind']
                ) THEN
                    DELETE FROM pulla_async_dispatch a
                    USING (
                        SELECT ctid,
                               ROW_NUMBER() OVER (
                                   PARTITION BY work_kind, work_id, request
                                   ORDER BY (closed_at = '') DESC, created_at DESC, ctid DESC
                               ) AS rn
                        FROM pulla_async_dispatch
                    ) d
                    WHERE a.ctid = d.ctid AND d.rn > 1;
                    CREATE UNIQUE INDEX IF NOT EXISTS pulla_async_dispatch_work_req
                        ON pulla_async_dispatch(work_kind, work_id, request);
                END IF;
            END
            $$"""
        )
        initialize_work(db, only="async_dispatch")
    else:
        cols = table_columns(db, "async_dispatch")
        if "pending_delivery_receipt_id" not in cols:
            db.execute(
                "ALTER TABLE async_dispatch ADD COLUMN pending_delivery_receipt_id TEXT NOT NULL DEFAULT ''"
            )


class Store(RecordStore):
    schema_upgrades = (_ledger_indexes, _ledger_excerpts, _async_dispatch_table, _async_dispatch_v045)

    def __init__(self, path, pack: BusinessPack, registry=None, *, locations=None, public_base_url=None):
        super().__init__(path)
        self.locations = locations
        self.pack = pack
        self.registry = registry
        self.kind = pack.kind
        self.labels = pack.labels()
        self._public_base_url_fn = public_base_url

    def _public_base_url(self) -> str:
        if callable(self._public_base_url_fn):
            return str(self._public_base_url_fn() or "").strip().rstrip("/")
        return str(os.environ.get("PULLA_PUBLIC_BASE_URL") or "").strip().rstrip("/")

    def initialize(self, db):
        from pulla.work.ledger import SCHEMA, EXCERPT_SCHEMA, index_order
        super().initialize(db)
        with self._init_lock:
            if getattr(self, "_indexed", False):
                return
            db.executescript(SCHEMA)
            db.execute(EXCERPT_SCHEMA)
            db.executescript(ASYNC_DISPATCH_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            cols = table_columns(db, "work_ledger_index")
            migrated = False
            if "opening_indexed" not in cols:
                db.execute("ALTER TABLE work_ledger_index ADD COLUMN opening_indexed INTEGER NOT NULL DEFAULT 1")
                migrated = True
            if "subject" not in cols:
                db.execute("ALTER TABLE work_ledger_index ADD COLUMN subject TEXT DEFAULT ''")
                migrated = True
            if "reviewer" not in cols:
                db.execute("ALTER TABLE work_ledger_index ADD COLUMN reviewer TEXT DEFAULT ''")
                migrated = True
            if "viewers" not in cols:
                db.execute("ALTER TABLE work_ledger_index ADD COLUMN viewers TEXT DEFAULT '[]'")
                migrated = True
            query_sql = (
                "SELECT body,updated FROM work WHERE body != ''"
                if migrated
                else "SELECT body,updated FROM work WHERE body != '' AND id NOT IN (SELECT id FROM work_ledger_index)"
            )
            for raw, updated in db.execute(query_sql):
                doc = archive.read_document(db, raw)
                if not doc.get("deleted_at"):
                    index_order(db, doc, self.pack_for(doc), updated)
            db.commit()
            self._indexed = True

    def save(self, db, doc, kind, detail):
        from pulla.work.ledger import index_order
        # Clear live links together with the line revision; reverse references are
        # cleaned by WorkService and always checked against this authoritative link.
        affected = list(detail.get("cleared") or detail.get("left") or [])
        stage = detail.get("stage")
        if kind in {"slot_changed", "executed", "sub_order_reverted"} and stage in doc["line"]:
            affected += doc["line"][doc["line"].index(stage) + 1:]
        detached = self.detach_sub_orders(doc, dict.fromkeys(affected))
        if detached:
            detail = {**detail, "detached_sub_orders": [*detail.get("detached_sub_orders", []), *detached]}
        for step, receipts in doc.get("receipts", {}).items():
            selected = set(doc["slots"].get(step, {}).get("receipt_ids", ()))
            for receipt in receipts:
                receipt["adopted"] = receipt["receipt_id"] in selected
        if (
            not doc.get("pending")
            and line.current(doc) is None
            and kind in {"step_completed", "executed", "slot_changed", "user_confirmed", "step_closed", "skipped", "pending_resolved"}
        ):
            detail = {**detail, "goal_met": True}
        super().save(db, doc, kind, detail)
        index_order(db, doc, self.pack_for(doc), now())
        self._sync_async_dispatches(db, doc)

    def pack_for(self, doc=None) -> BusinessPack:
        """Use the version sealed into the order, so later template releases do not rewrite it."""
        version = (doc or {}).get("template_version")
        if self.registry is not None and version is not None:
            return self.registry.get(self.kind, version=version)
        return self.pack

    def labels_for(self, doc=None):
        return self.pack_for(doc).labels()

    def render(self, doc):
        return policy.view(doc, self.pack_for(doc))

    def rename(self, actor, order_id, subject, *, revision=None):
        subject = str(subject or "").strip()
        if not subject or len(subject) > 200:
            raise ValueError("成果标题请填写 1–200 个字")
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            if doc.get("subject") != subject:
                previous_revision = doc["revision"]
                doc["subject"] = subject
                self.save(db, doc, "renamed", {"subject": subject, "by": actor})
                # A display edit does not change the prepared business payload.
                db.execute("UPDATE line_review SET revision=? WHERE work_id=? AND revision=?",
                           (doc["revision"], order_id, previous_revision))
        return self.read_view(actor, order_id)

    @staticmethod
    def prior_executions(doc, step):
        completed = list({h.get("completed") or h.get("dispatched"): h for h in doc["history"]
                          if h.get("step") == step and (h.get("completed") or h.get("dispatched"))}.values())
        return {"count": len(completed), "summary": completed[-1].get("summary", ""),
                "at": completed[-1].get("at", "")} if completed else None

    @staticmethod
    def action_details(handler, doc, step, prepared, *, handler_name: str | None = None, multi_cap: bool = False):
        identity = handler.action_identity(doc, prepared) if hasattr(handler, "action_identity") else prepared
        fp_parts = [step, handler_name, identity] if (multi_cap and handler_name) else [step, identity]
        return {"action_fingerprint": fingerprint(fp_parts),
                "summary": " ".join(str(prepared.get("summary") or pack(identity)).split())[:200],
                **({"handler_name": handler_name} if handler_name else {})}

    @staticmethod
    def check_repeated_action(doc, step, details, *, allow_repeat: bool = False):
        if allow_repeat:
            return
        for entry in doc["history"]:
            if (entry.get("step") == step and (entry.get("completed") or entry.get("dispatched"))
                    and entry.get("action_fingerprint") == details["action_fingerprint"]):
                raise Conflict("本单已尝试发送完全相同的写入请求（上次摘要："
                               + entry.get("summary", "") + "），已拦截重复写入；如需补充，请修改内容后再提交。")

    def remember_success(self, db, doc, step, request, **extra):
        if any(h.get("completed") == request for h in doc["history"]):
            return
        dispatch = self._dispatch_record(db, doc["order_id"], request)
        details = {k: dispatch[k] for k in ("action_fingerprint", "summary", "confirmation_mode", "by") if k in dispatch}
        doc["history"].append({"step": step, "completed": request, "at": now(), **details, **extra})

    def record_reference(self, order_id: str, ref_type: str, ref_id: str, label: str = "") -> None:
        oid = str(order_id or "").strip()
        rtype = str(ref_type or "").strip()
        rid = str(ref_id or "").strip()
        if not oid or not rtype or not rid:
            return
        with self.tx() as db:
            db.execute(
                "INSERT INTO work_reference(work_id, ref_type, ref_id, label, at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(work_id, ref_type, ref_id) DO UPDATE SET label=excluded.label, at=excluded.at",
                (oid, rtype, rid, str(label or "")[:120], now()),
            )

    def references(self, order_id: str) -> list[dict]:
        oid = str(order_id or "").strip()
        if not oid:
            return []
        with self.tx(False) as db:
            rows = db.execute(
                "SELECT ref_type, ref_id, label, at FROM work_reference WHERE work_id=? ORDER BY at ASC",
                (oid,),
            ).fetchall()
        return [{"type": r[0], "id": r[1], "label": r[2] or "", "at": r[3] or ""} for r in rows]

    def remove_reference(self, order_id, ref_type, ref_id):
        with self.tx() as db:
            db.execute("DELETE FROM work_reference WHERE work_id=? AND ref_type=? AND ref_id=?",
                       (order_id, ref_type, ref_id))

    def parent_slot_references(self, order_id):
        return [tuple(r["id"].split(":", 2)) for r in self.references(order_id)
                if r["type"] == "parent_slot" and len(r["id"].split(":", 2)) == 3]

    @staticmethod
    def detach_sub_orders(doc, steps):
        links = doc.setdefault("sub_orders", {})
        return [{"step": step, **links.pop(step)} for step in steps if step in links]

    def bind_sub_order(self, actor, order_id, step, child_kind, child_order_id, *, mode="derived", attached_revision=None):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            line.require(doc, self.labels_for(doc), step)
            spec = self.pack_for(doc).slot(step)
            if spec.kind != "sub_order" or spec.sub_kind != child_kind or mode not in {"derived", "attached"}:
                raise Conflict("子工单模板与节点声明不一致")
            old = doc.get("sub_orders", {}).get(step)
            if old:
                if (old["kind"], old["order_id"], old["mode"]) == (child_kind, child_order_id, mode):
                    return self.render(doc)
                raise Conflict("此节点已绑定子工单，请先重做后再挂载")
            if line.current(doc) != step:
                raise Conflict("只能在当前待办节点派生或挂载子工单")
            link = {"kind": child_kind, "order_id": child_order_id, "mode": mode,
                    "attached_revision": attached_revision, "linked_by": actor, "linked_at": now()}
            doc.setdefault("sub_orders", {})[step] = link
            self.save(db, doc, "sub_order_linked", {"stage": step, **link})
            return self.render(doc)

    def complete_sub_order_slot(self, actor, order_id, step, *, child_kind, child_order_id,
                                child_revision, child_subject, mode, outcome, child_files, blob_loader):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            link = doc.get("sub_orders", {}).get(step) or {}
            if (link.get("kind"), link.get("order_id"), link.get("mode")) != (child_kind, child_order_id, mode):
                raise Conflict("子工单绑定已改变，请刷新工单")
            old = (doc["slots"].get(step) or {}).get("data", {}).get("sub_order") or {}
            if (old.get("kind"), old.get("order_id"), old.get("revision")) == (child_kind, child_order_id, child_revision):
                return self.render(doc)
            if mode == "attached" and child_revision != link.get("attached_revision"):
                raise Conflict("挂载修订不一致")
            files, names = [], set()
            for item in child_files:
                name = PurePosixPath(item["filename"]).name
                if name in names:
                    name = f"{item['from_step']}-{name}"
                base, suffix = name, 2
                while name in names:
                    name = f"{suffix}-{base}"
                    suffix += 1
                names.add(name)
                sha = self.store_bytes(db, doc, blob_loader(item["sha256"]))
                files.append({**item, "filename": name, "sha256": sha})
            summary = {"kind": child_kind, "order_id": child_order_id, "revision": child_revision,
                       "subject": child_subject, "mode": mode, "outcome": outcome,
                       "truncated": "early_close" in outcome["flags"],
                       "has_fallback": "fallback" in outcome["flags"] + outcome["child_flags"]}
            if not files:
                sha = self.store_bytes(db, doc, (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode())
                files = [{"filename": "sub_order_summary.json", "sha256": sha, "type": "application/json",
                          "generated_summary": True}]
            value = {"provenance": "sub_order", "files": files,
                     "recorded_at": now(), "recorded_revision": doc["revision"] + 1,
                     "data": {"summary": f"子工单「{child_subject}」{archive_label(outcome)}（修订 #{child_revision}）",
                              "sub_order": summary}}
            cleared = line.put(doc, self.labels_for(doc), step, value)
            detached = self.detach_sub_orders(doc, cleared)
            self.save(db, doc, "slot_changed", {"stage": step, "provenance": "sub_order", "slot_kind": "sub_order",
                      "fallback": False, "result": value["data"], "files": files, "cleared": cleared,
                      "detached_sub_orders": detached})
            return self.render(doc) | {"detached_sub_orders": detached}

    def uncomplete_sub_order_slot(self, actor, order_id, step, *, reason=""):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            if (doc.get("sub_orders", {}).get(step) or {}).get("mode") != "derived" or step not in doc["slots"]:
                return self.render(doc)
            line._frozen(doc, self.labels_for(doc))
            line.protect_downstream(doc, self.labels_for(doc), step)
            previous = doc["revision"]
            doc["history"].append({"step": step, "value": doc["slots"].pop(step)})
            doc["confirmed"].pop(step, None)
            cleared = line.clear_after(doc, step)
            detached = self.detach_sub_orders(doc, cleared)
            doc["last_cascade"] = {"revision": previous + 1, "prev_revision": previous, "step": step,
                                   "cleared": [step, *cleared], "action": "sub_order_reverted", "reason": reason}
            self.save(db, doc, "sub_order_reverted", {"stage": step, "cleared": cleared, "reason": reason,
                                                     "detached_sub_orders": detached})
            return self.render(doc) | {"detached_sub_orders": detached}

    def open(self, db, actor, request_id, intent, scope, origin, *, approved_goal=None, opening_pack=None):
        pack = opening_pack or self.pack
        for spec in pack.slots:
            if spec.kind != "sub_order":
                require_files(spec.expected_files, spec.label, published=True)
        signature = fingerprint([intent, scope, str((origin or {}).get("continues") or "")])
        row = db.execute(
            "SELECT body FROM work WHERE owner=? AND request=?", (actor, str(request_id))
        ).fetchone()
        if row:
            doc = archive.read_document(db, row[0])
            if doc.get("deleted_at") or signature != doc["request_signature"]:
                raise Conflict("同一开单请求已用于另一份委托或已删除")
            return self.render(doc) | {"origin": doc.get("origin")}
        if approved_goal != scope.get("goal"):
            raise OpeningConfirmationRequired()
        steps, _, _ = pack.path(scope)
        origin = dict(origin or {"kind": "external"})
        doc = dict(
            order_id=str(uuid4()),
            intent=intent,
            scope=scope,
            origin=origin,
            revision=0,
            kind=self.kind,
            goal=approved_goal,
            request_signature=signature,
            **line.new_order(steps, pack._chosen(scope).confirm, pack.action_ids(),
                             plan=pack.full_route(scope), optional=[s.id for s in pack.slots if s.optional]),
        )
        if pack.version is not None:
            doc["template_version"] = pack.version
        db.execute(
            "INSERT INTO work VALUES(?,?,?,?,?)",
            (doc["order_id"], actor, str(request_id), "", now()),
        )
        self.save(db, doc, "opened", {"intent": intent, "scope": scope, "origin": origin})
        if self.locations is not None:
            self.locations.opened(self.kind, doc["order_id"], actor, origin.get("continues"))
        return self.render(doc) | {"origin": origin}

    def store_bytes(self, db, doc, body: bytes, *, response=False):
        if not (0 if response else 1) <= len(body) <= MAX_ARTIFACT:
            raise ValueError("单份留档材料必须在 1 字节至 64 MiB 之间")
        sha = hashlib.sha256(body).hexdigest()
        db.execute(
            "INSERT INTO artifact VALUES(?,?,?) ON CONFLICT DO NOTHING", (doc["order_id"], sha, blobs.store(db, sha, body) if hasattr(db, "raw") else body)
        )
        return sha

    def _record_receipt(self, db, doc, step, data, *, pending=None, handler=None,
                        title="", reconciled_at=None, manual=False):
        """Append an immutable reply. Adoption belongs to the slot, never to this record."""
        source = pending or {}
        request = source.get("request", "")
        metadata = {"recorded_at": now(), "recorded_revision": doc["revision"] + 1}
        if request:
            revision = (source.get("dispatched_revision")
                        or self._dispatch_record(db, doc["order_id"], request).get("dispatched_revision"))
            if not revision:
                prior = next((r for r in doc.get("receipts", {}).get(step, ())
                              if r.get("request_id") == request), {})
                revision = prior.get("dispatched_revision") or prior.get("recorded_revision")
            if revision is not None:
                metadata["dispatched_revision"] = revision
        if source.get("sent_at"):
            metadata["sent_at"] = source["sent_at"]
        if reconciled_at:
            metadata["reconciled_at"] = reconciled_at
        spec = self.pack_for(doc).slot(step)
        handler = handler or source.get("handler_name") or spec.handler or ""
        pack_obj = self.pack_for(doc)
        bound = (pack_obj.action_handlers if request else pack_obj.capture_handlers)(step).get(handler)
        binding = getattr(bound, "spec", {}) or {}
        expected = spec.expected_files
        if len(expected) > 1 and binding.get("output_file") in expected:
            expected = [binding["output_file"]]
        if ref := binding.get("connector_tool"):
            metadata["connector_tool"] = ref
        raw = getattr(data, "raw", data)
        body = getattr(data, "body", None)
        if body is None:
            body = (raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)).encode()
        sha = self.store_bytes(db, doc, body, response=True)
        mime = getattr(data, "mime", "text/plain" if isinstance(raw, str) else "application/json")
        name = getattr(data, "filename", None)
        files = []
        # Only the declared adapter may issue attachments. HTTP JSON is opaque.
        driver = getattr(data, "source", None)
        if driver == "mcp_sealed":
            metadata.update(protocol="mcp", protocol_error=connector_files.mcp_error(raw))
        elif getattr(data, "http_status", None) is not None:
            metadata["protocol"] = "http"
        if driver in {"mcp_sealed", "python_isolated"} and isinstance(raw, dict):
            try:
                attachments = (connector_files.mcp_files(raw, expected, step)
                               if driver == "mcp_sealed" else raw.get("_files", []))
                files = connector_files.collect_files({"_files": attachments},
                                                      lambda b: self.store_bytes(db, doc, b))
            except (ValueError, TypeError, KeyError):
                files = []
        if not name:
            name = connector_files.download_name(_missing_expected_files(expected, files), step, mime)
        files = self._merge_files(files, [{"filename": name, "sha256": sha, "size": len(body), "type": mime}])
        receipt_id = "rcpt_" + uuid4().hex[:8]
        for f in files:
            f.update(handler=handler, receipt_id=receipt_id)
            f.setdefault("original_filename", f["filename"])
        entry = {
            "receipt_id": receipt_id, "kind": "action" if request else "capture",
            "handler": handler, "capability_title": title or source.get("capability_title") or handler,
            "request_id": request, "http_status": getattr(data, "http_status", None),
            "transport_status": "received", "adopted": False, "executed_at": None,
            "confirmation_mode": source.get("confirmation_mode", ""),
            "by": source.get("by") or doc.get("owner", ""), **metadata,
            "provenance": "manual_verified" if manual else "system_issued",
            "files": files, "raw_body": raw, "sha256": sha,
            **({"raw_encoding": "base64"} if getattr(data, "binary", False) else {}),
            **({"truncated": True, "stored_bytes": len(body)} if getattr(data, "truncated", False) else {}),
        }
        if not request:
            entry["captured_at"] = metadata["recorded_at"]
            if getattr(data, "effective_inputs", None) is not None:
                entry.update(effective_inputs=data.effective_inputs, field_sources=data.field_sources)
        doc.setdefault("receipts", {}).setdefault(step, []).append(entry)
        return entry

    @staticmethod
    def _selected(doc, step, ids):
        available = {r["receipt_id"]: r for r in doc.get("receipts", {}).get(step, ())
                     if r["transport_status"] == "received"}
        if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in available for i in ids)
                or len(ids) != len(set(ids))):
            raise Conflict("请引用本步骤已收到且不重复的 receipt_ids")
        return [available[i] for i in ids]

    @staticmethod
    def _stale_markers(doc, step, selected, confirmed, note):
        prior = doc["slots"].get(step) or {}
        old_ids = prior.get("stale_receipt_ids", []) if prior.get("_open") else []
        stale = [r["receipt_id"] for r in selected
                 if r["receipt_id"] not in old_ids and line.stale_receipt(doc, step, r)]
        if stale and confirmed is not True:
            raise StaleReceipt(step, stale, doc["step_baseline_revision"][step])
        replaced = [r["receipt_id"] for r in selected if r["receipt_id"] not in old_ids
                    and policy.newer_read(doc, step, r)]
        if replaced and confirmed is not True:
            raise Conflict(
                f"同一查询已有内容变化的新回执。沿用 {', '.join(replaced)} 请传 confirm_stale_receipt=true（可选附带 stale_receipt_note 说明用途）。"
            )
        stale.extend(i for i in replaced if i not in stale)
        if not (old_ids or stale):
            return {}
        notes = [prior.get("stale_receipt_note") if old_ids else "", str(note or "").strip() if stale else ""]
        return {"stale_receipt_adopted": True, "stale_receipt_ids": [*old_ids, *stale],
                "stale_receipt_note": " / ".join(filter(None, notes))}

    def _adopted_value(self, db, doc, step, selected, *, keep_open=False, summary=None,
                       confirm_stale_receipt=False, stale_receipt_note=""):
        markers = self._stale_markers(doc, step, selected, confirm_stale_receipt, stale_receipt_note)
        prior = doc["slots"].get(step) or {}
        prior = prior if prior.get("_open") else {}
        ids = list(prior.get("receipt_ids", ()))
        files = list(prior.get("files", ()))
        executions = list(prior.get("executions", ()))
        for r in selected:
            if r["receipt_id"] in ids:
                continue
            ids.append(r["receipt_id"])
            files = self._merge_files(files, [{**f, "handler": r["handler"], "receipt_id": r["receipt_id"],
                                               "original_filename": f.get("original_filename", f["filename"])}
                                              for f in r["files"]])
            executions.append({k: r[k] for k in ("receipt_id", "kind", "handler", "capability_title", "request_id",
                                                "confirmation_mode", "by", "recorded_at", "executed_at", "provenance",
                                                "files") if k in r} | {"status": "done"})
            if r["kind"] == "action":
                self.remember_success(db, doc, step, r["request_id"], receipt_id=r["receipt_id"],
                                      capability_title=r["capability_title"])
        # A scalar preview is meaningful only for a single original.
        adopted = [r for r in doc["receipts"][step] if r["receipt_id"] in ids]
        data, metadata = {}, {}
        if len(adopted) == 1:
            raw = adopted[0]["raw_body"]
            data = dict(raw) if isinstance(raw, dict) else {"result": raw}
            metadata = policy.evidence_metadata(adopted[0])
        value = {**markers, "data": data, "summary": str(summary if summary is not None else prior.get("summary", "")).strip(), "receipt_ids": ids, "files": files, "executions": executions,
                 **metadata, "recorded_revision": doc["revision"] + 1,
                 "provenance": "manual_verified" if any(e.get("provenance") == "manual_verified"
                                                        for e in executions) else "system_issued",
                 "receipt_modified": False,
                 "confirmation_mode": next((e["confirmation_mode"] for e in reversed(executions)
                                            if e.get("confirmation_mode")), "")}
        if keep_open:
            value["_open"] = True
        return value

    @staticmethod
    def _require_originals(spec, files):
        missing = _missing_expected_files(spec.expected_files, files)
        if missing:
            names = "、".join(f["filename"] for f in files) or "无"
            raise Conflict(f"本步收到的文件（{names}）仍缺少必交文件 {describe_files(missing)}。"
                           "请保留 receipt_ids，并补充文件一同结步。")

    def _adopt(self, db, doc, actor, step, selected, *, keep_open=False, summary=None, authorize_dispatch=None,
               supplemental=(), confirm_stale_receipt=False, stale_receipt_note=""):
        if line.current(doc) != step:
            raise Conflict("只能采纳当前待办步骤的回执")
        value = self._adopted_value(db, doc, step, selected, keep_open=keep_open, summary=summary,
                                    confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)
        if supplemental:
            value["files"] = self._merge_files(value["files"], [{**f, "file_source": "supplemental"} for f in supplemental])
        if not keep_open:
            self._require_originals(self.pack_for(doc).slot(step), value["files"])
        cleared = line.put(doc, self.labels_for(doc), step, value)
        if not keep_open:
            self._clear_step_auto(doc, step)
            if any(e.get("kind") == "action" for e in value["executions"]):
                doc["confirmed"][step] = actor
            elif authorize_dispatch and step in doc["needs_confirm"]:
                with authorize_dispatch() as authorized:
                    if authorized:
                        doc["confirmed"][step] = actor
                        value["confirmation_mode"] = "full_auto"
        write = next((r for r in reversed(selected) if r["kind"] == "action"), None)
        self.save(db, doc, "executed" if write else "slot_changed", {"stage": step, "by": actor, "cleared": cleared,
                  "fallback": False, **({"request": write["request_id"], "confirmation_mode": write["confirmation_mode"],
                                         "status": "adopted"} if write else {}),
                  "receipt_ids": value["receipt_ids"], "files": value["files"], "provenance": value["provenance"],
                  "slot_kind": self.pack_for(doc).slot(step).kind, "keep_open": keep_open})
        return self.render(doc) | {"cleared": cleared, "states": line.states(doc),
                                   "submitted_receipt": self._submission_receipt(doc, step)}

    @staticmethod
    def _submission_receipt(doc, step):
        """Capture the accepted evidence before releasing the mutation, not from a later view."""
        value = doc["slots"][step]
        revision = value.get("recorded_revision") or doc["revision"]
        return {
            "kind": doc["kind"], "order_id": doc["order_id"], "step": step,
            "revision": revision, "recorded_revision": revision,
            "provenance": value["provenance"],
            "files": [{key: f[key] for key in ("filename", "size", "sha256") if key in f}
                      for f in value["files"]],
        }

    @staticmethod
    def _check_revision(doc, revision):
        if revision is not None and (type(revision) is not int or revision != doc["revision"]):
            raise Conflict("工单已更新，请刷新核对最新修订后再提交")

    def put(self, actor, order_id, slot, data=None, files=None, uploads=None, *, revision=None, create_only=False,
            receipt_ids=None, confirm_modified_receipt=False, modification_note="", keep_open=False,
            confirm_stale_receipt=False, stale_receipt_note="", authorize_dispatch=None):
        files = list(files or [])
        provisional = (data or {}).get("provisional") is True
        note = str((data or {}).get("provisional_note") or "").strip()
        data = {key: str(value) for key, value in (data or {}).items() if key in {"summary", "source", "submitted_by"} and value}
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            pack_obj = self.pack_for(doc)
            labels = pack_obj.labels()
            line.require(doc, labels, slot)
            spec = pack_obj.slot(slot)
            if spec.kind == "sub_order":
                raise Conflict("子工单节点需通过派生子单完工或手动挂载已归档子单来完成")

            def save(body):
                return self.store_bytes(db, doc, body)

            stored = []
            for idx, raw_item in enumerate(files):
                if not isinstance(raw_item, dict):
                    raise ValueError(
                        f"files[{idx}] 必须是包含 filename 与 sha256 的对象；会话工作区内的文件请优先直接传 workspace_files"
                    )
                fn = str(raw_item.get("filename") or "").strip()
                sha = str(raw_item.get("sha256") or "").strip()
                if not fn or not sha:
                    missing_k = "、".join(k for k, v in (("filename", fn), ("sha256", sha)) if not v)
                    raise ValueError(
                        f"files[{idx}] 缺少 {missing_k}；会话工作区内的文件请优先直接传 workspace_files"
                    )
                stored.append({"filename": PurePosixPath(fn).name, "sha256": sha, "size": len(self.blob(db, doc, sha)),
                               **({"type": raw_item["type"]} if raw_item.get("type") else {})})
            for path, raw in (uploads or {}).items():
                stored.append(
                    dict(
                        filename=PurePosixPath(path).name,
                        sha256=save(raw),
                        size=len(raw),
                        type="application/octet-stream",
                    )
                )
            stored.sort(key=lambda f: f["filename"])
            seen_names: set[str] = set()
            dup_names: list[str] = []
            for item in stored:
                base = PurePosixPath(str(item.get("filename") or "")).name
                key = base.casefold()
                if key in seen_names:
                    if base not in dup_names:
                        dup_names.append(base)
                else:
                    seen_names.add(key)
            if dup_names:
                raise ValueError(
                    f"同一步骤不能重复提交同名文件（{'、'.join(dup_names)}），请提供不同的独立文件"
                )

            received = [r for r in doc.get("receipts", {}).get(slot, ()) if r["transport_status"] == "received"]
            selected = self._selected(doc, slot, receipt_ids) if receipt_ids is not None else []
            prior = doc["slots"].get(slot) or {}
            prior_ids = prior.get("receipt_ids", []) if prior.get("_open") else []
            if stored and received and not selected and not prior_ids:
                hashes = {f["sha256"] for f in stored}
                selected = [r for r in received if all(f["sha256"] in hashes for f in r["files"])]
                if len({r["sha256"] for r in selected}) < len(selected):
                    raise Conflict("多条原始回执内容相同，请明确传 receipt_ids 选择要采纳的回执")
            if selected or (prior_ids and stored):
                originals = [f for r in selected for f in r["files"]]
                if prior_ids:
                    originals.extend(prior["files"])
                names = {}
                for f in originals:
                    for name in (f["filename"], f.get("original_filename", f["filename"])):
                        names.setdefault(name.casefold(), set()).add(f["sha256"])
                extra = []
                for f in stored:
                    matching = names.get(f["filename"].casefold())
                    if matching and f["sha256"] not in matching:
                        break  # Same name, different bytes: a replacement needs confirmation.
                    if not matching:
                        extra.append(f)
                else:
                    return self._adopt(db, doc, actor, slot, selected, keep_open=keep_open, summary=data.get("summary"),
                                       supplemental=extra, authorize_dispatch=authorize_dispatch,
                                       confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)
            modified = bool(received and stored)
            if modified:
                markers = self._stale_markers(doc, slot, selected, confirm_stale_receipt, stale_receipt_note)
                if confirm_modified_receipt is not True:
                    raise ModifiedReceipt(slot, [r["receipt_id"] for r in received])
                if prior_ids:
                    stored = self._merge_files(stored, prior["files"])
                if receipt_ids:
                    for r in selected:
                        stored = self._merge_files(stored, r["files"])

            def read(sha):
                return self.blob(db, doc, sha)

            missing_files = _missing_expected_files(spec.expected_files, stored)
            if missing_files:
                received_names = [PurePosixPath(str(f.get("filename") or "")).name for f in stored if f.get("filename")]
                msg = f"还没放：{describe_files(missing_files)}"
                if received_names:
                    msg += f"（当前收到：{'、'.join(received_names)}）"
                raise ValueError(msg)
            if not stored:
                raise ValueError(
                    "此步骤需要至少 1 份交付原件，请提交对应文件（如 report.md 或 report）"
                )
            if pack_obj.normalize:
                data = pack_obj.normalize(doc, slot, data, stored, read, lambda value: save(pack(value).encode()))
            if provisional:
                if spec.kind != "delivery" or not note:
                    raise ValueError("仅普通文件交付可标为暂用，请填写待补说明")
                data = {**data, "provisional": True, "provisional_note": note}
            value = dict(data=data, files=stored, provenance="self_reported")
            if modified:
                value.update(**markers, provenance="modified_receipt", receipt_modified=True,
                             modification_note=str(modification_note or "").strip(),
                             original_receipt_ids=[r["receipt_id"] for r in received])
            old = doc["slots"].get(slot)
            if old and all(old.get(k) == v for k, v in value.items()):
                value = old  # resubmitting unchanged files must not invalidate later steps
            else:
                # Older clients may fill an empty step, but cannot replace accepted facts or a preview.
                if create_only and (old or slot in doc.get("skipped", {}) or db.execute(
                    "SELECT 1 FROM line_review WHERE work_id=? AND step=? AND revision=?",
                    (order_id, slot, doc["revision"]),
                ).fetchone()):
                    raise Conflict("该步骤已有交付或预览，请先读取工单，核对后传入当前 revision 再修改")
                value.update(recorded_at=now(), recorded_revision=doc["revision"] + 1)
            prev_rev = doc["revision"]
            self._clear_step_auto(doc)
            cleared = line.put(doc, labels, slot, value)
            detached = self.detach_sub_orders(doc, cleared)
            if cleared:
                doc["last_cascade"] = {
                    "revision": prev_rev + 1,
                    "prev_revision": prev_rev,
                    "step": slot,
                    "cleared": list(cleared),
                    "action": "slot_changed",
                    "reason": "",
                }
            if value != old:
                self.save(
                    db,
                    doc,
                    "slot_changed",
                    {
                        "stage": slot,
                        "result": data,
                        "files": stored,
                        "cleared": cleared,
                        "by": actor,
                        "source": data.get("source") if isinstance(data, dict) else None,
                        "provenance": value["provenance"],
                        "slot_kind": spec.kind,
                        "fallback": not modified and spec.kind in {"capture", "action"},
                        **{key: value[key] for key in ("receipt_modified", "original_receipt_ids", "modification_note")
                           if key in value},
                        "detached_sub_orders": detached,
                    },
                )
            return self.change_result(doc, cleared) | {
                "detached_sub_orders": detached, "submitted_receipt": self._submission_receipt(doc, slot),
            }

    def confirm(self, actor, order_id, stage, revision, *, authorize_dispatch=None):
        mode = "full_auto" if authorize_dispatch else "manual"
        grant = authorize_dispatch() if authorize_dispatch else nullcontext(True)
        with grant as authorized, self.tx() as db:
            if not authorized:
                return None
            doc = self.load(db, actor, order_id)
            line.require(doc, self.labels_for(doc), stage)
            if type(revision) is not int or revision != doc["revision"]:
                raise Conflict("卡上展示的内容已改变，请重新核对")
            reviewed = archive.document_at(db, doc, revision)
            if reviewed["slots"].get(stage) != doc["slots"].get(stage):
                raise Conflict("卡上展示的内容已改变，请重新核对")
            line.confirm(doc, self.labels_for(doc), stage, actor)
            if isinstance(doc["slots"].get(stage), dict):
                doc["slots"][stage] = {**doc["slots"][stage], "confirmation_mode": mode}
            self.save(db, doc, "user_confirmed", {"stage": stage, "by": actor, "confirmation_mode": mode})
            return self.render(doc)

    def skip(self, actor, order_id, step, reason=None, *, revision=None, allow_required=False):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            self._clear_step_auto(doc)
            required_override = step not in doc.get("optional", ())
            line.skip(doc, self.labels_for(doc), step, reason, allow_required=allow_required)
            detached = self.detach_sub_orders(doc, [step])
            event = {"stage": step, "reason": doc["skipped"][step], "by": actor}
            if required_override:
                event["required_override"] = True
            self.save(db, doc, "skipped", event)
            return self.render(doc) | {"detached_sub_orders": detached}

    def redo(self, actor, order_id, step, reason=None, *, rehearsal=False, revision=None):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            cleared_auto = self._clear_step_auto(doc)
            waiting = doc["pending"]
            prev_rev = doc["revision"]
            prev_baseline = dict(doc.get("step_baseline_revision") or {})
            cleared = line.redo(doc, self.labels_for(doc), step, rehearsal=rehearsal)
            detached = self.detach_sub_orders(doc, doc["line"][doc["line"].index(step):])
            if cleared:
                doc["last_cascade"] = {
                    "revision": prev_rev + 1,
                    "prev_revision": prev_rev,
                    "step": step,
                    "cleared": list(cleared),
                    "action": "redo",
                    "reason": str(reason or ""),
                }
            review = db.execute("DELETE FROM line_review WHERE work_id=? AND step=? AND revision=?",
                                (order_id,step,doc["revision"]))
            if (cleared or detached or waiting != doc["pending"] or review.rowcount or cleared_auto
                    or doc.get("step_baseline_revision") != prev_baseline):
                self.save(
                    db, doc, "redo", {"stage": step, "reason": reason, "cleared": cleared, "by": actor, "detached_sub_orders": detached}
                )
            return self.render(doc) | {"cleared": cleared, "detached_sub_orders": detached}

    def drop(self, actor, order_id, step, reason=None, *, revision=None):
        """This step and everything after it leave the line."""
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            self._clear_step_auto(doc)
            left = line.close_step(doc, self.labels_for(doc), step)
            detached = self.detach_sub_orders(doc, left)
            self.save(db, doc, "step_closed", {"stage": step, "reason": reason, "left": left})
            return self.render(doc) | {"cleared": left, "detached_sub_orders": detached}

    def restore(self, actor, order_id, step, reason=None, *, revision=None):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            back = line.restore_step(doc, self.labels_for(doc), step)
            self.save(db, doc, "step_restored", {"stage": step, "reason": reason, "back": back})
            return self.render(doc) | {"restored": back}

    def delete(self, actor, order_id):
        with self.tx() as db:
            doc = self.load(db, actor, order_id, include_deleted=True)
            if not doc.get("deleted_at"):
                if doc["pending"]:
                    line.require(doc, self.labels_for(doc), doc["pending"]["step"])
                doc.update(deleted_at=now(), deleted_revision=doc["revision"] + 1)
                self.save(db, doc, "deleted", {"by": actor})
            return deletion_receipt(doc)

    def read(self, actor, oid, step=None):
        with self.tx(False) as db:
            doc = self.load(db, actor, oid, access="read")
            if step:
                line.require(doc, self.labels_for(doc), step)
            return doc

    def read_view(self, actor, oid, revision=None):
        with self.tx(False) as db:
            doc, owner = self.load_with_owner(db, actor, oid)
            current_rev = doc["revision"]
            origin = doc.get("origin") or {}
            if revision is not None and int(revision) != current_rev:
                target_rev = int(revision)
                hist = archive.document_at(db, doc, target_rev)
                rendered = self.render(hist)
                policy.annotate_history(rendered, doc)
                rendered["owner"] = owner
                rendered["role"] = "owner"
                rendered["actions"] = {}
                rendered["preview"] = None
                rendered["historical"] = True
                rendered["can_write"] = False
                rendered["can_approve"] = False
                rendered["current_revision"] = current_rev
                if origin.get("continues"):
                    rendered["continues"] = {
                        "order_id": origin["continues"],
                        "kind": origin.get("continues_kind") or self.kind,
                    }
                return rendered
            rendered = self.render(doc)
            rendered["owner"] = owner
            rendered["role"] = "owner"
            rendered["historical"] = False
            rendered["can_write"] = True
            rendered["can_approve"] = True
            rendered["current_revision"] = current_rev
            if origin.get("kind") == "session" and origin.get("session_id"):
                rendered["origin_session_id"] = origin["session_id"]
            if origin.get("continues"):
                rendered["continues"] = {
                    "order_id": origin["continues"],
                    "kind": origin.get("continues_kind") or self.kind,
                }
            step = line.current(doc)
            if step and step in doc["actions"] and not doc["pending"]:
                row = db.execute("SELECT body FROM line_review WHERE work_id=? AND step=? AND revision=?",
                                 (oid, step, doc["revision"])).fetchone()
                if row:
                    rendered["preview"] = self.action_preview(doc, step, row[0])
                    next(s for s in rendered["steps"] if s["id"] == step)["waiting_confirm"] = True
            return rendered

    def artifact_filename(self, doc: dict, sha: str) -> str:
        for receipts in doc.get("receipts", {}).values():
            for r in receipts:
                for f in r["files"]:
                    if f["sha256"] == sha:
                        return f["filename"]
                if r["sha256"] == sha:
                    return "receipt.json"
        for slot in (doc.get("slots") or {}).values():
            if not isinstance(slot, dict):
                continue
            for item in slot.get("files") or ():
                if item.get("sha256") == sha:
                    return str(item.get("filename") or "")
            data = slot.get("data") or {}
            if not slot.get("receipt_ids") and isinstance(data, dict) and data.get("receipt_document") == sha:
                return "receipt.json"
        return ""

    def read_artifact_text(self, actor, oid, sha, *, offset=0, limit=32000, revision=None, sheet=0, **table):
        with self.tx(False) as db:
            doc = self.load(db, actor, oid, access="read")
            target = doc
            if revision is not None and int(revision) != doc["revision"]:
                target = archive.document_at(db, doc, int(revision))
                filename = self.artifact_filename(target, sha)
                if not filename:
                    from pulla.work.errors import Missing

                    raise Missing("该修订未记录此文件")
            else:
                filename = self.artifact_filename(doc, sha)
            page = archive.read_text_page(db, oid, sha, offset=offset, limit=limit, filename=filename, sheet=sheet, **table)
            page.update(revision=target["revision"], current_revision=doc["revision"])
            refs = [{"id": sid, "files": value.get("files", []), **policy.evidence_metadata(value)}
                    for sid, value in target["slots"].items()
                    if any(f.get("sha256") == sha for f in value.get("files", []))
                    or (not value.get("receipt_ids") and (value.get("data") or {}).get("receipt_document") == sha)]
            if target is not doc:
                policy.annotate_history({"steps": refs}, doc)
            page["sources"] = [{k: v for k, v in ref.items() if k != "files"} for ref in refs]
            return page

    def save_dialogue_snapshot(self, oid: str, title: str, items: list[dict]) -> None:
        with self.tx() as db:
            archive.save_dialogue(db, oid, title, items, now())

    def read_dialogue_snapshot(self, oid: str) -> dict | None:
        with self.tx(False) as db:
            return archive.read_dialogue(db, oid)

    def change_result(self, doc, cleared):
        rendered = self.render(doc)
        return {k: doc[k] for k in ("order_id", "revision")} | {
            "states": line.states(doc),
            "cleared": cleared,
            "next": rendered["next"],
            "goal_met": rendered["goal_met"],
            "outcome": rendered["outcome"],
        }

    def data(self, actor, oid, sha):
        with self.tx(False) as db:
            return self.blob(db, self.load(db, actor, oid, access="read"), sha)

    def put_artifact(self, actor, oid, body: bytes):
        with self.tx() as db:
            doc = self.load(db, actor, oid)
            if doc["pending"]:
                line.require(doc, self.labels_for(doc), doc["pending"]["step"])
            sha = self.store_bytes(db, doc, body)
            return {"order_id": doc["order_id"], "sha256": sha, "size": len(body)}

    def history(self, actor, oid, before=None, limit=50, step=None):
        with self.tx(False) as db:
            self.load(db, actor, oid, access="read")
            return self.events(db, oid, before=before, limit=limit, step=step)

    def same_inputs(self, doc, original, step):
        from pulla.work.pack import content as _content  # noqa: F401 — kept for pack authors

        def inputs(item):
            return {k: item["slots"].get(k) for k in item["line"][: item["line"].index(step) + 1]}

        if inputs(doc) != inputs(original):
            raise Conflict("卡上展示的内容已改变，请重新核对")

    _REVIEW_META_KEYS = ("_dispatch_fingerprint", "_handler_name", "_keep_open", "_allow_repeat", "_previous_values")

    @classmethod
    def unpack_review_meta(cls, raw) -> tuple[dict, str | None, dict]:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        if not isinstance(data, dict):
            return {}, None, {}
        saved_fp = data.get("_dispatch_fingerprint")
        meta = {
            "handler_name": data.get("_handler_name") or None,
            "keep_open": bool(data.get("_keep_open")),
            "allow_repeat": bool(data.get("_allow_repeat")),
            "previous_values": data.get("_previous_values"),
        }
        clean = {k: v for k, v in data.items() if k not in cls._REVIEW_META_KEYS}
        return clean, (str(saved_fp) if saved_fp is not None else None), meta

    @classmethod
    def unpack_review(cls, raw) -> tuple[dict, str | None]:
        clean, saved_fp, _ = cls.unpack_review_meta(raw)
        return clean, saved_fp

    def _preview_token(self, doc, step, prepared, *, handler=None, dispatch_fp=None, handler_name=None):
        if dispatch_fp is None and handler is not None and hasattr(handler, "dispatch_fingerprint"):
            dispatch_fp = handler.dispatch_fingerprint(doc, prepared)
        parts = [doc["order_id"], step, prepared, doc["revision"]]
        if dispatch_fp is not None:
            parts.append(dispatch_fp)
        pack_obj = self.pack_for(doc)
        if handler_name and len(pack_obj.action_handlers(step)) > 1:
            parts.append(handler_name)
        return fingerprint(parts)

    def remember_review(
        self, db, doc, step, result, *, dispatch_fp=None, handler_name=None, keep_open: bool = False, allow_repeat: bool = False
    ):
        stored_body = dict(result)
        if dispatch_fp is not None:
            stored_body["_dispatch_fingerprint"] = dispatch_fp
        if handler_name:
            stored_body["_handler_name"] = handler_name
        if keep_open:
            stored_body["_keep_open"] = True
        if allow_repeat:
            stored_body["_allow_repeat"] = True
        db.execute(
            "INSERT INTO line_review(work_id,step,revision,body) VALUES(?,?,?,?) ON CONFLICT(work_id,step) DO UPDATE SET revision=excluded.revision,body=excluded.body",
            (doc["order_id"], step, doc["revision"], pack(stored_body)),
        )
        return result

    def prepared_with_meta(self, db, doc, step):
        row = db.execute(
            "SELECT revision,body FROM line_review WHERE work_id=? AND step=?",
            (doc["order_id"], step),
        ).fetchone()
        if not row:
            raise Conflict("请先准备本次操作")
        if row[0] != doc["revision"]:
            raise Conflict("确认卡已更新，请重新准备")
        self.same_inputs(doc, archive.document_at(db, doc, row[0]), step)
        return self.unpack_review_meta(row[1])

    def prepared_with_fingerprint(self, db, doc, step):
        clean, saved_fp, _ = self.prepared_with_meta(db, doc, step)
        return clean, saved_fp

    def prepared(self, db, doc, step):
        return self.prepared_with_fingerprint(db, doc, step)[0]

    def _preload_inline_files(self, db, doc, handler):
        inline_files: dict[str, dict[str, bytes]] = {}
        if hasattr(handler, "_allowed_slot_set"):
            for sid in handler._allowed_slot_set():
                slot = (doc.get("slots") or {}).get(sid)
                if isinstance(slot, dict):
                    for f in slot.get("files") or ():
                        fn, sha = f.get("filename"), f.get("sha256")
                        if fn and sha:
                            inline_files.setdefault(sid, {})[fn] = self.blob(db, doc, sha)
        return inline_files

    @staticmethod
    def _merge_files(existing_files: list[dict], new_files: list[dict]) -> list[dict]:
        merged = [dict(f) for f in (existing_files or ()) if isinstance(f, dict)]
        seen_pairs = {(f.get("filename"), f.get("sha256"), f.get("receipt_id")) for f in merged}
        used_names = {f.get("filename") for f in merged if f.get("filename")}
        for raw in new_files or ():
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            pair = (item.get("filename"), item.get("sha256"), item.get("receipt_id"))
            if pair in seen_pairs:
                continue
            fname = str(item.get("filename") or "")
            if fname and fname in used_names:
                p = PurePosixPath(fname)
                stem, suffix = p.stem, p.suffix
                idx = 2
                cand = f"{stem}-{idx}{suffix}"
                while cand in used_names:
                    idx += 1
                    cand = f"{stem}-{idx}{suffix}"
                item.setdefault("original_filename", fname)
                item["filename"] = cand
                fname = cand
            if fname:
                used_names.add(fname)
            seen_pairs.add((item.get("filename"), item.get("sha256"), item.get("receipt_id")))
            merged.append(item)
        return merged

    def capture(self, actor, order_id, step, proposal=None, *, revision=None, handler_name=None,
                keep_open=None, reads=None):
        batch = reads is not None
        if batch:
            if (proposal is not None or handler_name or not isinstance(reads, list) or not 1 <= len(reads) <= 12
                    or any(not isinstance(r, dict) or not isinstance(r.get("handler"), str) or not r["handler"]
                           or not isinstance(r.get("proposal", {}), dict) for r in reads)):
                raise Conflict("reads 单独使用，请提供 1–12 组 handler 和可选 proposal")
        else:
            reads = [{"handler": handler_name, "proposal": proposal}]
        jobs = []
        with self.tx(False) as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            if line.current(doc) != step:
                raise Conflict("只能读取当前待办节点")
            pack_obj = self.pack_for(doc)
            line.require(doc, pack_obj.labels(), step)
            output = (step, pack_obj.slot(step).expected_files)
            for read in reads:
                name, handler = pack_obj.resolve_capture(step, read["handler"])
                if handler is None:
                    raise Conflict("此步骤不是由工单读取的事实")
                args = read.get("proposal") if hasattr(handler, "resolve_inputs") else None
                jobs.append((name, handler, args, self._preload_inline_files(db, doc, handler)))

        def fetch(job):
            _, handler, args, inline = job
            ctx = handler.blob_context(None, inline, output=output) if hasattr(handler, "blob_context") else nullcontext()
            with ctx:
                return handler.capture(doc, args) if args else handler.capture(doc)

        # No database connection or write handler enters the pool. Save at one revision.
        if batch:
            with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
                futures = [pool.submit(copy_context().run, fetch, job) for job in jobs]
        else:
            data = fetch(jobs[0])
        with self.tx() as db:
            fresh = self.load(db, actor, order_id)
            if fresh["revision"] != doc["revision"] or line.current(fresh) != step:
                raise Conflict("工单在读取期间已更新，请重新读取")
            results = []
            for index, (name, handler, args, _) in enumerate(jobs):
                if batch:
                    try:
                        data = futures[index].result()
                    except (Conflict, ValueError, OSError) as exc:
                        results.append({"handler": name, "error": str(exc)})
                        continue
                title = pack_obj.capability_title(step, name or "", handler)
                receipt = self._record_receipt(db, fresh, step, data, handler=name, title=title)
                receipt.update(self._matched_dispatch_revision(db, fresh, step, receipt.get("effective_inputs", args)))
                results.append({"handler": name, "receipt_id": receipt["receipt_id"]})
            ids = [item["receipt_id"] for item in results if "receipt_id" in item]
            if ids:
                self.save(db, fresh, "receipt_recorded", {"stage": step, "by": actor, "status": "received",
                          **({"receipt_ids": ids} if batch else {"handler_name": name, "receipt_id": ids[0]})})
            return self.render(fresh) | ({"read_results": results} if batch
                                         else {"receipt": policy.receipt_view(fresh, step, receipt)})

    def capture_in(self, db, doc, step, proposal=None, *, handler_name: str | None = None, keep_open: bool = False):
        pack_obj = self.pack_for(doc)
        resolved_name, handler = pack_obj.resolve_capture(step, handler_name)
        if handler is None:
            raise Conflict("此步骤不是由工单读取的事实")
        line.require(doc, pack_obj.labels(), step)
        ctx = handler.blob_context(lambda sha: self.blob(db, doc, sha), output=(step, pack_obj.slot(step).expected_files)) if hasattr(handler, "blob_context") else nullcontext()
        proposal = proposal if hasattr(handler, "resolve_inputs") else None
        with ctx:
            data = handler.capture(doc, proposal) if proposal else handler.capture(doc)
        cap_title = pack_obj.capability_title(step, resolved_name or "", handler)
        return self._save_captured(
            db, doc, step, data, proposal=proposal, handler_name=resolved_name, capability_title=cap_title
        )

    def _matched_dispatch_revision(self, db, doc, step, inputs):
        """Match only whole input values to writes from this step, never the reply."""
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, (dict, list)):
                for item in value.values() if isinstance(value, dict) else value:
                    yield from strings(item)

        values = set(strings(inputs))
        if not values:
            return {}
        writes = {r["request_id"]: r.get("dispatched_revision")
                  for r in doc["receipts"].get(step, ()) if r["kind"] == "action"}
        for entry in [doc.get("pending"), *doc.get("unresolved_receipts", ())]:
            if entry and entry["step"] == step:
                writes[entry["request"]] = entry.get("dispatched_revision")
        # A dispatch can outlive a wait without ever having a response.
        for event in doc["history"]:
            if event["step"] == step and event.get("dispatched") in values:
                writes.setdefault(event["dispatched"], None)
        matches = []
        for request in values.intersection(writes):
            revision = writes[request]
            if revision is None:
                revision = self._dispatch_record(db, doc["order_id"], request).get("dispatched_revision")
            if revision is not None:
                matches.append((revision, request))
        if not matches:
            return {}
        revision, request = min(matches)
        return {"dispatched_revision": revision, "related_request_id": request}

    def _save_captured(self, db, doc, step, data, *, proposal=None, handler_name=None, capability_title=""):
        receipt = self._record_receipt(db, doc, step, data, handler=handler_name, title=capability_title)
        receipt.update(self._matched_dispatch_revision(db, doc, step, receipt.get("effective_inputs", proposal)))
        self.save(db, doc, "receipt_recorded", {"stage": step, "receipt_id": receipt["receipt_id"],
                  "handler_name": handler_name, "by": receipt["by"], "status": "received"})
        return self.render(doc) | {"receipt": policy.receipt_view(doc, step, receipt)}

    def refresh_snapshot(self, actor, order_id, step, *, handler_name=None, receipt_id=None):
        """Re-read a bound source for comparison, without reopening or editing the order."""
        with self.tx(False) as db:
            doc = self.load(db, actor, order_id)
            pack_obj = self.pack_for(doc)
            slot = doc["slots"].get(step) or {}
            if slot.get("provenance") != "system_issued" or line.states(doc).get(step) != line.DONE:
                raise Conflict("只能复查本单已完成的系统读取步骤，请用 ReadWork 核对 step")
            if handler_name:
                handler_name, _ = pack_obj.resolve_capture(step, handler_name)
            sources = [r for r in parameters.adopted_replies(doc, step, handler_name)
                       if r["kind"] == "capture" and (not receipt_id or r["receipt_id"] == receipt_id)]
            if len(sources) > 1:
                raise Conflict("多份已采纳查询，请传 receipt_id 指定复查原件：" + "、".join(r["receipt_id"] for r in sources))
            if not sources and (slot.get("receipt_ids") or receipt_id):
                raise Conflict("找不到匹配的已采纳查询回执")
            original = sources[0] if sources else slot
            _, handler = pack_obj.resolve_capture(step, original.get("handler") or handler_name)
            if not handler:
                raise Conflict("本步骤没有可复查的读取能力")
            spec = getattr(handler, "spec", {})
            proposal = parameters.replay_proposal(spec, original)
            fresh = read_source(pack_obj, doc, step, handler, proposal, blob_reader=lambda sha: self.blob(db, doc, sha))
        return {**fresh, "step": step, "receipt_id": original.get("receipt_id"),
                "original": policy.evidence_metadata(original),
                "notice": "仅本次只读复查，原件和预览未变。若依据改变，先核实再办理。"}

    def current_snapshot(self, doc, step, *, handler_name: str | None = None):
        return preview.current_snapshot(self.pack_for(doc), doc, step, handler_name=handler_name)

    def action_preview(self, doc, step, prepared, *, dispatch_fp=None, handler_name=None, keep_open: bool = False):
        prepared, embedded_fp, embedded_meta = self.unpack_review_meta(prepared)
        handler_name = handler_name or embedded_meta.get("handler_name")
        keep_open = bool(keep_open or embedded_meta.get("keep_open"))
        pack_obj = self.pack_for(doc)
        resolved_name, handler = pack_obj.resolve_action(step, handler_name)
        source = preview.snapshot_slot(pack_obj, doc, step, handler_name=resolved_name) or {}
        labels = pack_obj.labels()
        raw_sources = prepared.get("field_sources") if isinstance(prepared, dict) else None
        parameter_sources = {}
        if isinstance(raw_sources, dict):
            for param_name, meta in raw_sources.items():
                if not isinstance(meta, dict):
                    continue
                entry = dict(meta)
                if entry.get("step"):
                    entry["step_label"] = labels.get(entry["step"], entry["step"])
                parameter_sources[param_name] = entry
        effective_fp = dispatch_fp if dispatch_fp is not None else embedded_fp
        result = {
            "step": step,
            "prepared": prepared,
            "target": preview.action_target(pack_obj, step, prepared, handler_name=resolved_name),
            "current_snapshot": source.get("data"),
            "snapshot_metadata": policy.evidence_metadata(source),
            "prior_executions": self.prior_executions(doc, step),
            "order_revision": doc["revision"],
            "token": self._preview_token(
                doc, step, prepared, handler=handler, dispatch_fp=effective_fp, handler_name=resolved_name
            ),
        }
        if resolved_name and len(pack_obj.slot(step).bound_capabilities()) > 1:
            result["handler"] = resolved_name
            result["capability_title"] = pack_obj.capability_title(step, resolved_name, handler)
        if keep_open:
            result["keep_open"] = True
        if embedded_meta.get("previous_values"):
            result["previous_values"] = embedded_meta["previous_values"]
        if parameter_sources:
            result["parameter_sources"] = parameter_sources
        return result

    def prepare_action(
        self,
        actor,
        order_id,
        step,
        proposal,
        *,
        editing_token=None,
        revision=None,
        handler_name: str | None = None,
        keep_open: bool | None = None,
        allow_repeat: bool = False,
    ):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            pack_obj = self.pack_for(doc)
            slot_spec = pack_obj.slot(step)
            if editing_token is not None and not handler_name:
                try:
                    _, _, prev_meta = self.prepared_with_meta(db, doc, step)
                    handler_name = prev_meta.get("handler_name")
                    if keep_open is None and prev_meta.get("keep_open"):
                        keep_open = True
                except Conflict:
                    pass
            resolved_name, handler = pack_obj.resolve_action(step, handler_name)
            if handler is None:
                raise Conflict("此步骤不是由工单执行的对外动作")
            line.require(doc, pack_obj.labels(), step)
            if line.current(doc) != step:
                raise Conflict("只能准备当前待办动作")
            previous = None
            if editing_token is not None and (editing_token or "param_schema" in getattr(handler, "spec", {})):
                previous, saved_fp, prev_meta = self.prepared_with_meta(db, doc, step)
                current_fp = handler.dispatch_fingerprint(doc, previous) if hasattr(handler, "dispatch_fingerprint") else None
                if saved_fp is not None and current_fp is not None and saved_fp != current_fp:
                    raise Conflict("目标系统配置已变更，原预览已失效，请重新生成预览并核对")
                if editing_token != self._preview_token(
                    doc, step, previous, handler=handler, dispatch_fp=saved_fp, handler_name=prev_meta.get("handler_name")
                ):
                    raise Conflict("确认卡与当前预览不同，请重新核对后修改")
            ctx = handler.blob_context(lambda sha: self.blob(db, doc, sha), output=(step, slot_spec.expected_files)) if hasattr(handler, "blob_context") else nullcontext()
            with ctx:
                prepared = handler.prepare(doc, dict(proposal or {}))
            dispatch_fp = handler.dispatch_fingerprint(doc, prepared) if hasattr(handler, "dispatch_fingerprint") else None
            multi_cap = len(slot_spec.bound_capabilities()) > 1
            sa = doc.get("step_auto")
            step_auto_on = isinstance(sa, dict) and sa.get("step") == step and sa.get("by") == actor
            stay_open = (multi_cap or step_auto_on) if keep_open is None else bool(keep_open)
            details = self.action_details(handler, doc, step, prepared, handler_name=resolved_name, multi_cap=multi_cap)
            try:
                self.check_repeated_action(doc, step, details, allow_repeat=allow_repeat)
            except Conflict:
                if self._clear_step_auto(doc, step):
                    self.save(db, doc, "step_auto_revoked", {"stage": step, "by": actor, "reason": "repeated_action_conflict"})
                    db.commit()
                raise
            self.save(db, doc, "action_prepared", {"stage": step, **({"handler_name": resolved_name} if multi_cap and resolved_name else {})})
            review = dict(prepared)
            if previous and prepared.get("editable"):
                before, after = previous.get("after", {}), prepared.get("after", {})
                # Preview metadata only. Never include prior values in the dispatched request.
                changed = {key: before[key] for key in prepared["editable"]
                           if key in before and key in after and before[key] != after[key]}
                if changed:
                    review["_previous_values"] = changed
            self.remember_review(
                db,
                doc,
                step,
                review,
                dispatch_fp=dispatch_fp,
                handler_name=resolved_name if multi_cap else None,
                keep_open=stay_open,
                allow_repeat=allow_repeat,
            )
            return {
                "order_id": doc["order_id"],
                "revision": doc["revision"],
                **self.action_preview(doc, step, review, dispatch_fp=dispatch_fp, handler_name=resolved_name, keep_open=stay_open),
            }

    @staticmethod
    def _clear_step_auto(doc: dict, step: str | None = None) -> bool:
        sa = doc.get("step_auto")
        if not isinstance(sa, dict):
            doc.pop("step_auto", None)
            return False
        if step is not None and sa.get("step") != step:
            return False
        doc.pop("step_auto", None)
        return True

    def is_step_auto(self, actor, order_id, step) -> bool:
        with self.tx(False) as db:
            doc = self.load(db, actor, order_id, access="read")
            sa = doc.get("step_auto")
            return bool(
                isinstance(sa, dict)
                and sa.get("step") == step
                and sa.get("by") == actor
                and line.current(doc) == step
                and not doc.get("pending")
            )

    def revoke_step_auto(self, actor, order_id, step, *, revision=None):
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            if self._clear_step_auto(doc, step):
                self.save(db, doc, "step_auto_revoked", {"stage": step, "by": actor})
            return self.render(doc)

    def submit_action(
        self,
        actor,
        order_id,
        step,
        *,
        token=None,
        user_confirmed=False,
        authorize_dispatch=None,
        keep_open: bool | None = None,
        auto_step: bool = False,
        step_auto_authorized: bool = False,
        session_id: str | None = None,
    ):
        """Keep the checked target stable across the transaction and the external call."""
        with ExitStack() as dispatch:
            return self._dispatch(
                dispatch,
                actor,
                order_id,
                step,
                token,
                user_confirmed,
                authorize_dispatch,
                keep_open=keep_open,
                auto_step=auto_step,
                step_auto_authorized=step_auto_authorized,
                session_id=session_id,
            )

    def _dispatch(
        self,
        dispatch,
        actor,
        order_id,
        step,
        token,
        user_confirmed,
        authorize_dispatch,
        *,
        keep_open: bool | None = None,
        auto_step: bool = False,
        step_auto_authorized: bool = False,
        session_id: str | None = None,
    ):
        if authorize_dispatch is None and not user_confirmed and not step_auto_authorized:
            raise Conflict("需要本人在确认卡上提交")
        if auto_step and not user_confirmed:
            raise Conflict("开启本步批量自动执行必须由本人在确认卡亲自点击确认")
        mode = (
            "full_auto"
            if authorize_dispatch
            else ("step_authorized" if (step_auto_authorized and not user_confirmed) else "manual")
        )
        confirmation = {"confirmation_mode": mode, "by": actor}
        grant = authorize_dispatch() if authorize_dispatch else nullcontext(True)
        with grant as authorized, self.tx() as db:
            if not authorized:
                return None  # The preview is still available for manual submission.
            doc = self.load(db, actor, order_id)
            if mode == "step_authorized":
                sa = doc.get("step_auto")
                if not (
                    isinstance(sa, dict)
                    and sa.get("step") == step
                    and sa.get("by") == actor
                    and line.current(doc) == step
                    and not doc.get("pending")
                ):
                    return None  # Revoked or left the step; fall back to manual preview card.
            pack_obj = self.pack_for(doc)
            slot_spec = pack_obj.slot(step)
            line.require(doc, pack_obj.labels(), step)
            prepared, saved_fp, review_meta = self.prepared_with_meta(db, doc, step)
            resolved_name, handler = pack_obj.resolve_action(step, review_meta.get("handler_name"))
            if handler is None:
                raise Conflict("此步骤不是由工单执行的对外动作")
            if hasattr(handler, "pin_dispatch"):
                dispatch.enter_context(handler.pin_dispatch())
            current_fp = handler.dispatch_fingerprint(doc, prepared) if hasattr(handler, "dispatch_fingerprint") else None
            if saved_fp is not None and current_fp is not None and saved_fp != current_fp:
                if self._clear_step_auto(doc, step):
                    self.save(db, doc, "step_auto_revoked", {"stage": step, "by": actor, "reason": "dispatch_fingerprint_changed"})
                    db.commit()
                raise Conflict("目标系统配置已变更，原预览已失效，请重新生成预览并核对")
            expected = self._preview_token(
                doc, step, prepared, handler=handler, dispatch_fp=current_fp, handler_name=resolved_name
            )
            if token != expected:
                raise Conflict("确认卡与当前预览不同，请重新准备")
            execute = handler.execute
            if hasattr(handler, "bind_execute"):
                execute = handler.bind_execute(doc)
            elif hasattr(handler, "check_environment"):
                handler.check_environment()
            multi_cap = len(slot_spec.bound_capabilities()) > 1
            if auto_step:
                stay_open = True
            elif mode == "step_authorized" and keep_open is None:
                stay_open = bool(review_meta.get("keep_open", True))
            else:
                stay_open = review_meta.get("keep_open", False) if keep_open is None else bool(keep_open)
            allow_repeat = bool(review_meta.get("allow_repeat"))
            details = self.action_details(handler, doc, step, prepared, handler_name=resolved_name, multi_cap=multi_cap)
            try:
                self.check_repeated_action(doc, step, details, allow_repeat=allow_repeat)
            except Conflict:
                if self._clear_step_auto(doc, step):
                    self.save(db, doc, "step_auto_revoked", {"stage": step, "by": actor, "reason": "repeated_action_conflict"})
                    db.commit()
                raise
            if auto_step:
                doc["step_auto"] = {"step": step, "by": actor, "at": now()}
            request = str(uuid4())
            line.begin(doc, pack_obj.labels(), step, request, sent_at=now())
            doc["pending"].update(confirmation, dispatched_revision=doc["revision"])
            if resolved_name:
                doc["pending"]["handler_name"] = resolved_name
                doc["pending"]["capability_title"] = pack_obj.capability_title(step, resolved_name, handler)
            if stay_open:
                doc["pending"]["keep_open"] = True
            reconcile_target = (
                handler.dispatch_target_summary(phase="reconcile")
                if hasattr(handler, "dispatch_target_summary")
                else None
            )
            dispatched = dict(doc["pending"])
            dispatch_meta = {"prepared": prepared, "dispatched_revision": doc["revision"], **details, **confirmation}
            if stay_open:
                dispatch_meta["keep_open"] = True
            if auto_step:
                dispatch_meta["step_auto_enabled"] = True
            if reconcile_target is not None:
                dispatch_meta["reconcile_target"] = reconcile_target
            is_async = _is_async_action_handler(handler)
            dispatch_id = ""
            raw_callback_token = ""
            callback_url = ""
            if is_async:
                effective_session_id = str(session_id or "").strip()
                if not effective_session_id:
                    origin = doc.get("origin") or {}
                    if origin.get("kind") in {"session", "sub_order"} and origin.get("session_id"):
                        effective_session_id = str(origin["session_id"]).strip()
                dispatch_id = "dsp_" + uuid4().hex
                raw_callback_token = secrets.token_urlsafe(32)
                callback_token_hash = hashlib.sha256(raw_callback_token.encode("utf-8")).hexdigest()
                public_base = self._public_base_url()
                if public_base:
                    callback_url = f"{public_base}/api/webhooks/work/{dispatch_id}?token={raw_callback_token}"
                dispatch_meta["dispatch_id"] = dispatch_id
                dispatch_meta["async_tracking"] = True
                if effective_session_id:
                    dispatch_meta["session_id"] = effective_session_id
                cap_title = pack_obj.capability_title(step, resolved_name or "", handler) if resolved_name else ""
                created_at = now()
                db.execute(
                    """INSERT INTO async_dispatch(
                        dispatch_id, work_id, request, step, actor, session_id, handler_name, capability_title,
                        callback_token_hash, last_receipt_sha256, next_poll_at, poll_interval, expires_at,
                        wake_count, closed_at, created_at, pending_delivery_receipt_id
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        dispatch_id,
                        doc["order_id"],
                        request,
                        step,
                        actor,
                        effective_session_id,
                        resolved_name or "",
                        cap_title,
                        callback_token_hash,
                        "",
                        _iso_after(ASYNC_INITIAL_POLL_SECONDS),
                        ASYNC_INITIAL_POLL_SECONDS,
                        _iso_after(ASYNC_TTL_SECONDS),
                        0,
                        "",
                        created_at,
                        "",
                    ),
                )
            db.execute(
                "INSERT INTO action_dispatch VALUES(?,?,?)",
                (doc["order_id"], request, pack(dispatch_meta)),
            )
            doc["history"].append({"step": step, "dispatched": request, "at": doc["pending"]["sent_at"], **details})
            self.save(
                db,
                doc,
                "sent",
                {
                    "stage": step,
                    "request": request,
                    **confirmation,
                    **({"handler_name": resolved_name} if resolved_name else {}),
                    **({"step_auto_enabled": True} if auto_step else {}),
                },
            )
            inline_files = self._preload_inline_files(db, doc, handler)
        # Persist the dispatch before making the external call. A timeout or process
        # failure leaves the original request available for read-only reconciliation.
        ctx = handler.blob_context(None, inline_files, output=(step, slot_spec.expected_files)) if hasattr(handler, "blob_context") else nullcontext()
        cb_ctx = (
            handler.callback_context(callback_url, raw_callback_token)
            if is_async and hasattr(handler, "callback_context")
            else nullcontext()
        )
        try:
            with ctx, cb_ctx:
                result = execute(doc, prepared, request)
        except NotDispatched:
            # Undo only this reservation. Unknown post-send failures retain the freeze.
            with self.tx() as db:
                fresh = self.load(db, actor, order_id)
                if (fresh.get("pending") or {}).get("request") == request:
                    fresh["pending"] = None
                    fresh["history"] = [h for h in fresh["history"] if h.get("dispatched") != request]
                    self._clear_step_auto(fresh, step)
                    db.execute("DELETE FROM action_dispatch WHERE work_id=? AND request=?", (order_id, request))
                    if is_async:
                        db.execute("DELETE FROM async_dispatch WHERE work_id=? AND request=?", (order_id, request))
                    self.save(db, fresh, "not_dispatched", {"stage": step, "request": request})
            raise
        except Exception:
            result = ActionResult("pending", request)
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            cur_pending = doc.get("pending") or {}
            if cur_pending.get("step") != step or cur_pending.get("request") != request:
                # A concurrent reconciliation may already have ended the wait. Append
                # this response without touching a newer request or an accepted slot.
                if result.has_response:
                    outcome = self._append_response(db, doc, step, dispatched, result, actor)
                else:
                    outcome = self.render(doc)
            else:
                outcome = self._apply_action(db, doc, step, request, result, by=actor)
            if is_async and isinstance(outcome, dict) and outcome.get("receipt"):
                initial_sha = str(outcome["receipt"].get("sha256") or "")
                if initial_sha:
                    db.execute(
                        "UPDATE async_dispatch SET last_receipt_sha256=? "
                        "WHERE dispatch_id=? AND last_receipt_sha256=''",
                        (initial_sha, dispatch_id),
                    )
            return outcome

    def complete_step(self, actor, order_id, step, *, summary: str | None = None, revision=None, authorize_dispatch=None,
                      receipt_ids=None, confirm_stale_receipt=False, stale_receipt_note="", files=None, uploads=None,
                      confirm_modified_receipt=False, modification_note=""):
        """Finish an open step or accept selected receipts together with any additional files."""
        if files or uploads:
            return self.put(actor, order_id, step, data={"summary": summary}, files=files, uploads=uploads,
                            receipt_ids=receipt_ids, revision=revision, authorize_dispatch=authorize_dispatch,
                            confirm_modified_receipt=confirm_modified_receipt, modification_note=modification_note,
                            confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            pack_obj = self.pack_for(doc)
            labels = pack_obj.labels()
            if line.current(doc) != step:
                raise Conflict("只能完成当前待办步骤")
            if receipt_ids is not None:
                line.require(doc, labels, step)
                return self._adopt(db, doc, actor, step, self._selected(doc, step, receipt_ids),
                                   summary=summary, authorize_dispatch=authorize_dispatch,
                                   confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)
            slot = doc["slots"].get(step)
            if not isinstance(slot, dict) or not slot.get("_open"):
                raise Conflict(f"「{labels[step]}」尚未执行任何外部能力，请先执行后再完成本步骤")
            self._require_originals(pack_obj.slot(step), slot["files"])
            cleared = line.complete_open(doc, labels, step)
            self._clear_step_auto(doc, step)
            sealed = doc["slots"][step]
            if summary:
                sealed["summary"] = str(summary).strip()
            if step in doc["actions"]:
                doc["confirmed"][step] = actor
                if "confirmation_mode" not in sealed:
                    sealed["confirmation_mode"] = "full_auto" if authorize_dispatch else "manual"
            elif authorize_dispatch and step in doc["needs_confirm"]:
                with authorize_dispatch() as authorized:
                    if authorized:
                        doc["confirmed"][step] = actor
                        sealed["confirmation_mode"] = "full_auto"
            self.save(
                db,
                doc,
                "step_completed",
                {
                    "stage": step,
                    "executions": len(sealed.get("executions") or ()),
                    "cleared": cleared,
                    "by": actor,
                },
            )
            return self.render(doc)

    def _dispatch_record(self, db, oid: str, req_id: str) -> dict:
        row = db.execute(
            "SELECT body FROM action_dispatch WHERE work_id=? AND request=?",
            (oid, req_id),
        ).fetchone()
        if not row:
            return {}
        try:
            body = json.loads(row[0])
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _reconcile_target_for(self, db, oid: str, req_id: str):
        return self._dispatch_record(db, oid, req_id).get("reconcile_target")

    def reconcile(self, actor, order_id, step, *, request_id: str | None = None):
        with self.tx(False) as db:
            doc = self.load(db, actor, order_id)
            pack_obj = self.pack_for(doc)
            pending = doc.get("pending")
            req_handler_name = None
            if pending and pending.get("step") == step and (not request_id or pending.get("request") == request_id):
                mode = "pending"
                target_req = str(pending["request"])
                req_handler_name = pending.get("handler_name")
            else:
                unresolved = doc.get("unresolved_receipts") or []
                if not request_id:
                    candidates = {r["request_id"]: r.get("capability_title") or r["handler"]
                                  for r in doc.get("receipts", {}).get(step, ()) if r["kind"] == "action"}
                    candidates.update({u["request"]: u.get("capability_title") or u.get("handler_name") or step
                                       for u in unresolved if u["step"] == step and u.get("status") == "unresolved"})
                    if len(candidates) > 1:
                        choices = "、".join(f"{key}（{title}）" for key, title in candidates.items())
                        raise Conflict(f"本步骤有多笔外部写入，请指定 request_id，可选 {choices}")
                    request_id = next(iter(candidates), None)
                entry = next(
                    (
                        u
                        for u in unresolved
                        if u.get("step") == step and (not request_id or u.get("request") == request_id)
                    ),
                    None,
                )
                if entry is None:
                    # Acknowledgements (including HTTP 202) can be followed up explicitly.
                    prior = next((r for r in reversed(doc.get("receipts", {}).get(step, ()))
                                  if r["kind"] == "action" and (not request_id or request_id == r["request_id"])), None)
                    if not prior or pending or line.current(doc) != step:
                        raise Conflict("没有等待核对的这次动作")
                    mode = "followup"
                    target_req, req_handler_name = prior["request_id"], prior["handler"]
                else:
                    if entry.get("status") != "unresolved":
                        return self.render(doc)
                    mode = "unresolved"
                    target_req = str(entry["request"])
                    req_handler_name = entry.get("handler_name")
            dispatch_rec = self._dispatch_record(db, doc["order_id"], target_req)
            req_handler_name = req_handler_name or dispatch_rec.get("handler_name")
            _, handler = pack_obj.resolve_action(step, req_handler_name)
            if handler is None:
                raise Conflict("此步骤不是由工单执行的对外动作")
            expected_files = pack_obj.slot(step).expected_files
            inline_files = self._preload_inline_files(db, doc, handler)
            reconcile_target = dispatch_rec.get("reconcile_target")
        blob_ctx = (
            handler.blob_context(None, inline_files, output=(step, expected_files))
            if hasattr(handler, "blob_context")
            else nullcontext()
        )
        target_ctx = (
            handler.reconcile_target_context(reconcile_target)
            if hasattr(handler, "reconcile_target_context")
            else nullcontext()
        )
        try:
            with blob_ctx, target_ctx:
                result = handler.reconcile(doc, target_req)
        except (TimeoutError, ConnectionError):
            result = ActionResult("pending", target_req)
        with self.tx() as db:
            fresh = self.load(db, actor, order_id)
            if mode == "followup":
                if not result.has_response:
                    raise Conflict("未收到新的只读核对结果，原回执仍然保留")
                source = {**prior, "request": target_req, "handler_name": req_handler_name}
                outcome = self._append_response(db, fresh, step, source, result, actor, reconciled_at=now())
            elif mode == "pending":
                cur_pending = fresh.get("pending")
                if not cur_pending or cur_pending.get("step") != step or str(cur_pending.get("request")) != target_req:
                    if result.has_response:
                        outcome = self._append_response(db, fresh, step, pending, result, actor, reconciled_at=now())
                    else:
                        outcome = self.render(fresh)
                else:
                    outcome = self._apply_action(db, fresh, step, target_req, result, by=actor, reconciled_at=now())
            else:
                unresolved = fresh.setdefault("unresolved_receipts", [])
                entry = next(
                    (u for u in unresolved if u.get("step") == step and str(u.get("request")) == target_req),
                    None,
                )
                if entry is None or entry.get("status") != "unresolved" or not result.has_response:
                    return self.render(fresh)
                receipt = self._record_receipt(db, fresh, step, result.data, pending=entry, reconciled_at=now())
                self._resolve_unresolved(entry, receipt)
                self.save(db, fresh, "reconciled_unresolved", {"stage": step, "request": target_req, "by": actor,
                          "status": "received", "receipt_id": receipt["receipt_id"]})
                outcome = self.render(fresh) | {"receipt": policy.receipt_view(fresh, step, receipt)}
            rcpt = outcome.get("receipt") if isinstance(outcome, dict) else None
            if rcpt and rcpt.get("sha256") and policy._is_valid_read_comparison(rcpt):
                db.execute(
                    "UPDATE async_dispatch SET last_receipt_sha256=? WHERE work_id=? AND request=? AND closed_at=''",
                    (rcpt["sha256"], order_id, target_req),
                )
            return outcome

    def resolve_pending(
        self, actor, order_id, step, *, outcome: str, note: str, request_id: str | None = None, revision=None
    ):
        """Explicit human verification of an external pending/unresolved action."""
        clean_outcome = str(outcome or "").strip()
        if clean_outcome not in {"confirmed_done", "confirmed_not_applied"}:
            raise ValueError("人工核实结论必须是 confirmed_done 或 confirmed_not_applied")
        clean_note = str(note or "").strip()
        if not clean_note:
            raise ValueError("请填写外部核实依据或说明")
        with self.tx() as db:
            doc = self.load(db, actor, order_id)
            self._check_revision(doc, revision)
            labels = self.labels_for(doc)
            pending = doc.get("pending")
            ts = now()
            if pending and pending.get("step") == step and (not request_id or pending.get("request") == request_id):
                req_id = str(pending["request"])
                record = {
                    "manual_resolution": clean_outcome,
                    "request": req_id,
                    "verified_by": actor,
                    "verified_at": ts,
                    "note": clean_note,
                }
                self._clear_step_auto(doc, step)
                doc.pop("wait_recorded", None)
                if clean_outcome == "confirmed_done":
                    receipt = self._record_receipt(db, doc, step, record, pending=pending, manual=True)
                    keep_open = bool(pending.get("keep_open"))
                    value = self._adopted_value(db, doc, step, [receipt], keep_open=keep_open)
                    if _missing_expected_files(self.pack_for(doc).slot(step).expected_files, value["files"]):
                        keep_open = True
                    cleared = line.finish(doc, labels, step, value, keep_open=keep_open)
                    if not keep_open:
                        doc["confirmed"][step] = pending.get("by") or actor
                else:
                    doc["pending"] = None
                    doc.pop("wait_recorded", None)
                    cleared = []
                    doc["history"].append({"step": step, "released": req_id, "manual_resolution": clean_outcome, "note": clean_note})
                self.save(
                    db,
                    doc,
                    "pending_resolved",
                    {
                        "stage": step,
                        "request": req_id,
                        "confirmation_mode": pending.get("confirmation_mode", "manual"), "dispatched_by": pending.get("by"),
                        "outcome": clean_outcome,
                        "note": clean_note,
                        "result": record,
                        "cleared": cleared,
                        "by": actor,
                    },
                )
                return self.render(doc)
            unresolved = doc.setdefault("unresolved_receipts", [])
            entry = next(
                (
                    u
                    for u in unresolved
                    if u.get("step") == step and (not request_id or u.get("request") == request_id)
                ),
                None,
            )
            if entry is None:
                raise Conflict("没有可登记核实结论的未决外部请求")
            if entry.get("status") != "unresolved":
                raise Conflict("该请求已收到外部回执或已人工核实，不能覆盖原记录")
            req_id = str(entry["request"])
            entry["status"] = "done" if clean_outcome == "confirmed_done" else "absent"
            entry["verified_by"] = actor
            entry["verified_at"] = ts
            entry["note"] = clean_note
            if clean_outcome == "confirmed_done":
                record = {
                    "manual_resolution": clean_outcome, "request": req_id,
                    "verified_by": actor, "verified_at": ts, "note": clean_note,
                }
                receipt = self._record_receipt(db, doc, step, record, pending=entry, manual=True)
                entry.update(receipt=record, files=receipt["files"], provenance="manual_verified",
                             receipt_id=receipt["receipt_id"], **policy.evidence_metadata(receipt))
                # Verification settles this request. Reusing it after a reset still requires explicit adoption.
                if step not in doc["line"] and not line.stale_receipt(doc, step, receipt):
                    doc["slots"][step] = self._adopted_value(db, doc, step, [receipt])
            self.save(
                db,
                doc,
                "pending_resolved",
                {
                    "stage": step,
                    "request": req_id,
                    "confirmation_mode": entry.get("confirmation_mode", "manual"), "dispatched_by": entry.get("by"),
                    "outcome": clean_outcome,
                    "note": clean_note,
                    "by": actor,
                },
            )
            return self.render(doc)

    @staticmethod
    def _resolve_unresolved(entry, receipt):
        entry.update(status="received", provenance=receipt["provenance"], checked_at=receipt["recorded_at"],
                     reconciled_at=receipt.get("reconciled_at") or receipt["recorded_at"],
                     receipt=receipt["raw_body"], files=receipt["files"], receipt_id=receipt["receipt_id"])

    def _append_response(self, db, doc, step, source, result, actor, *, reconciled_at=None):
        receipt = self._record_receipt(db, doc, step, result.data, pending=source, reconciled_at=reconciled_at)
        for entry in doc.get("unresolved_receipts", ()):
            if entry["step"] == step and entry["request"] == source["request"] and entry["status"] == "unresolved":
                self._resolve_unresolved(entry, receipt)
                break
        self.save(db, doc, "receipt_recorded", {"stage": step, "receipt_id": receipt["receipt_id"],
                  "request": source["request"], "by": actor, **policy.evidence_metadata(receipt)})
        return self.render(doc) | {"receipt": policy.receipt_view(doc, step, receipt), "submission_status": "received"}

    def _apply_action(self, db, doc, step, request, result: ActionResult, *, by: str | None = None, reconciled_at=None):
        pending = doc.get("pending") or {}
        if pending.get("step") != step or pending.get("request") != request:
            raise Conflict("该请求已关闭或已核对")
        detail = {"stage": step, "request": request, "by": pending.get("by") or by,
                  "confirmation_mode": pending.get("confirmation_mode", "manual")}
        # Only a transport with no response may leave the order frozen.
        if not result.has_response:
            if self._clear_step_auto(doc, step):
                self.save(db, doc, "step_auto_revoked", {**detail, "reason": "action_pending"})
            if reconciled_at:
                pending["reconciled_at"] = reconciled_at
            self.save(db, doc, "pending", {**detail, **policy.evidence_metadata(pending)})
            return self.render(doc) | {"submission_status": "pending"}
        receipt = self._record_receipt(db, doc, step, result.data, pending=pending, reconciled_at=reconciled_at)
        doc["pending"] = None
        doc.pop("wait_recorded", None)
        self.save(db, doc, "receipt_recorded", {**detail, "receipt_id": receipt["receipt_id"],
                  "handler_name": receipt["handler"], "http_status": receipt["http_status"],
                  **policy.evidence_metadata(receipt)})
        return self.render(doc) | {"receipt": policy.receipt_view(doc, step, receipt), "submission_status": "received"}

    # ---- async dispatch tracking & receipt ingestion ------------------------------------

    def _is_async_dispatch_on_live_step(self, db, doc: dict, step: str, request_id: str) -> bool:
        if doc.get("deleted_at"):
            return False
        if step not in doc.get("line", ()):
            return False
        if line.current(doc) != step or line.states(doc).get(step) != line.TODO:
            return False
        baseline = int((doc.get("step_baseline_revision") or {}).get(step, 0) or 0)
        if baseline > 0:
            drec = self._dispatch_record(db, doc["order_id"], request_id)
            dispatched_rev = int(drec.get("dispatched_revision") or 0)
            if dispatched_rev < baseline:
                return False
        for u in doc.get("unresolved_receipts") or ():
            if u.get("step") == step and str(u.get("request")) == request_id and u.get("status") != "unresolved":
                return False
        for h in doc.get("history") or ():
            if h.get("step") == step and h.get("released") == request_id:
                return False
        return True

    def _is_async_dispatch_active(self, db, doc: dict, step: str, request_id: str, row, *, at: datetime | None = None) -> bool:
        if not row or row["closed_at"]:
            return False
        if not self._is_async_dispatch_on_live_step(db, doc, step, request_id):
            return False
        if int(row["wake_count"] or 0) >= ASYNC_MAX_WAKES:
            return False
        expires = row["expires_at"]
        if expires:
            try:
                if _utc_now(at) >= parse_time(expires):
                    return False
            except ValueError:
                pass
        return True

    def _sync_async_dispatches(self, db, doc: dict) -> None:
        rows = db.execute(
            "SELECT dispatch_id, request, step, wake_count, expires_at, closed_at, pending_delivery_receipt_id "
            "FROM async_dispatch WHERE work_id=? AND (closed_at='' OR pending_delivery_receipt_id != '')",
            (doc["order_id"],),
        ).fetchall()
        if not rows:
            return
        stamp = now()
        for row in rows:
            if not self._is_async_dispatch_on_live_step(db, doc, row["step"], row["request"]):
                db.execute(
                    "UPDATE async_dispatch "
                    "SET closed_at=CASE WHEN closed_at='' THEN ? ELSE closed_at END, "
                    "pending_delivery_receipt_id='' WHERE dispatch_id=?",
                    (stamp, row["dispatch_id"]),
                )
            elif not row["closed_at"] and not self._is_async_dispatch_active(db, doc, row["step"], row["request"], row):
                db.execute(
                    "UPDATE async_dispatch SET closed_at=? WHERE dispatch_id=? AND closed_at=''",
                    (stamp, row["dispatch_id"]),
                )

    def get_async_dispatch(self, dispatch_id: str) -> dict | None:
        with self.tx(False) as db:
            row = db.execute("SELECT * FROM async_dispatch WHERE dispatch_id=?", (str(dispatch_id),)).fetchone()
        return dict(row) if row else None

    def get_async_dispatch_by_request(self, order_id: str, request_id: str) -> dict | None:
        with self.tx(False) as db:
            row = db.execute(
                "SELECT * FROM async_dispatch WHERE work_id=? AND request=?",
                (str(order_id), str(request_id)),
            ).fetchone()
        return dict(row) if row else None

    def list_due_async_dispatches(self, *, now_dt: datetime | None = None, limit: int = 50) -> list[dict]:
        cutoff = _utc_now(now_dt).isoformat()
        with self.tx(False) as db:
            rows = db.execute(
                "SELECT * FROM async_dispatch WHERE closed_at='' AND (next_poll_at='' OR next_poll_at <= ?) "
                "ORDER BY next_poll_at ASC LIMIT ?",
                (cutoff, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_pending_async_deliveries(self, *, limit: int | None = 50) -> list[dict]:
        corrections = []
        items: list[dict] = []
        with self.tx(False) as db:
            rows = db.execute(
                "SELECT dispatch_id, actor, session_id, work_id, step, request, pending_delivery_receipt_id "
                "FROM async_dispatch WHERE pending_delivery_receipt_id != '' ORDER BY created_at, dispatch_id"
            ).fetchall()
            for row in rows:
                if limit is not None and len(items) >= limit:
                    break
                actor, oid, step, request = row["actor"], row["work_id"], row["step"], row["request"]
                raw = row["pending_delivery_receipt_id"]
                try:
                    doc = self.load(db, actor, oid)
                except Missing:
                    doc = None
                live = doc is not None and self._is_async_dispatch_on_live_step(db, doc, step, request)
                if not live:
                    corrections.append(("", now(), row["dispatch_id"], raw))
                    continue
                # A step may contain several independent requests. Never pair a
                # receipt with another request when recovering an older queue.
                matching = {
                    r["receipt_id"] for r in doc.get("receipts", {}).get(step, ())
                    if r.get("request_id") == request and not line.stale_receipt(doc, step, r)
                }
                valid = [rid for rid in _decode_pending_receipt_ids(raw) if rid in matching]
                cleaned = _encode_pending_receipt_ids(valid)
                if cleaned != raw:
                    corrections.append((cleaned, "", row["dispatch_id"], raw))
                label = self.labels_for(doc).get(step, step)
                if limit is not None:
                    valid = valid[:limit - len(items)]
                for rid in valid:
                    items.append(dict(
                        dispatch_id=row["dispatch_id"], actor=actor, session_id=row["session_id"] or "",
                        kind=self.kind, order_id=oid, step=step, step_label=label,
                        request_id=request, receipt_id=rid,
                    ))
        if corrections:
            with self.tx() as db:
                for values in corrections:
                    # Skip the cleanup if a callback or another acknowledgement won the race.
                    db.execute(
                        "UPDATE async_dispatch SET pending_delivery_receipt_id=?, "
                        "closed_at=CASE WHEN closed_at='' THEN ? ELSE closed_at END "
                        "WHERE dispatch_id=? AND pending_delivery_receipt_id=?", values,
                    )
        return items

    def async_delivery_pending(self, dispatch_id: str, receipt_id: str) -> bool:
        row = self.get_async_dispatch(dispatch_id)
        return bool(row and receipt_id in _decode_pending_receipt_ids(row["pending_delivery_receipt_id"]))

    def mark_async_delivery_done(self, dispatch_id: str, receipt_id: str) -> bool:
        with self.tx() as db:
            row = db.execute(
                "SELECT pending_delivery_receipt_id FROM async_dispatch WHERE dispatch_id=?", (dispatch_id,),
            ).fetchone()
            ids = _decode_pending_receipt_ids(row[0]) if row else []
            if receipt_id not in ids:
                return False
            ids.remove(receipt_id)
            result = db.execute(
                "UPDATE async_dispatch SET pending_delivery_receipt_id=? "
                "WHERE dispatch_id=? AND pending_delivery_receipt_id=?",
                (_encode_pending_receipt_ids(ids), dispatch_id, row[0]),
            )
            return result.rowcount == 1

    def _async_source_meta(self, db, doc: dict, step: str, request_id: str, row) -> dict:
        pending = doc.get("pending")
        if isinstance(pending, dict) and pending.get("step") == step and str(pending.get("request")) == request_id:
            return dict(pending)
        drec = self._dispatch_record(db, doc["order_id"], request_id)
        prior = next(
            (r for r in reversed(doc.get("receipts", {}).get(step, ()))
             if r.get("kind") == "action" and r.get("request_id") == request_id),
            {},
        )
        return {
            "request": request_id,
            "handler_name": row["handler_name"] or prior.get("handler") or drec.get("handler_name") or "",
            "capability_title": row["capability_title"] or prior.get("capability_title") or "",
            "dispatched_revision": drec.get("dispatched_revision") or prior.get("dispatched_revision"),
            "sent_at": prior.get("sent_at") or row["created_at"],
            "confirmation_mode": drec.get("confirmation_mode") or prior.get("confirmation_mode") or "",
            "by": drec.get("by") or prior.get("by") or row["actor"] or doc.get("owner", ""),
        }

    def ingest_async_receipt(
        self,
        actor: str,
        order_id: str,
        step: str,
        request_id: str,
        raw_bytes: bytes,
        content_type: str = "application/json",
        *,
        dispatch_id: str | None = None,
        http_status: int | None = 200,
        source: str = "webhook",
        now_dt: datetime | None = None,
    ) -> dict:
        if len(raw_bytes) > WEBHOOK_MAX_BODY_BYTES:
            raise ValueError("回调内容超过 16 MiB 上限")
        reply = _decode_webhook_reply(raw_bytes, content_type, http_status=http_status, source=source)
        new_sha = hashlib.sha256(raw_bytes).hexdigest()
        stamp = _utc_now(now_dt).isoformat()
        with self.tx() as db:
            if dispatch_id:
                row = db.execute("SELECT * FROM async_dispatch WHERE dispatch_id=?", (str(dispatch_id),)).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM async_dispatch WHERE work_id=? AND request=?",
                    (str(order_id), str(request_id)),
                ).fetchone()
            if (not row or row["closed_at"] or row["actor"] != actor or row["work_id"] != order_id
                    or row["step"] != step or row["request"] != request_id):
                return {"ok": False, "active": False, "recorded": False}
            try:
                doc = self.load(db, actor, order_id)
            except Missing:
                db.execute(
                    "UPDATE async_dispatch SET closed_at=?, pending_delivery_receipt_id='' "
                    "WHERE dispatch_id=? AND closed_at=''",
                    (stamp, row["dispatch_id"]),
                )
                return {"ok": False, "active": False, "recorded": False}
            if not self._is_async_dispatch_active(db, doc, step, request_id, row, at=now_dt):
                if not self._is_async_dispatch_on_live_step(db, doc, step, request_id):
                    db.execute(
                        "UPDATE async_dispatch SET closed_at=?, pending_delivery_receipt_id='' "
                        "WHERE dispatch_id=? AND closed_at=''",
                        (stamp, row["dispatch_id"]),
                    )
                else:
                    db.execute(
                        "UPDATE async_dispatch SET closed_at=? WHERE dispatch_id=? AND closed_at=''",
                        (stamp, row["dispatch_id"]),
                    )
                return {"ok": False, "active": False, "recorded": False}
            if new_sha == row["last_receipt_sha256"]:
                return {"ok": True, "active": True, "recorded": False, "deduped": True, "sha256": new_sha}
            result = ActionResult("received", request_id, reply)
            outcome = self._record_async_reply(db, doc, row, result, new_sha, now_dt)
            return {"ok": True, "active": True, **outcome}

    def _record_async_reply(self, db, doc, row, result, sha, now_dt):
        """Store the original and its delivery marker together for both transports."""
        actor, step, request = row["actor"], row["step"], row["request"]
        stamp = _utc_now(now_dt).isoformat()
        pending = doc.get("pending") or {}
        if pending.get("step") == step and pending.get("request") == request:
            outcome = self._apply_action(db, doc, step, request, result, by=actor, reconciled_at=stamp)
        else:
            meta = self._async_source_meta(db, doc, step, request, row)
            outcome = self._append_response(db, doc, step, meta, result, actor, reconciled_at=stamp)
        receipt = outcome["receipt"]
        wakes = int(row["wake_count"] or 0) + 1
        queue = _append_pending_receipt_id(row["pending_delivery_receipt_id"], receipt["receipt_id"])
        db.execute(
            "UPDATE async_dispatch SET last_receipt_sha256=?, wake_count=?, poll_interval=?, next_poll_at=?, "
            "closed_at=?, pending_delivery_receipt_id=? WHERE dispatch_id=?",
            (sha, wakes, ASYNC_INITIAL_POLL_SECONDS, _iso_after(ASYNC_INITIAL_POLL_SECONDS, base=now_dt),
             stamp if wakes >= ASYNC_MAX_WAKES else "", queue, row["dispatch_id"]),
        )
        return {
            "recorded": True, "dispatch_id": row["dispatch_id"], "receipt": receipt,
            "receipt_id": receipt["receipt_id"], "sha256": sha, "actor": actor,
            "session_id": row["session_id"] or "", "kind": self.kind, "order_id": row["work_id"],
            "step": step, "step_label": self.labels_for(doc).get(step, step), "request_id": request,
        }

    def prepare_async_poll(self, dispatch_id: str, *, now_dt: datetime | None = None) -> dict | None:
        """Read-only phase of background async reconcile; closes inactive/expired rows."""
        stamp = _utc_now(now_dt).isoformat()
        with self.tx(False) as db:
            row = db.execute("SELECT * FROM async_dispatch WHERE dispatch_id=?", (str(dispatch_id),)).fetchone()
            if not row or row["closed_at"]:
                return None
            row_dict = dict(row)
            actor, order_id, step, req_id = row_dict["actor"], row_dict["work_id"], row_dict["step"], row_dict["request"]
            try:
                doc = self.load(db, actor, order_id)
            except Missing:
                doc = None
            on_live = doc is not None and self._is_async_dispatch_on_live_step(db, doc, step, req_id)
            active = on_live and self._is_async_dispatch_active(db, doc, step, req_id, row_dict, at=now_dt)
            if active:
                pack_obj = self.pack_for(doc)
                drec = self._dispatch_record(db, order_id, req_id)
                handler_name = row_dict["handler_name"] or drec.get("handler_name")
                _, handler = pack_obj.resolve_action(step, handler_name)
                if handler is None:
                    active = False
                else:
                    return {
                        "dispatch": row_dict,
                        "doc": doc,
                        "handler": handler,
                        "expected_files": pack_obj.slot(step).expected_files,
                        "inline_files": self._preload_inline_files(db, doc, handler),
                        "reconcile_target": drec.get("reconcile_target"),
                    }
        with self.tx() as db:
            if not on_live:
                db.execute(
                    "UPDATE async_dispatch SET closed_at=?, pending_delivery_receipt_id='' "
                    "WHERE dispatch_id=? AND closed_at=''",
                    (stamp, str(dispatch_id)),
                )
            else:
                db.execute(
                    "UPDATE async_dispatch SET closed_at=? WHERE dispatch_id=? AND closed_at=''",
                    (stamp, str(dispatch_id)),
                )
        return None

    @staticmethod
    def execute_async_poll(prepared: dict) -> dict:
        """Invoke external read-only reconcile outside any DB lock or transaction."""
        handler = prepared["handler"]
        doc = prepared["doc"]
        req_id = prepared["dispatch"]["request"]
        step = prepared["dispatch"]["step"]
        blob_ctx = (
            handler.blob_context(None, prepared["inline_files"], output=(step, prepared["expected_files"]))
            if hasattr(handler, "blob_context")
            else nullcontext()
        )
        target_ctx = (
            handler.reconcile_target_context(prepared["reconcile_target"])
            if hasattr(handler, "reconcile_target_context")
            else nullcontext()
        )
        try:
            with blob_ctx, target_ctx:
                result = handler.reconcile(doc, req_id)
        except Exception:
            logging.getLogger("pulla.work.async").warning(
                "async reconcile poll failed kind=%s order=%s step=%s request=%s",
                doc.get("kind"),
                doc.get("order_id"),
                step,
                req_id,
                exc_info=True,
            )
            return {"status": "error"}
        if not result.has_response:
            return {"status": "pending"}
        _, new_sha, valid = _reply_bytes_and_valid(result.data)
        if not valid:
            logging.getLogger("pulla.work.async").warning(
                "async reconcile poll returned non-2xx/invalid reply kind=%s order=%s step=%s request=%s",
                doc.get("kind"),
                doc.get("order_id"),
                step,
                req_id,
            )
            return {"status": "invalid"}
        return {"status": "received", "result": result, "sha256": new_sha}

    def commit_async_poll(self, prepared: dict, polled: dict, *, now_dt: datetime | None = None) -> dict:
        row_info = prepared["dispatch"]
        dispatch_id = row_info["dispatch_id"]
        actor = row_info["actor"]
        order_id = row_info["work_id"]
        step = row_info["step"]
        req_id = row_info["request"]
        stamp = _utc_now(now_dt).isoformat()
        with self.tx() as db:
            row = db.execute("SELECT * FROM async_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone()
            if not row or row["closed_at"]:
                return {"recorded": False, "closed": True}
            try:
                doc = self.load(db, actor, order_id)
            except Missing:
                db.execute(
                    "UPDATE async_dispatch SET closed_at=?, pending_delivery_receipt_id='' WHERE dispatch_id=?",
                    (stamp, dispatch_id),
                )
                return {"recorded": False, "closed": True}
            if not self._is_async_dispatch_active(db, doc, step, req_id, row, at=now_dt):
                if not self._is_async_dispatch_on_live_step(db, doc, step, req_id):
                    db.execute(
                        "UPDATE async_dispatch SET closed_at=?, pending_delivery_receipt_id='' WHERE dispatch_id=?",
                        (stamp, dispatch_id),
                    )
                else:
                    db.execute("UPDATE async_dispatch SET closed_at=? WHERE dispatch_id=?", (stamp, dispatch_id))
                return {"recorded": False, "closed": True}
            if (
                str(row["last_receipt_sha256"] or "") != str(row_info.get("last_receipt_sha256") or "")
                or int(row["wake_count"] or 0) != int(row_info.get("wake_count") or 0)
            ):
                next_iv = max(ASYNC_INITIAL_POLL_SECONDS, int(row["poll_interval"] or ASYNC_INITIAL_POLL_SECONDS))
                db.execute(
                    "UPDATE async_dispatch SET next_poll_at=? WHERE dispatch_id=?",
                    (_iso_after(next_iv, base=now_dt), dispatch_id),
                )
                return {"recorded": False, "stale_poll": True}
            if polled["status"] != "received":
                next_iv = _next_poll_interval(row["poll_interval"])
                db.execute(
                    "UPDATE async_dispatch SET poll_interval=?, next_poll_at=? WHERE dispatch_id=?",
                    (next_iv, _iso_after(next_iv, base=now_dt), dispatch_id),
                )
                return {"recorded": False, "status": polled["status"]}
            new_sha = polled["sha256"]
            if new_sha == row["last_receipt_sha256"]:
                next_iv = _next_poll_interval(row["poll_interval"])
                db.execute(
                    "UPDATE async_dispatch SET poll_interval=?, next_poll_at=? WHERE dispatch_id=?",
                    (next_iv, _iso_after(next_iv, base=now_dt), dispatch_id),
                )
                return {"recorded": False, "deduped": True, "sha256": new_sha}
            return self._record_async_reply(db, doc, row, polled["result"], new_sha, now_dt)

    def poll_async_dispatch(self, dispatch_id: str, *, now_dt: datetime | None = None) -> dict:
        prepared = self.prepare_async_poll(dispatch_id, now_dt=now_dt)
        if prepared is None:
            return {"recorded": False, "closed": True}
        polled = self.execute_async_poll(prepared)
        return self.commit_async_poll(prepared, polled, now_dt=now_dt)
