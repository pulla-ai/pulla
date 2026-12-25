"""Immutable revisions, dialogue snapshots, and safe file inspection for work orders."""

from __future__ import annotations

import codecs
import csv
import json
import re
import tokenize
import zlib
from io import BytesIO
from pathlib import PurePosixPath

from pulla import blobs
from pulla.work.errors import Missing
from pulla.work.hashing import pack
from pulla.work.line import current

SCHEMA = """
 CREATE TABLE IF NOT EXISTS work_snapshot(work_id TEXT,revision INTEGER,state BLOB NOT NULL,
    PRIMARY KEY(work_id,revision));
 CREATE TABLE IF NOT EXISTS work_dialogue_snapshot(
    work_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    items TEXT NOT NULL,
    saved_at TEXT NOT NULL
 );
"""


def initialize(db):
    db.executescript(SCHEMA)


def read_document(db, raw):
    doc = json.loads(raw)
    if "line" not in doc:
        raise Missing("此工单不使用当前办理方式")
    # An order saved before the full route was stored can only come back to what it ran to.
    doc.setdefault("plan", list(doc["line"]))
    doc.setdefault("receipts", {})
    return doc


def status(doc):
    if doc["pending"]:
        return "pending"
    return "goal_met" if current(doc) is None else "in_progress"


def snapshot(db, doc):
    state = {k: v for k, v in doc.items() if k not in {"request_signature", "origin", "chats"}}
    db.execute(
        "INSERT INTO work_snapshot VALUES(?,?,?) ON CONFLICT DO NOTHING",
        (doc["order_id"], doc["revision"], zlib.compress(pack(state).encode())),
    )


def document_at(db, doc, rev):
    if rev == doc["revision"]:
        return doc
    found = db.execute(
        "SELECT state FROM work_snapshot WHERE work_id=? AND revision=?",
        (doc["order_id"], rev),
    ).fetchone()
    if found:
        return read_document(db, zlib.decompress(found[0]))
    raise Missing("没有这个工单修订快照")


def save_dialogue(db, work_id: str, title: str, items: list[dict], saved_at: str) -> None:
    db.execute(
        "INSERT INTO work_dialogue_snapshot(work_id,title,items,saved_at) VALUES(?,?,?,?) ON CONFLICT(work_id) DO UPDATE SET title=excluded.title,items=excluded.items,saved_at=excluded.saved_at",
        (str(work_id), str(title or ""), json.dumps(items, ensure_ascii=False), saved_at),
    )


def read_dialogue(db, work_id: str) -> dict | None:
    row = db.execute(
        "SELECT title, items, saved_at FROM work_dialogue_snapshot WHERE work_id=?",
        (str(work_id),),
    ).fetchone()
    if not row:
        return None
    return {
        "title": row[0],
        "items": json.loads(row[1]),
        "saved_at": row[2],
        "archived": True,
    }


def _looks_like_html(raw: bytes) -> bool:
    sample = raw[:4096].decode("utf-8", "ignore").lstrip().lower()
    return bool(
        re.match(r"^(?:<!doctype\s+html|<html\b|<head\b|<body\b|<table\b|<div\b|<section\b|<article\b)", sample)
    )


