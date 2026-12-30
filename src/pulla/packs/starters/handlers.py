"""Persistent local capture/action handlers for the built-in 5-step starter packs.

Stores closed financial periods and issued procurement approvals in a small
SQLite ledger under ``data_dir/work/starter_ledger.sqlite`` so Step 1 captures
real prior records and Step 5 issues idempotent, verifiable receipts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from pulla.work.errors import Conflict
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import ActionResult


class StarterLedger:
    """Thread-safe SQLite backing store for built-in finance close and procurement records."""

    def __init__(self, db_path: Path | str | None = None):
        self._path = Path(db_path) if db_path is not None else None
        self._lock = threading.Lock()
        self._mem: dict[str, list[dict[str, Any]]] = {"finance": [], "contract": []}
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as con:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS starter_record (
                        id TEXT PRIMARY KEY,
                        request_key TEXT UNIQUE NOT NULL,
                        kind TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        created_at REAL NOT NULL
                    )
                    """
                )
                con.commit()

    def _connect(self) -> sqlite3.Connection:
        assert self._path is not None
        con = sqlite3.connect(str(self._path), timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def list_records(self, kind: str, subject: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            if self._path is None:
                rows = [r for r in self._mem.get(kind, []) if not subject or r.get("subject", "").lower() == subject.lower()]
                return list(reversed(rows))[:limit]
            with self._connect() as con:
                if subject:
                    cur = con.execute(
                        "SELECT payload FROM starter_record WHERE kind=? AND lower(subject)=lower(?) ORDER BY created_at DESC LIMIT ?",
                        (kind, subject, limit),
                    )
                else:
                    cur = con.execute(
                        "SELECT payload FROM starter_record WHERE kind=? ORDER BY created_at DESC LIMIT ?",
                        (kind, limit),
                    )
                return [json.loads(r["payload"]) for r in cur.fetchall()]

    def find_by_request(self, kind: str, request_key: str) -> dict[str, Any] | None:
        with self._lock:
            if self._path is None:
                for row in self._mem.get(kind, []):
                    if row.get("request_key") == request_key:
                        return dict(row)
                return None
            with self._connect() as con:
                row = con.execute(
                    "SELECT payload FROM starter_record WHERE kind=? AND request_key=?",
                    (kind, request_key),
                ).fetchone()
                return json.loads(row["payload"]) if row else None

    def put_record(self, kind: str, subject: str, request_key: str, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._path is None:
                for existing in self._mem.get(kind, []):
                    if existing.get("request_key") == request_key:
                        return dict(existing)
                stored = {**record, "request_key": request_key, "subject": subject}
                self._mem.setdefault(kind, []).append(stored)
                return dict(stored)
            with self._connect() as con:
                existing = con.execute(
                    "SELECT payload FROM starter_record WHERE kind=? AND request_key=?",
                    (kind, request_key),
                ).fetchone()
                if existing:
                    return json.loads(existing["payload"])
                rec_id = str(record.get("receipt_no") or uuid.uuid4().hex[:12])
                stored = {**record, "request_key": request_key, "subject": subject}
                con.execute(
                    "INSERT INTO starter_record(id, request_key, kind, subject, payload, created_at) VALUES(?,?,?,?,?,?)",
                    (rec_id, request_key, kind, subject, json.dumps(stored, ensure_ascii=False), time.time()),
                )
                con.commit()
                return stored


class _FinanceSnapshotCapture:
    system_name = "本地关账系统"

    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def capture(self, doc: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        period = str(scope.get("period") or "").strip()
        entity = str(scope.get("entity") or "").strip()
        prior = self.ledger.list_records("finance", subject=entity, limit=6) if entity else []
        return {
            "period": period,
            "entity": entity,
            "previous_closes": [
                {
                    "receipt_no": item.get("receipt_no"),
                    "period": item.get("period"),
                    "closed_at": item.get("closed_at"),
                    "summary": item.get("summary", ""),
                }
                for item in prior
            ],
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


class _FinanceCloseAction:
    system_name = "本地关账系统"

    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def action_identity(self, doc: dict, prepared: dict) -> dict:
        return {"target": f"{prepared['entity']}:{prepared['period']}", "change": prepared["change"]}

    def prepare(self, doc: dict, proposal: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        proposal = dict(proposal or {})
        period = str(proposal.get("period") or scope.get("period") or "").strip()
        entity = str(proposal.get("entity") or scope.get("entity") or "").strip()
        if not period or not entity:
            raise Conflict("请明确本次正式关账的会计期间和核算主体")
        summary = str(proposal.get("summary") or "").strip()
        return {
            "period": period,
            "entity": entity,
            "change": {
                "entity": entity,
                "period": period,
                "period_status": "closed",
                "summary": summary,
            },
            "parameters": [
                {"name": "entity", "label": "核算主体", "type": "string", "required": True},
                {"name": "period", "label": "会计期间", "type": "string", "required": True},
                {
                    "name": "period_status",
                    "label": "账期状态",
                    "type": "string",
                    "options": ["closed"],
                    "option_labels": {"closed": "已关账"},
                },
                {"name": "summary", "label": "关账摘要", "type": "string", "required": False},
            ],
            "target_identifier": f"{entity} {period}",
            "summary": f"正式关账：{entity} {period}" + (f"（{summary[:80]}）" if summary else ""),
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        period = prepared["period"]
        entity = prepared["entity"]
        clean_period = "".join(ch for ch in period if ch.isalnum()) or time.strftime("%Y%m")
        receipt_no = f"CLOSE-{clean_period}-{uuid.uuid4().hex[:6].upper()}"
        record = self.ledger.put_record(
            "finance",
            entity,
            request,
            {
                "receipt_no": receipt_no,
                "period": period,
                "entity": entity,
                "status": "closed",
                "summary": prepared["change"]["summary"],
                "order_id": doc.get("order_id"),
                "closed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )
        return ActionResult(status="done", request=request, data=record)

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        found = self.ledger.find_by_request("finance", request)
        if not found:
            return ActionResult(status="absent", request=request)
        return ActionResult(status="done", request=request, data=found)


class _VendorProfileCapture:
    system_name = "采购审批台"

    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def capture(self, doc: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        counterparty = str(scope.get("counterparty") or "").strip()
        amount = scope.get("amount")
        prior = self.ledger.list_records("contract", subject=counterparty, limit=8) if counterparty else []
        return {
            "counterparty": counterparty,
            "amount": amount,
            "prior_approvals": [
                {
                    "receipt_no": item.get("receipt_no"),
                    "amount": item.get("amount"),
                    "approved_at": item.get("approved_at"),
                    "summary": item.get("summary", ""),
                }
                for item in prior
            ],
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


class _ProcurementApprovalAction:
    system_name = "采购审批台"

    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def action_identity(self, doc: dict, prepared: dict) -> dict:
        return {"target": prepared["counterparty"], "change": prepared["change"]}

    def prepare(self, doc: dict, proposal: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        proposal = dict(proposal or {})
        counterparty = str(proposal.get("counterparty") or scope.get("counterparty") or "").strip()
        if not counterparty:
            raise Conflict("请填写合作方 / 供应商名称后再发起立项签发")
        amount = proposal.get("amount", scope.get("amount"))
        summary = str(proposal.get("summary") or "").strip()
        return {
            "counterparty": counterparty,
            "amount": amount,
            "change": {
                "counterparty": counterparty,
                "amount": amount,
                "approval_status": "approved",
                "summary": summary,
            },
            "parameters": [
                {"name": "counterparty", "label": "合作方", "type": "string", "required": True},
                {"name": "amount", "label": "合同金额", "type": "string", "required": False},
                {
                    "name": "approval_status",
                    "label": "立项状态",
                    "type": "string",
                    "options": ["approved"],
                    "option_labels": {"approved": "已签发"},
                },
                {"name": "summary", "label": "立项摘要", "type": "string", "required": False},
            ],
            "target_identifier": counterparty,
            "summary": f"正式立项签发：{counterparty}" + (f"（{amount}）" if amount is not None else ""),
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        counterparty = prepared["counterparty"]
        receipt_no = f"PO-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        record = self.ledger.put_record(
            "contract",
            counterparty,
            request,
            {
                "receipt_no": receipt_no,
                "counterparty": counterparty,
                "amount": prepared["amount"],
                "status": "approved",
                "summary": prepared["change"]["summary"],
                "order_id": doc.get("order_id"),
                "approved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )
        return ActionResult(status="done", request=request, data=record)

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        found = self.ledger.find_by_request("contract", request)
        if not found:
            return ActionResult(status="absent", request=request)
        return ActionResult(status="done", request=request, data=found)


def starter_handlers(db_path: Path | str | None = None, *, registry: HandlerRegistry | None = None) -> HandlerRegistry:
    ledger = StarterLedger(db_path)
    reg = registry or HandlerRegistry()
    reg.register_capture(
        "starters.finance.read_period_snapshot",
        _FinanceSnapshotCapture(ledger),
        description="读取核算主体最近六条本地关账记录。",
    )
    reg.register_action(
        "starters.finance.post_month_close",
        _FinanceCloseAction(ledger),
        description="经财务负责人核对确认后正式登记月结封账回执。",
    )
    reg.register_capture(
        "starters.contract.read_vendor_profile",
        _VendorProfileCapture(ledger),
        description="读取合作方最近八条本地立项记录。",
    )
    reg.register_action(
        "starters.contract.issue_procurement_approval",
        _ProcurementApprovalAction(ledger),
        description="经本人核对确认后签发正式采购立项编号与用印回执。",
    )
    return reg
