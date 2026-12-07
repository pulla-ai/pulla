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
from pulla.work.pack import ActionResult, content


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
    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def capture(self, doc: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        period = str(scope.get("period") or time.strftime("%Y-%m")).strip()
        entity = str(scope.get("entity") or "总部").strip()
        prior = self.ledger.list_records("finance", subject=entity, limit=6)
        return {
            "period": period,
            "entity": entity,
            "is_first_period": len(prior) == 0,
            "previous_closes": [
                {
                    "receipt_no": item.get("receipt_no"),
                    "period": item.get("period"),
                    "closed_at": item.get("closed_at"),
                    "summary": item.get("summary", ""),
                }
                for item in prior
            ],
            "required_inputs": ["银行对账单 / 流水表", "ERP 或业务明细台账", "发票与报销汇总表"],
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


class _FinanceCloseAction:
    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def action_identity(self, doc: dict, prepared: dict) -> dict:
        return {"target": f"{prepared['entity']}:{prepared['period']}", "change": prepared["change"]}

    def prepare(self, doc: dict, proposal: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        proposal = dict(proposal or {})
        period = str(proposal.get("period") or scope.get("period") or time.strftime("%Y-%m")).strip()
        entity = str(proposal.get("entity") or scope.get("entity") or "总部").strip()
        report = content(doc, "close_report") or {}
        summary = str(proposal.get("summary") or report.get("summary") or f"{entity} {period} 月结完成并申请关账").strip()
        prior = self.ledger.list_records("finance", subject=entity, limit=1)
        return {
            "period": period,
            "entity": entity,
            "base": {
                "period": period,
                "entity": entity,
                "period_status": "open",
                "last_closed_period": prior[0].get("period") if prior else None,
            },
            "change": {
                "period": period,
                "entity": entity,
                "period_status": "closed",
                "summary": summary,
            },
            "summary": f"正式关账：{entity} {period}（{summary[:80]}）",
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
    def __init__(self, ledger: StarterLedger):
        self.ledger = ledger

    def capture(self, doc: dict) -> dict[str, Any]:
        scope = doc.get("scope") or {}
        counterparty = str(scope.get("counterparty") or "待补充合作方").strip()
        amount = str(scope.get("amount") or "").strip()
        prior = self.ledger.list_records("contract", subject=counterparty, limit=8) if counterparty != "待补充合作方" else []
        return {
            "counterparty": counterparty,
            "amount": amount,
            "is_new_vendor": len(prior) == 0,
            "prior_count": len(prior),
            "prior_approvals": [
                {
                    "receipt_no": item.get("receipt_no"),
                    "amount": item.get("amount"),
                    "approved_at": item.get("approved_at"),
                    "summary": item.get("summary", ""),
                }
                for item in prior
            ],
            "review_focus": ["付款节点与质保金", "知识产权归属", "违约责任与单方解约权", "数据安全与保密条款"],
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


class _ProcurementApprovalAction:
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
        amount = str(proposal.get("amount") or scope.get("amount") or "以最终合同为准").strip()
        risk = content(doc, "risk_review") or {}
        summary = str(proposal.get("summary") or risk.get("summary") or f"{counterparty} 合同风控已闭环，申请正式立项签发").strip()
        return {
            "counterparty": counterparty,
            "amount": amount,
            "base": {
                "counterparty": counterparty,
                "approval_status": "reviewing",
            },
            "change": {
                "counterparty": counterparty,
                "amount": amount,
                "approval_status": "approved",
                "summary": summary,
            },
            "summary": f"正式立项签发：{counterparty}（{amount}）",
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
        description="读取当前核算主体历次已关账期基线与待对账清单（后续可替换为企业 ERP 取数连接器）。",
    )
    reg.register_action(
        "starters.finance.post_month_close",
        _FinanceCloseAction(ledger),
        description="经财务负责人核对确认后正式登记月结封账回执（后续可替换为金蝶/用友/ERP 关账连接器）。",
    )
    reg.register_capture(
        "starters.contract.read_vendor_profile",
        _VendorProfileCapture(ledger),
        description="从企业台账读取该合作方历史立项记录与风控基线（后续可替换为 SRM/CRM 连接器）。",
    )
    reg.register_action(
        "starters.contract.issue_procurement_approval",
        _ProcurementApprovalAction(ledger),
        description="经本人核对确认后签发正式采购立项编号与用印回执（后续可替换为飞书/钉钉/OA 审批连接器）。",
    )
    return reg