def sniff_kind(raw: bytes, filename: str = "") -> str:
    """Identify artifact display kind from content prefix and filename hint."""
    ext = PurePosixPath(filename).suffix.lower() if filename else ""
    for magic, kind in (
        (b"%PDF-", "pdf"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff", "jpeg"),
        (b"GIF87a", "gif"),
        (b"GIF89a", "gif"),
        (b"PK\x03\x04", "zip"),
        (b"PK\x05\x06", "zip"),
    ):
        if raw.startswith(magic):
            if kind == "zip" and ext in {".docx", ".xlsx", ".pptx"}:
                return ext[1:]
            return kind
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    if b"\x00" in raw:
        return "binary"
    try:
        sample = codecs.getincrementaldecoder("utf-8-sig")().decode(raw).strip()
    except UnicodeError:
        return "binary"
    if any(ord(c) < 32 and c not in "\t\r\n\f" for c in sample[:2048]):
        return "binary"
    if ext == ".json" or (
        sample.startswith(("{", "[")) and re.match(r'^(?:\{\s*(?:"|\})|\[\s*[\[\]{"\d\-tfn])', sample)
    ):
        return "json"
    if ext in {".html", ".htm"} or _looks_like_html(raw):
        return "html"
    if ext == ".py" or re.match(r"(?:#!.*python|from \w+ import |import \w+|def \w+\()", sample):
        return "python"
    if ext == ".sql" or re.match(r"(?:SELECT|WITH|CREATE|ALTER|INSERT)\b", sample, re.I):
        return "sql"
    if ext in {".md", ".markdown"} or re.search(r"(?m)^(?:#{1,6} |```|[-*] |\|.*\|)", sample):
        return "markdown"
    if ext in {".csv", ".tsv"}:
        return "csv"
    if "\n" in sample:
        try:
            csv.Sniffer().sniff(sample[:2048], delimiters=",\t;")
            return "csv"
        except csv.Error:
            pass
    return "text"


def read_text_page(
    db, oid: str, sha: str, *, offset: int = 0, limit: int = 32000, filename: str = "", sheet: int = 0
) -> dict:
    """Read a bounded character page (or bounded read-only spreadsheet table) from an archived artifact."""
    offset = max(0, int(offset or 0))
    limit = max(256, min(128 * 1024, int(limit or 32000)))
    sheet_idx = max(0, int(sheet or 0))
    if hasattr(db, "raw"):
        row = db.execute("SELECT bytes FROM artifact WHERE work_id=? AND sha=?", (oid, sha)).fetchone()
        if not row:
            raise Missing("这张工单没有该文件")
        size = row[0]
        stream = blobs.path_for(db, sha).open("rb")
    else:
        row = db.execute("SELECT rowid, length(bytes) FROM artifact WHERE work_id=? AND sha=?", (oid, sha)).fetchone()
        if not row:
            raise Missing("这张工单没有该文件")
        size = row[1]
        stream = db.blobopen("artifact", "bytes", row[0], readonly=True)
    with stream as blob:
        prefix = blob.read(8192)
        kind = sniff_kind(prefix, filename)
        base = {"sha256": str(sha), "size": size, "kind": kind, "next_offset": None}
        if kind == "xlsx" and size <= 32 * 1024 * 1024:
            try:
                import openpyxl

                blob.seek(0)
                raw = blob.read()
                book = openpyxl.load_workbook(BytesIO(raw), read_only=True, data_only=True)
                try:
                    names = list(book.sheetnames)
                    if names:
                        active = book[names[min(sheet_idx, len(names) - 1)]]
                        max_col = min(active.max_column or 40, 40)
                        rows = [
                            [str(v) if v is not None else "" for v in row_vals]
                            for row_vals in active.iter_rows(
                                min_row=1, max_row=201, max_col=max_col, values_only=True
                            )
                        ]
                        truncated = (active.max_row or 0) > 201 or (active.max_column or 0) > 40
                        return base | {
                            "binary": False,
                            "kind": "table",
                            "text": "",
                            "sheets": names,
                            "sheet": active.title,
                            "rows": rows,
                            "truncated": truncated,
                            "formula_cached_values": True,
                        }
                finally:
                    book.close()
            except Exception:
                return base | {"binary": True, "text": ""}
        if kind in {"binary", "pdf", "png", "jpeg", "gif", "webp", "zip", "docx", "xlsx", "pptx"}:
            return base | {"binary": True, "text": ""}
        try:
            encoding = (
                tokenize.detect_encoding(BytesIO(prefix).readline)[0]
                if filename.lower().endswith(".py")
                else "utf-8-sig"
            )
            decoder = codecs.getincrementaldecoder(encoding)()
            blob.seek(0)
            seen = 0
            pieces: list[str] = []
            end = offset + limit
            while True:
                chunk = blob.read(65536)
                decoded = decoder.decode(chunk, final=not chunk)
                if decoded:
                    lo = max(0, offset - seen)
                    hi = max(0, end - seen)
                    if hi > lo:
                        pieces.append(decoded[lo:hi])
                    seen += len(decoded)
                if seen > end or not chunk:
                    break
        except (UnicodeError, LookupError, SyntaxError):
            return base | {"binary": True, "text": ""}
    text_body = "".join(pieces)
    result = base | {
        "binary": False,
        "text": text_body,
        "next_offset": end if seen > end else None,
    }
    ext = PurePosixPath(filename).suffix.lower() if filename else ""
    if (kind == "csv" or ext in {".csv", ".tsv"}) and offset == 0:
        from io import StringIO

        rows = []
        delim = "\t" if ext == ".tsv" else ","
        try:
            for row_vals in csv.reader(StringIO(text_body), delimiter=delim):
                rows.append(row_vals[:80])
                if len(rows) >= 201:
                    break
            if rows:
                result["rows"] = rows
                result["truncated"] = result["next_offset"] is not None or len(rows) >= 201
        except csv.Error:
            pass
    return result
