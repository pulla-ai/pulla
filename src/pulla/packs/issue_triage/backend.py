"""Issue source backends with immutable per-dispatch receipts.

`MemoryTicket` is kept for fast isolated unit tests; `PersistentTicket` persists
simulated tickets and idempotent write receipts across server restarts through
a minimal repository interface.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Protocol

from pulla.persist import SqliteStore, now


class TicketBackend(Protocol):
    def snapshot(self, key: str) -> dict: ...

    def write(self, key: str, change: dict, request: str) -> dict: ...

    def read_back(self, key: str, request: str) -> dict | None: ...


def _default_issue(key: str, **fields) -> dict:
    return {
        "key": key,
        "summary": fields.get("summary", "客户反馈"),
        "description": fields.get("description", ""),
        "status": fields.get("status", "Open"),
        "assignee": fields.get("assignee"),
        "comments": [],
        "revision": 1,
    }


def _apply_change(issue: dict, change: dict) -> dict:
    comment = change.get("comment")
    if comment:
        issue.setdefault("comments", []).append(
            {"id": str(len(issue["comments"]) + 1), "body": comment}
        )
    if "status" in change and change["status"]:
        issue["status"] = change["status"]
    if "assignee" in change:
        issue["assignee"] = change["assignee"]
    if "fields" in change and isinstance(change["fields"], dict):
        issue.update(change["fields"])
    issue["revision"] = issue.get("revision", 1) + 1
    return issue


class PersistentTicket(SqliteStore):
    """Durable drill ticket backend implementing `TicketBackend`.

    Preserves ticket state, written comments, and idempotent dispatch receipts
    across backend restarts so repeated runs and enterprise demos are
    stable and reproducible.
    """

    def __init__(self, path: str | Path, issues=None):
        super().__init__(path)
        self.mode = "success"
        if issues:
            for item in issues:
                self.ensure(item["key"], **item)

    def initialize(self, db):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS demo_ticket (
                    key TEXT PRIMARY KEY,
                    body TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_ticket_write (
                    request TEXT PRIMARY KEY,
                    ticket_key TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            self._ready = True

    def ensure(self, key: str, **fields) -> dict:
        key = str(key)
        with self.tx() as db:
            row = db.execute("SELECT body FROM demo_ticket WHERE key = ?", (key,)).fetchone()
            if row:
                return json.loads(row["body"])
            issue = _default_issue(key, **fields)
            db.execute(
                "INSERT INTO demo_ticket(key, body, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(issue, ensure_ascii=False), now()),
            )
            return deepcopy(issue)

    def snapshot(self, key: str) -> dict:
        return self.ensure(key)

    def write(self, key: str, change: dict, request: str) -> dict:
        key = str(key)
        request = str(request)
        with self.tx() as db:
            existing = db.execute(
                "SELECT body FROM demo_ticket_write WHERE request = ?", (request,)
            ).fetchone()
            if existing:
                return json.loads(existing["body"])
            stamp = now()
            if self.mode == "pending":
                record = {"key": key, "change": dict(change), "status": "pending"}
                db.execute(
                    "INSERT INTO demo_ticket_write(request, ticket_key, body, created_at) VALUES (?, ?, ?, ?)",
                    (request, key, json.dumps(record, ensure_ascii=False), stamp),
                )
                return {"status": "pending", "request": request}
            if self.mode == "failed":
                record = {"status": "failed", "request": request, "error": "write definitely failed"}
                db.execute(
                    "INSERT INTO demo_ticket_write(request, ticket_key, body, created_at) VALUES (?, ?, ?, ?)",
                    (request, key, json.dumps(record, ensure_ascii=False), stamp),
                )
                return deepcopy(record)
            row = db.execute("SELECT body FROM demo_ticket WHERE key = ?", (key,)).fetchone()
            issue = json.loads(row["body"]) if row else _default_issue(key)
            _apply_change(issue, change)
            db.execute(
                """
                INSERT INTO demo_ticket(key, body, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at
                """,
                (key, json.dumps(issue, ensure_ascii=False), stamp),
            )
            receipt = {"status": "done", "request": request, "key": key, "ticket": deepcopy(issue)}
            db.execute(
                "INSERT INTO demo_ticket_write(request, ticket_key, body, created_at) VALUES (?, ?, ?, ?)",
                (request, key, json.dumps(receipt, ensure_ascii=False), stamp),
            )
            if change.get("simulate_pending"):
                return {"status": "pending", "request": request}
            return receipt

    def read_back(self, key: str, request: str) -> dict | None:
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT body FROM demo_ticket_write WHERE request = ?", (str(request),)
            ).fetchone()
        if not row:
            return None
        record = json.loads(row["body"])
        if record.get("status") == "pending":
            return {"status": "pending", "request": str(request)}
        return record


class MemoryTicket:
    """In-memory ticket store. `mode` can be success, pending, failed or partial."""

    def __init__(self, issues=None):
        self.issues = {item["key"]: deepcopy(item) for item in (issues or [])}
        self.writes: dict[str, dict] = {}
        self.mode = "success"
        self.calls = 0

    def ensure(self, key, **fields):
        self.issues.setdefault(
            key,
            {
                "key": key,
                "summary": fields.get("summary", "客户反馈"),
                "description": fields.get("description", ""),
                "status": fields.get("status", "Open"),
                "assignee": fields.get("assignee"),
                "comments": [],
                "revision": 1,
            },
        )
        return self.issues[key]

    def snapshot(self, key: str) -> dict:
        self.ensure(key)
        return deepcopy(self.issues[key])

    def write(self, key: str, change: dict, request: str) -> dict:
        if request in self.writes:
            return deepcopy(self.writes[request])
        self.calls += 1
        if self.mode == "pending":
            self.writes[request] = {"key": key, "change": dict(change), "status": "pending"}
            return {"status": "pending", "request": request}
        if self.mode == "failed":
            self.writes[request] = {"key": key, "change": dict(change), "status": "failed"}
            return {"status": "failed", "request": request, "error": "write definitely failed"}
        issue = self.ensure(key)
        comment = change.get("comment")
        if comment:
            issue["comments"].append({"id": str(len(issue["comments"]) + 1), "body": comment})
        if "status" in change and change["status"]:
            issue["status"] = change["status"]
        if "assignee" in change:
            issue["assignee"] = change["assignee"]
        if "fields" in change and isinstance(change["fields"], dict):
            issue.update(change["fields"])
        issue["revision"] = issue.get("revision", 1) + 1
        receipt = {"status": "done", "request": request, "key": key, "ticket": deepcopy(issue)}
        self.writes[request] = receipt
        if change.get("simulate_pending"):
            return {"status": "pending", "request": request}
        return receipt

    def read_back(self, key: str, request: str) -> dict | None:
        pending = self.writes.get(request)
        if pending is None:
            return None
        if pending.get("status") == "pending":
            # Still in-flight with no final receipt. Calling again does not invent one.
            return {"status": "pending", "request": request}
        if pending.get("status") == "failed":
            return dict(pending)
        return deepcopy(pending)
