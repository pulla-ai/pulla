"""Searchable delivery facts. The index is updated with the order revision."""

from __future__ import annotations

import json
import re
from pathlib import PurePath

from pulla import blobs
from pulla.persist import postgres_enabled
from pulla.work import archive
from pulla.work.errors import Missing
from pulla.work.outcome import archive_label, details

TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".log",
    ".yaml",
    ".yml",
    ".sql",
    ".xml",
    ".py",
    ".sh",
    ".html",
    ".htm",
}
INDEX_MAX_BYTES = 64 * 1024
_UUID = re.compile(r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$", re.I)
_CASE_ID = re.compile(r"^[a-z]{2,10}(?:[-_][a-z0-9]{1,8})*[-_]\d{2,}$", re.I)
_TOKEN_SPLIT = re.compile(r"[\s,，。、；;：:/|()（）\[\]【】\"'“”‘’?!？！]+")
_MIXED_SEG = re.compile(r"[a-z0-9][a-z0-9._-]*|[\u4e00-\u9fff]+", re.I)


def _adopted_http_statuses(steps):
    return " · ".join(dict.fromkeys(
        f"HTTP {status}" for step in steps for r in step.get("receipts", ())
        if r.get("adopted") and r.get("kind") == "action"
        and (status := r.get("http_status")) is not None and not 200 <= status < 300
    ))


_OPEN_CLOSE_PAIRS = (
    ("「", "」"),
    ("『", "』"),
    ("（", "）"),
    ("(", ")"),
    ("【", "】"),
    ("[", "]"),
    ("“", "”"),
)
_TRAILING_SEP = " \t,，、；;：:·-"


def _clip_sentence(text: str, limit: int = 110) -> str:
    """Clip summary gracefully at natural boundaries without leaving dangling brackets or torn tokens."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    head = clean[:limit]
    # Avoid tearing an ASCII identifier/word (e.g. ReconcileWorkEffect -> ReconcileWorkEff).
    if limit < len(clean) and clean[limit - 1].isascii() and clean[limit - 1].isalnum() and clean[limit].isascii() and (clean[limit].isalnum() or clean[limit] in "_-."):
        trimmed = re.sub(r"[A-Za-z0-9_.-]+$", "", head)
        if len(trimmed) >= limit // 3:
            head = trimmed

    def _balance_brackets(s: str) -> str:
        cur = s
        while True:
            cut_at = None
            for op, cl in _OPEN_CLOSE_PAIRS:
                if cur.count(op) > cur.count(cl):
                    idx = cur.rfind(op)
                    if idx >= 0 and (cut_at is None or idx < cut_at):
                        cut_at = idx
            if cut_at is None:
                return cur
            if cut_at == 0:
                return cur.lstrip("「『（(【[“")
            cur = cur[:cut_at].rstrip(_TRAILING_SEP)

    # Prefer natural sentence stops in the back two-thirds of the window.
    min_stop = max(12, limit // 3)
    for stop in ("。", "！", "？"):
        pos = head.rfind(stop)
        if pos >= min_stop:
            cand = head[: pos + 1]
            if all(cand.count(op) <= cand.count(cl) for op, cl in _OPEN_CLOSE_PAIRS):
                return cand

    # Otherwise prefer a clause/separator boundary in the back half of the window.
    min_clause = max(16, limit // 2)
    best_clause = -1
    for sep in ("；", ";", "，", ",", "、", " · ", " "):
        pos = head.rfind(sep)
        if pos >= min_clause and pos > best_clause:
            best_clause = pos
    cut = head[:best_clause] if best_clause >= min_clause else head
    cut = _balance_brackets(cut.rstrip(_TRAILING_SEP))
    cut = cut.rstrip(_TRAILING_SEP)
    if not cut:
        cut = _balance_brackets(head).rstrip(_TRAILING_SEP) or head.rstrip(_TRAILING_SEP)
    if cut.endswith(("。", "！", "？")):
        return cut
    return cut + "…"


def result_fields(steps) -> dict:
    """Keep transport details separate, preserving the existing one-line summary for older clients."""
    done = [s for s in steps if s["state"] == "done" or s.get("step_open")]
    mcp_error = any(r.get("adopted") and r.get("protocol_error") for s in done for r in s.get("receipts", ()))
    conclusion, step_id = _conclusion_with_step(done)
    transport = " · ".join(filter(None, (_adopted_http_statuses(done), "含 MCP 工具错误回执" if mcp_error else "")))
    authored = next((s.get("summary") for s in reversed(done) if s.get("id") == step_id), "")
    return {
        "result_summary": " · ".join(filter(None, (conclusion, transport))),
        "result_summary_step": step_id,
        "result_conclusion": str(authored or ""),
        "transport_summary": transport,
    }


def result_summary_with_step(steps) -> tuple[str, str | None]:
    fields = result_fields(steps)
    return fields["result_summary"], fields["result_summary_step"]


def result_summary(steps):
    """Keep the submitted conclusion separate from the transport facts."""
    return result_summary_with_step(steps)[0]


def _conclusion_with_step(done) -> tuple[str, str | None]:
    for step in reversed(done):
        summary = step.get("summary")
        if step.get("receipt_modified"):
            note = _clip_sentence(str(step.get("modification_note") or summary or ""), limit=90)
            return f"「{step['label']}」回执被修改过" + (" " + note if note else ""), step.get("id")
        if step.get("is_fallback"):
            note = _clip_sentence(str(summary), limit=90) if summary else ""
            return f"「{step['label']}」已提交自述替代说明" + (" · " + note if note else ""), step.get("id")
        if step.get("provenance") == "manual_verified":
            note_raw = (step.get("verification") or {}).get("note") or summary
            note = _clip_sentence(str(note_raw), limit=90) if note_raw else ""
            return f"人工核实「{step['label']}」已落地" + (" · " + note if note else ""), step.get("id")
        if summary:
            return _clip_sentence(str(summary), limit=110), step.get("id")
    for step in reversed(done):
        if step.get("receipt_ids") or (step.get("kind") == "action" and step.get("provenance") == "system_issued"):
            return f"已采纳「{step['label']}」回执", step.get("id")
        if step.get("kind") == "action" and not step.get("provenance"):
            return f"「{step['label']}」已留档，外部执行来源不明", step.get("id")
    return "", None


def _conclusion(done):
    return _conclusion_with_step(done)[0]


def parse_search_tokens(query: str) -> tuple[list[str], list[str]]:
    """Storage-agnostic query tokenizer returning (semantic_tokens, id_tokens).

    Splits mixed CJK/ASCII queries and separates unique ticket/case IDs
    (e.g. INC-QH-1002) from semantic business terms so narrow multi-term
    searches degrade gracefully instead of returning zero hits.
    """
    raw = (query or "").strip()
    if not raw:
        return [], []
    semantic: list[str] = []
    id_tokens: list[str] = []
    seen_sem: set[str] = set()
    seen_id: set[str] = set()
    for part in _TOKEN_SPLIT.split(raw):
        part = part.strip()
        if not part:
            continue
        low = part.lower()
        if _CASE_ID.fullmatch(part):
            if low not in seen_id:
                seen_id.add(low)
                id_tokens.append(part)
            continue
        subparts = _MIXED_SEG.findall(part) if any("\u4e00" <= ch <= "\u9fff" for ch in part) and any(ch.isascii() and ch.isalnum() for ch in part) else [part]
        for sub in subparts:
            sub = sub.strip()
            if not sub:
                continue
            sub_low = sub.lower()
            if len(sub_low) < 2 and len(raw) >= 2:
                continue
            if sub_low not in seen_sem:
                seen_sem.add(sub_low)
                semantic.append(sub)
    return semantic, id_tokens


def _query_terms_for_match(query: str) -> list[str]:
    semantic, id_tokens = parse_search_tokens(query)
    terms = semantic + id_tokens
    if not terms and (query or "").strip():
        return [query.strip()]
    return terms

EXCERPT_SCHEMA = """CREATE TABLE IF NOT EXISTS work_file_excerpt(
    work_id TEXT NOT NULL, sha TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY(work_id,sha))"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_rejection(work_id TEXT, stage TEXT, reason TEXT, at TEXT);
CREATE INDEX IF NOT EXISTS work_rejection_order ON work_rejection(work_id,at);
CREATE TABLE IF NOT EXISTS work_ledger_index(
    id TEXT PRIMARY KEY, owner TEXT, domain TEXT, status TEXT, visibility TEXT,
    revision INTEGER, version INTEGER, intent TEXT, updated TEXT, subject TEXT DEFAULT '',
    reviewer TEXT DEFAULT '', viewers TEXT DEFAULT '[]');
CREATE VIRTUAL TABLE IF NOT EXISTS work_ledger_fts USING fts5(text, tokenize='trigram');
CREATE TABLE IF NOT EXISTS work_reference (
    work_id TEXT NOT NULL,
    ref_type TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    label TEXT DEFAULT '',
    at TEXT NOT NULL,
    PRIMARY KEY (work_id, ref_type, ref_id)
);
"""


def _iter_strings(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from _iter_strings(v)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_strings(item)
    elif isinstance(node, (str, int, float)) and not isinstance(node, bool):
        text = str(node).strip()
        if text:
            yield text


def _snippet(text: str, query: str, radius: int = 44) -> str:
    clean = " ".join(text.split())
    at = clean.lower().find(query.lower())
    if at < 0:
        return clean[: radius * 2]
    start = max(0, at - radius)
    end = min(len(clean), at + len(query) + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return prefix + clean[start:end] + suffix


def _first_hit(text: str, terms: list[str]) -> str | None:
    low = text.lower()
    for term in terms:
        if term.lower() in low:
            return term
    return None


def _extract_matches(db, doc: dict, view: dict, query: str, limit: int = 3) -> list[dict]:
    terms = _query_terms_for_match(query)
    if not terms:
        return []
    oid = doc["order_id"]
    excerpts = None
    clues: list[dict] = []
    seen: set[tuple] = set()
    for step in view.get("steps") or []:
        sid = step["id"]
        label = step["label"]
        for text in _iter_strings([step.get("summary"), step.get("evidence")]):
            hit = _first_hit(text, terms)
            if hit:
                key = ("lamp", sid)
                if key not in seen:
                    seen.add(key)
                    clues.append(
                        {
                            "source": "lamp",
                            "step": sid,
                            "label": label,
                            "snippet": _snippet(text, hit),
                        }
                    )
                    break
        if len(clues) >= limit:
            return clues
        for f in step.get("files") or []:
            fname = str(f.get("filename") or "")
            sha = str(f.get("sha256") or "")
            if _first_hit(fname, terms):
                key = ("file", sid, sha)
                if key not in seen:
                    seen.add(key)
                    clues.append(
                        {
                            "source": "file",
                            "step": sid,
                            "label": label,
                            "filename": fname,
                            "snippet": f"文件名命中：{fname}",
                        }
                    )
            elif PurePath(fname).suffix.lower() in TEXT_SUFFIXES and sha:
                if excerpts is None:
                    # New rows have immutable excerpts. Fall back to legacy originals
                    # only until the order is updated and the index populated.
                    excerpts = dict(db.execute("SELECT sha,text FROM work_file_excerpt WHERE work_id=?", (oid,)))
                body = excerpts.get(sha)
                if body is None:
                    row = blobs.artifact_prefix(db, oid, sha, INDEX_MAX_BYTES)
                    body = row[0].decode("utf-8", "replace") if row and row[0] else ""
                if body:
                    hit = _first_hit(body, terms)
                    if hit:
                        key = ("file", sid, sha)
                        if key not in seen:
                            seen.add(key)
                            clues.append(
                                {
                                    "source": "file",
                                    "step": sid,
                                    "label": label,
                                    "filename": fname,
                                    "snippet": _snippet(body, hit),
                                }
                            )
            if len(clues) >= limit:
                return clues
    intent = doc.get("intent") or ""
    hit = _first_hit(intent, terms)
    if not clues and hit:
        clues.append(
            {
                "source": "intent",
                "label": "本单意图",
                "snippet": _snippet(intent, hit),
            }
        )
    return clues


def index_order(db, doc, pack, updated):
    oid = doc["order_id"]
    if doc.get("deleted_at"):
        db.execute("DELETE FROM work_ledger_fts WHERE rowid=(SELECT rowid FROM work_ledger_index WHERE id=?)", (oid,))
        db.execute("DELETE FROM work_file_excerpt WHERE work_id=?", (oid,))
        db.execute("DELETE FROM work_ledger_index WHERE id=?", (oid,))
        return
    status = archive.status(doc)
    db.execute(
        """INSERT INTO work_ledger_index(id,owner,domain,status,visibility,revision,version,intent,updated,subject)
        SELECT id,owner,?,?,?,?,?,?,?,? FROM work WHERE id=?
        ON CONFLICT(id) DO UPDATE SET owner=excluded.owner, status=excluded.status,
        revision=excluded.revision, updated=excluded.updated, subject=excluded.subject""",
        (
            pack.domain,
            status,
            pack.visibility,
            doc["revision"],
            pack.version,
            doc["intent"],
            updated,
            doc.get("subject") or doc["intent"],
            oid,
        ),
    )
    (rowid,) = db.execute("SELECT rowid FROM work_ledger_index WHERE id=?", (oid,)).fetchone()
    texts = [oid, doc["intent"], doc.get("subject") or ""]
    texts.extend(str(v) for k, v in doc.get("scope", {}).items() if k not in {"route","goal"})
    # Keep the large, immutable portions keyed by digest, separate from mutable facts.
    # Older rows already contain the complete text and transition on their next write.
    wanted = set()
    for step in doc["line"]:
        slot = doc["slots"].get(step, {})
        texts.append(pack.slot(step).label)
        if slot.get("summary"):
            texts.append(slot["summary"])
        if slot.get("data"):
            texts.append(json.dumps(slot.get("data", {}), ensure_ascii=False))
        for file in slot.get("files", []):
            texts.append(file["filename"])
            if PurePath(file["filename"]).suffix.lower() in TEXT_SUFFIXES:
                wanted.add(file["sha256"])
    indexed = {r[0] for r in db.execute("SELECT sha FROM work_file_excerpt WHERE work_id=?", (oid,))}
    for sha in indexed - wanted:
        db.execute("DELETE FROM work_file_excerpt WHERE work_id=? AND sha=?", (oid, sha))
    for sha in wanted - indexed:
        row = blobs.artifact_prefix(db, oid, sha, INDEX_MAX_BYTES)
        if row and row[0]:
            db.execute("INSERT INTO work_file_excerpt(work_id,sha,text) VALUES(?,?,?)",
                       (oid, sha, row[0].decode("utf8", "replace").replace("\0", "�")))
    text = "\n".join(texts)
    old = db.execute("SELECT text FROM work_ledger_fts WHERE rowid=?", (rowid,)).fetchone()
    if old and old[0] == text:
        return
    if old:
        db.execute("DELETE FROM work_ledger_fts WHERE rowid=?", (rowid,))
    db.execute("INSERT INTO work_ledger_fts(rowid,text) VALUES(?,?)", (rowid, text))


def _parse_viewers(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(v) for v in raw if v]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(v) for v in parsed if v]
    except Exception:
        pass
    return []


class Ledger:
    def __init__(self, work, access):
        self.work = work
        self.access = access

    def search(self, actor, *, scope="enterprise", q="", domain="", kind="", status="", tag="", offset=0, limit=30,
               authorized_only=False):
        if scope not in {"mine", "enterprise"}:
            raise ValueError("台账范围不正确")
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        where, params = [], []
        admin = self.access.is_admin(actor)
        if scope == "mine":
            where.append("i.owner=?")
            params.append(actor)
        else:
            where.append("i.status IN ('goal_met','in_progress','pending') AND "
                         "(i.visibility='enterprise_archive' OR i.owner=? OR (i.status='goal_met' AND ?))")
            params.extend([actor, admin])
        if status == "active":
            where.append("i.status IN ('in_progress','pending')")
            status = ""
        for field, value in [("domain", domain), ("status", status)]:
            if value:
                where.append(f"i.{field}=?")
                params.append(value)
        query = (q or "").strip()
        semantic_tokens, id_tokens = parse_search_tokens(query)
        # EXISTS keeps a hit in many originals from duplicating orders or changing rank.
        def in_facts_or_files(expr):
            return ("(" + expr.format(alias="f") + " OR EXISTS (SELECT 1 FROM work_file_excerpt x "
                    "WHERE x.work_id=i.id AND " + expr.format(alias="x") + "))")

        if query:
            if _UUID.fullmatch(query):
                where.append("lower(i.id)=lower(?)")
                params.append(query)
            else:
                terms = semantic_tokens + id_tokens or [query]
                if scope == "enterprise":
                    # Another owner's active order exposes its heading and opening fields, not draft files.
                    header = "i.id || ' ' || i.subject || ' ' || i.intent || ' ' || COALESCE(json_extract(body,'$.scope'),'')"
                    hits = " OR ".join(f"instr(lower({header}),lower(?))>0" for _ in terms)
                    where.append(f"(i.owner=? OR i.status='goal_met' OR EXISTS (SELECT 1 FROM work wh WHERE wh.id=i.id AND ({hits})))")
                    params.extend([actor, *terms])
                if postgres_enabled():
                    clause = in_facts_or_files("{alias}.text ILIKE ? ESCAPE '!'")
                    terms = ["%" + t.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%" for t in terms]
                else:
                    clause = in_facts_or_files("instr(lower({alias}.text), lower(?)) > 0")
                params.extend(t for term in terms for t in (term, term))
                where.append("(" + " OR ".join([clause] * len(terms)) + ")")
        filtered = "work_ledger_index i"
        ranking, weights = "0", []
        if query and not _UUID.fullmatch(query):
            filtered += " JOIN work_ledger_fts f ON i.rowid=f.rowid"
            # Keep the business ID above newer orders that merely cite it in a receipt.
            # Only score matches before pagination. The index already contains the scope text.
            business = id_tokens[0] if id_tokens else query
            if postgres_enabled():
                scope_hit = "EXISTS (SELECT 1 FROM jsonb_each_text(w0.body::jsonb->'scope') v WHERE v.key NOT IN ('route','goal') AND lower(v.value)=lower(?))"
            else:
                scope_hit = "EXISTS (SELECT 1 FROM json_each(w0.body,'$.scope') v WHERE v.key NOT IN ('route','goal') AND lower(v.value)=lower(?))"
            exact = "lower(i.subject)=lower(?)"
            weights = [business]
            if _CASE_ID.fullmatch(business):
                # _CASE_ID admits only digits, letters, hyphens and underscores.
                pattern = r"(^|[^a-z0-9_-])" + business.lower() + r"([^a-z0-9_-]|$)"
                exact = "lower(i.subject) ~ ?" if postgres_enabled() else "whole_id(?,lower(i.subject))"
                weights = [pattern]
            ranking = (f"CASE WHEN {exact} OR {scope_hit} THEN 500 "
                       "WHEN instr(lower(i.subject),lower(?))>0 THEN 300 "
                       "WHEN instr(lower(f.text),lower(?))>0 THEN 100 "
                       "WHEN EXISTS (SELECT 1 FROM work_file_excerpt x WHERE x.work_id=i.id "
                       "AND instr(lower(x.text),lower(?))>0) THEN 30 ELSE 0 END")
            weights.extend([business, business, business, business])
            for term in semantic_tokens + id_tokens:
                if term.lower() != business.lower():
                    ranking += " + CASE WHEN instr(lower(f.text),lower(?))>0 THEN 10 ELSE 0 END"
                    weights.append(term)
        predicate = " AND ".join(where)
        candidates, total = [], 0
        kinds = self.work.candidate_kinds(owner=actor if scope == "mine" else None,
                                         order_id=query.lower() if _UUID.fullmatch(query) else None)
        if kind:
            kinds = [kind] if kind in kinds else []
        if not kinds:
            return {"items": [], "total": 0, "more": False}
        rules = self.access.template_scope(actor, kinds)
        tags_by_kind = {}
        for name in kinds:
            if (scope == "enterprise" or authorized_only) and name not in rules:
                continue
            store = self.work.store(name)
            tags = rules.get(name, {}).get("tags", list(store.pack.tags))
            if tag and tag not in tags:
                continue
            tags_by_kind[name] = tags
            with store.tx(False) as db:
                total += db.execute(f"SELECT count(*) FROM {filtered} WHERE {predicate}", params).fetchone()[0]
                ranked = filtered
                if weights:
                    ranked += " JOIN work w0 ON w0.id=i.id"
                    if not postgres_enabled() and _CASE_ID.fullmatch(business):
                        db.create_function("whole_id", 2, lambda pattern, s: int(bool(re.search(pattern, s or ""))))
                rows = db.execute(
                    f"SELECT i.id,i.updated,{ranking} AS score FROM {ranked} WHERE {predicate} "
                    "ORDER BY score DESC,i.updated DESC,i.id DESC LIMIT ?", [*weights, *params, offset + limit],
                )
                candidates.extend((score, updated, oid, name) for oid, updated, score in rows)

        candidates.sort(reverse=True)
        page = [(name, oid) for _, _, oid, name in candidates[offset:offset + limit]]
        if not page:
            return {"items": [], "total": total, "more": total > offset + limit}
        by_kind = {}
        for name, oid in page:
            by_kind.setdefault(name, []).append(oid)
        items, child_counts = {}, {}
        page_ids = [oid for _, oid in page]
        page_marks = ",".join("?" for _ in page_ids)
        children = set(self.work.candidate_kinds(parents=page_ids))
        selected = set(by_kind) | children
        # Authorize again after page selection, not from cached location hints.
        visible_kinds = self.access.template_scope(actor, selected)
        for name in selected:
            allowed = name in visible_kinds
            store = self.work.store(name)
            visible, access_args = self._link_visibility(actor, allowed, admin)
            with store.tx(False) as db:
                ids = by_kind.get(name) if allowed or (scope == "mine" and not authorized_only) else None
                if ids:
                    marks = ",".join("?" for _ in ids)
                    # Recheck visibility in the transaction that reads the actual page.
                    rows = db.execute(
                        f"SELECT i.*,w.body FROM {filtered} JOIN work w ON w.id=i.id "
                        f"WHERE i.id IN ({marks}) AND {predicate}", [*ids, *params],
                    ).fetchall()
                    confirmations = {r[0]: (r[1], r[2] or "manual", r[3]) for r in db.execute(
                        "SELECT work_id,actor,mode,event_action FROM (SELECT work_id, "
                        "COALESCE(json_extract(body,'$.dispatched_by'),json_extract(body,'$.by')) AS actor, "
                        "json_extract(body,'$.confirmation_mode') AS mode, json_extract(body,'$.action') AS event_action, "
                        "row_number() OVER (PARTITION BY work_id ORDER BY revision DESC) AS n FROM event "
                        f"WHERE work_id IN ({marks}) AND (json_extract(body,'$.action') IN ('user_confirmed','sent') OR "
                        "(json_extract(body,'$.action') IN ('executed','reconciled_unresolved') AND json_extract(body,'$.status') IN ('done','adopted')) OR "
                        "(json_extract(body,'$.action')='pending_resolved' AND json_extract(body,'$.outcome')='confirmed_done'))) e "
                        "WHERE n=1", ids)}
                    reviews = {tuple(r) for r in db.execute(
                        f"SELECT work_id,step,revision FROM line_review WHERE work_id IN ({marks})", ids)}
                    for row in rows:
                        oid = row["id"]
                        items[name, oid] = self._page_item(db, store, row, actor, allowed,
                                                          tags_by_kind[name], query, confirmations.get(oid), reviews)

                if name not in children:
                    continue
                counts = db.execute(
                    "SELECT json_extract(body,'$.origin.continues') AS parent_id,count(*) FROM work w "
                    "JOIN work_ledger_index i ON i.id=w.id WHERE body!='' AND json_valid(body) "
                    f"AND json_extract(body,'$.origin.continues') IN ({page_marks}) AND {visible} GROUP BY 1",
                    [*page_ids, *access_args])
                for parent, count in counts:
                    child_counts[parent] = child_counts.get(parent, 0) + count

        parents = {}
        for item in items.values():
            if parent := item.get("continues"):
                parents.setdefault(parent["kind"], set()).add(parent["order_id"])
        briefs = {}
        for name, ids in parents.items():
            if name not in self.work.kinds():
                continue
            marks = ",".join("?" for _ in ids)
            visible, access_args = self._link_visibility(actor, self.access.can_access_template(actor, name), admin)
            with self.work.store(name).tx(False) as db:
                for row in db.execute(f"SELECT id AS order_id,intent,subject,status,owner FROM work_ledger_index i "
                                      f"WHERE id IN ({marks}) AND {visible}", [*ids, *access_args]):
                    briefs[name, row["order_id"]] = {"kind": name, **dict(row)}
        for item in items.values():
            parent = item.get("continues")
            if parent:
                parent = briefs.get((parent["kind"], parent["order_id"]))
                if parent:
                    item["continues"] = parent
                else:
                    item.pop("continues")
            item["continues_summary"] = (parent["subject"] or parent["intent"]) if parent else None
            item["continued_count"] = child_counts.get(item["order_id"], 0)
        return {"items": [items[key] for key in page if key in items], "total": total, "more": total > offset + limit}

    @staticmethod
    def _link_visibility(actor, permitted, admin):
        if not permitted:
            return "i.owner=?", [actor]
        if admin:
            return "1=1", []
        return "(i.owner=? OR (i.status='goal_met' AND i.visibility='enterprise_archive'))", [actor]

    @staticmethod
    def _page_item(db, store, row, actor, permitted, tags, query, confirmation, reviews):
        oid, owner = row["id"], row["owner"]
        doc = archive.read_document(db, row["body"])
        view = store.render(doc)
        origin = doc.get("origin") or {}
        frozen = (view.get("frozen") or {}).get("step")
        lamps = []
        for s in view["steps"]:
            state = "pending" if s["id"] == frozen else s["state"]
            waiting = s.get("waiting_confirm") or (
                not frozen and state == "todo" and s["kind"] == "action" and (oid, s["id"], doc["revision"]) in reviews)
            lamps.append({"id": s["id"], "label": s["label"], "kind": s["kind"], "state": state,
                          "waiting_confirm": bool(waiting), "optional": bool(s.get("optional"))})
        done = sum(lamp["state"] == "done" for lamp in lamps)
        item = {
            "kind": store.kind, "tags": tags, "order_id": oid, "owner": owner, "role": "owner" if owner == actor else "enterprise",
            "domain": row["domain"], "status": row["status"], "version": row["version"], "intent": row["intent"],
            "outcome": view["outcome"], "next": view.get("next"),
            "updated": row["updated"], "revision": row["revision"], "subject": view["subject"], "title": view["title"],
            "opening_values": {k: v for k, v in doc.get("scope", {}).items() if k not in {"route", "goal"}},
            "read_only_completion": view["goal_met"] and done > 0 and not view["external_attempted"] and all(
                s["kind"] in {"capture", "action"} and s["provenance"] == "system_issued"
                for s in view["steps"] if s["state"] == "done"
            ),
            "result_summary": view["result_summary"],
            "result_summary_step": view.get("result_summary_step"),
            "result_conclusion": view["result_conclusion"], "transport_summary": view["transport_summary"],
            "confirmed_by": confirmation[0] if confirmation else None,
            "last_source_at": max((s["recorded_at"] for s in view["result_sources"] if s.get("recorded_at")), default=None),
            **{k: view[k] for k in ("external_attempt_count", "external_adopted_count",
                                    "external_error_count",
                                    "external_receipt_count", "external_unadopted_count")},
            "confirmation_mode": confirmation[1] if confirmation else None,
            "confirmation_event": confirmation[2] if confirmation else None, "continues": None,
            "lamps": lamps, "lit_count": done, "done_count": done, "total_count": len(lamps),
            "skipped_count": sum(lamp["state"] == "skipped" for lamp in lamps),
            "can_write": owner == actor and permitted, "can_approve": owner == actor and permitted and row["status"] != "goal_met",
            "can_delete": owner == actor and permitted and row["status"] != "pending",
        }
        if owner != actor and not view["goal_met"]:
            # Share only an explicitly adopted stage, never an unfinished draft or raw payload.
            stages = [s for s in view["steps"] if s.get("receipt_ids") and s.get("summary")]
            item.update(result_fields(stages))
        if origin.get("continues"):
            item["continues"] = {"kind": origin.get("continues_kind") or store.kind, "order_id": origin["continues"]}
        if owner == actor and origin.get("kind") == "session" and origin.get("session_id"):
            item["origin_session_id"] = origin["session_id"]
        if query and (owner == actor or row["status"] == "goal_met") and (matches := _extract_matches(db, doc, view, query)):
            item["matches"] = matches
        return item

    def _visible_owner(self, db, actor: str, kind: str, order_id: str, *, require_goal_met: bool = True) -> str:
        row = db.execute(
            "SELECT owner, status, visibility FROM work_ledger_index WHERE id=?",
            (order_id,),
        ).fetchone()
        if not row:
            raise Missing("没有可见的归档交付单")
        owner, st, visibility = row
        if owner != actor and not self.access.can_access_template(actor, kind):
            raise Missing("没有可见的归档交付单")
        if require_goal_met:
            allowed = st == "goal_met" and (
                actor == owner or visibility == "enterprise_archive" or self.access.is_admin(actor)
            )
        else:
            allowed = actor == owner or (
                st == "goal_met" and (visibility == "enterprise_archive" or self.access.is_admin(actor))
            )
        if not allowed:
            raise Missing("没有可见的归档交付单")
        return owner

    def archived_outcome(self, actor, kind, order_id, revision):
        """Read the referenced outcome without fetching the dialogue or action preview."""
        store = self.work.store(kind)
        with store.tx(False) as db:
            owner = self._visible_owner(db, actor, kind, order_id)
            doc = store.load(db, owner, order_id)
            target = archive.document_at(db, doc, revision) if revision != doc["revision"] else doc
            return store.render(target)["outcome"]

    def archived(self, actor, kind, order_id, revision=None, *, allow_in_progress: bool = False):
        store = self.work.store(kind)
        is_admin = self.access.is_admin(actor)
        with store.tx(False) as db:
            owner = self._visible_owner(db, actor, kind, order_id, require_goal_met=not allow_in_progress)
            doc = store.load(db, owner, order_id)
            current_rev = doc["revision"]
            historical = revision is not None and int(revision) != current_rev
            target_rev = int(revision) if historical else current_rev
            target = archive.document_at(db, doc, target_rev) if historical else doc
            last_confirmation = db.execute(
                "SELECT json_extract(body,'$.at') FROM event WHERE work_id=? AND revision<=? "
                "AND json_extract(body,'$.action')='user_confirmed' ORDER BY revision DESC LIMIT 1",
                (order_id, target_rev),
            ).fetchone()
            view = store.render(target)
            if historical:
                from pulla.work.view import annotate_history
                annotate_history(view, doc)
            role = "owner" if owner == actor else "enterprise"
            origin = doc.get("origin") or {}
            has_dialogue = bool(
                origin.get("kind") == "session" and origin.get("session_id")
            ) or bool(db.execute("SELECT 1 FROM work_dialogue_snapshot WHERE work_id=?", (order_id,)).fetchone())
            writable = owner == actor and not historical and self.access.can_access_template(actor, kind)
            preview = None
            if writable and not doc.get("pending"):
                from pulla.work import line as _line
                cur_step = _line.current(doc)
                if cur_step and cur_step in (doc.get("actions") or []):
                    row = db.execute(
                        "SELECT body FROM line_review WHERE work_id=? AND step=? AND revision=?",
                        (order_id, cur_step, doc["revision"]),
                    ).fetchone()
                    if row:
                        preview = store.action_preview(doc, cur_step, row[0])
                        for s in view["steps"]:
                            if s["id"] == cur_step:
                                s["waiting_confirm"] = True
            result = {
                "owner": owner,
                "role": role,
                "can_write": writable,
                "can_approve": writable,
                "current_revision": current_rev,
                "result_summary": view["result_summary"],
                "result_summary_step": view.get("result_summary_step"),
                "result_conclusion": view["result_conclusion"], "transport_summary": view["transport_summary"],
                "last_confirmed_at": last_confirmation[0] if last_confirmation else None,
                "historical": historical,
                "has_dialogue": has_dialogue,
                "preview": preview,
                **{
                    k: view[k]
                    for k in (
                        "order_id",
                        "intent",
                        "subject",
                        "kind",
                        "template_version",
                        "visibility",
                        "revision",
                        "title",
                        "steps",
                        "closed_steps",
                        "outcome",
                        "unresolved_receipts",
                        "external_receipt_count", "external_unadopted_count",
                        "external_write_count", "external_error_count", "external_requests", "external_attempt_count", "external_adopted_count", "result_sources",
                        "external_attempted",
                        "last_external_write",
                        "last_external_write_at",
                        "status",
                        "goal_met",
                        "frozen",
                        "history_count",
                    )
                },
            }
            if origin.get("continues"):
                result["continues"] = {
                    "order_id": origin["continues"],
                    "kind": origin.get("continues_kind") or kind,
                }
        return self.work._enrich_lineage(actor, result, allow_enterprise=True, is_admin=is_admin)

    def history(self, actor, kind, order_id, *, before=None, limit=50):
        store = self.work.store(kind)
        with store.tx(False) as db:
            self._visible_owner(db, actor, kind, order_id, require_goal_met=False)
            return store.events(db, order_id, before=before, limit=limit)

    def origin_info(self, actor, kind, order_id):
        store = self.work.store(kind)
        with store.tx(False) as db:
            owner = self._visible_owner(db, actor, kind, order_id, require_goal_met=False)
            doc = store.load(db, owner, order_id)
            saved = archive.read_dialogue(db, order_id)
            # Only completion moves the boundary. Renames and later references do not.
            event = db.execute(
                "SELECT json_extract(body,'$.at') FROM event WHERE work_id=? "
                "AND CAST(json_extract(body,'$.goal_met') AS TEXT) IN ('1','true') "
                "ORDER BY revision DESC LIMIT 1", (order_id,),
            ).fetchone() if archive.status(doc) == "goal_met" else None
            return {
                "archived_at": event[0] if event else None,
                "owner": owner,
                "origin": dict(doc.get("origin") or {}),
                "saved": saved,
            }

    def artifact(self, actor, kind, order_id, sha, revision=None):
        share = self.archived(actor, kind, order_id, revision=revision)
        return self._artifact_from_share(actor, share, sha)

    @staticmethod
    def _artifact_name(step, sha):
        for f in [*step["files"], *(f for r in step.get("receipts", ()) for f in r["files"])]:
            if f["sha256"] == sha:
                return f.get("filename") or ""
        if not step.get("receipts") and sha == step["evidence"].get("receipt_document"):
            return "receipt.json"  # Legacy actions recorded the document separately.
        return None

    def _artifact_from_share(self, actor, share, sha):
        """Reuse a server-rendered revision, checking visibility again when reading each blob."""
        kind, oid = share["kind"], share["order_id"]
        for step in [*share["steps"], *share.get("closed_steps", [])]:
            if self._artifact_name(step, sha) is not None:
                store = self.work.store(kind)
                with store.tx(False) as db:
                    self._visible_owner(db, actor, kind, oid)
                    return store.blob(db, share, sha)
        raise Missing("该原件未列入归档交付单")

    def artifact_text(self, actor, kind, order_id, sha, *, offset=0, limit=32000, revision=None, sheet=0, **table):
        share = self.archived(actor, kind, order_id, revision=revision)
        for step in [*share["steps"], *share.get("closed_steps", [])]:
            filename = self._artifact_name(step, sha)
            if filename is not None:
                break
        else:
            raise Missing("该原件未列入归档交付单")
        store = self.work.store(kind)
        with store.tx(False) as db:
            page = archive.read_text_page(db, order_id, sha, offset=offset, limit=limit, filename=filename, sheet=sheet, **table)
        from pulla.work.view import evidence_metadata
        page.update(revision=share["revision"], current_revision=share["current_revision"],
                    sources=[{"id": step["id"], **evidence_metadata(step),
                              **({"later_status": step["later_status"]} if step.get("later_status") else {})}])
        return page

    def friction(self, kind, version):
        store = self.work.store(kind)
        with store.tx(False) as db:
            (total,) = db.execute(
                "SELECT count(*) FROM work_ledger_index WHERE version = ?", (version,)
            ).fetchone()
            rows = db.execute(
                "SELECT e.work_id,e.body FROM event e JOIN work_ledger_index i ON i.id=e.work_id "
                "WHERE i.version = ? ORDER BY e.revision",
                (version,),
            )
            steps = {}
            reason_counts: dict[tuple[str, str], int] = {}
            reason_order: list[tuple[str, str]] = []
            fallback_orders: set[tuple[str, str]] = set()
            affected: dict[tuple[str, str], set[str]] = {}
            for order_id, raw in rows:
                event = json.loads(raw)
                stage = event.get("stage")
                if not stage:
                    continue
                counts = steps.setdefault(
                    stage, dict(redo=0, skipped=0, step_closed=0, sent=0, failed=0, pending=0, fallback=0)
                )
                action = event["action"]
                if action == "slot_changed" and event.get("fallback") is True:
                    key = (order_id, stage)
                    if key not in fallback_orders:
                        fallback_orders.add(key)
                        counts["fallback"] += 1
                if action in {"redo", "skipped"}:
                    affected.setdefault((stage, action), set()).add(order_id)
                if action == "redo" and event.get("reason"):
                    cleaned = " ".join(str(event["reason"]).split())[:160]
                    if cleaned:
                        key = (stage, cleaned)
                        if key not in reason_counts:
                            reason_order.append(key)
                        reason_counts[key] = reason_counts.get(key, 0) + 1
                if action in counts:
                    counts[action] += 1
                if action == "executed" and event.get("status") == "failed":
                    counts["failed"] += 1
            for stage, counts in steps.items():
                counts.update(
                    redo_rate=len(affected.get((stage, "redo"), ())) / total if total else 0,
                    skip_rate=len(affected.get((stage, "skipped"), ())) / total if total else 0,
                    failed_rate=counts["failed"] / counts["sent"] if counts["sent"] else 0,
                    pending_rate=counts["pending"] / counts["sent"] if counts["sent"] else 0,
                    fallback_rate=counts["fallback"] / total if total else 0,
                )
        ranked = sorted(
            reason_order,
            key=lambda k: (reason_counts[k], reason_order.index(k)),
            reverse=True,
        )
        reasons = [
            {"step": stage, "reason": text, "count": reason_counts[(stage, text)]}
            for stage, text in ranked[:12]
        ]
        return {
            "kind": kind,
            "version": version,
            "orders": total,
            "steps": steps,
            "redo_reasons": reasons,
        }


_STATUS_CN = {
    "pending": "等待外部回执",
    "in_progress": "办理中",
    "open": "办理中",
}


def markdown(share, *, events=None):
    """Export the delivery summary and original file names."""
    outcome = share.get("outcome")
    if share.get("status") == "goal_met" or share.get("goal_met"):
        heading = archive_label(outcome)
    else:
        heading = _STATUS_CN.get(share.get("status"), "办理中")
        if extra := details(outcome):
            heading += " · " + extra
    lines = [f"# {share.get('subject') or share.get('intent') or share.get('title') or '工单成果'}", "",
             f"{heading} · r{share.get('revision') or 1}", ""]
    if (outcome or {}).get("endpoint"):
        lines.insert(2, outcome["endpoint"])
    if share.get("historical"):
        lines.extend([f"历史修订 r{share.get('revision')}", ""])
    for removed in share.get("closed_steps") or []:
        lines.append(f"- 已移出「{removed['label']}」")
    for receipt in share.get("unresolved_receipts") or []:
        state = {"unresolved": "待核对，勿重发", "received": "已收到外部回执", "done": "已执行", "absent": "未执行", "failed": "失败"}.get(
            receipt.get("status"), "状态未知")
        ver = receipt.get("verification") if isinstance(receipt.get("verification"), dict) else {}
        if receipt.get("provenance") == "manual_verified" or ver.get("source") == "manual_verification":
            v_by = ver.get("verified_by") or receipt.get("verified_by") or "人工办理人"
            v_at = ver.get("verified_at") or receipt.get("verified_at") or ""
            v_note = ver.get("note") or receipt.get("note") or ""
            meta = f"核实人：{v_by}" + (f"，时间：{v_at}" if v_at else "") + (f"，依据：{v_note}" if v_note else "")
            lines.append(f"- 移出前尝试发送的请求 {receipt.get('request', '')} · {state} · 人工核实（{meta}；无外部接口终态回执）")
        else:
            lines.append(f"- 移出前尝试发送的请求 {receipt.get('request', '')} · {state}")
    if share.get("closed_steps") or share.get("unresolved_receipts"):
        lines.append("")
    for step in share.get("steps") or []:
        lines.extend([f"## {step.get('label') or step.get('id')}", ""])
        if step.get("kind") == "sub_order" and (step.get("sub_order") or {}).get("order_id"):
            sub = step.get("sub_order") or (step.get("evidence") or {}).get("sub_order") or {}
            mode = f"手动挂载 r{sub.get('revision')}" if sub.get("mode") == "attached" else "自动派生"
            lines.extend([f"子工单：{sub.get('subject', '')} · {mode}", ""])
            if sub.get("has_fallback"):
                lines.extend(["> 提示：子工单包含自述替代步骤", ""])
        if step.get("is_fallback"):
            lines.extend(["> 来源：自述替代提交（非外部系统签发）", ""])
        if step.get("receipt_modified"):
            lines.extend(["> 回执被修改过" + (" · " + step["modification_note"] if step.get("modification_note") else ""), ""])
        if step.get("stale_receipt_adopted"):
            ids = "、".join(step["stale_receipt_ids"])
            lines.extend([f"> 沿用历史回执 {ids}" + (" · " + step["stale_receipt_note"] if step.get("stale_receipt_note") else ""), ""])
        if statuses := _adopted_http_statuses([step]):
            lines.extend([f"> 已采纳外部写入回执 · {statuses}", ""])
        evidence = [f"{label}：{step[key]}" for key, label in (
            ("recorded_revision", "原件登记修订"), ("recorded_at", "原件登记时间"),
            ("snapshot_version", "快照版本"), ("captured_at", "取得快照"),
            ("sent_at", "尝试发送"), ("executed_at", "外部写入"), ("reconciled_at", "回查"),
        ) if step.get(key) is not None]
        if evidence:
            lines.extend([" · ".join(evidence), ""])
        ver = step.get("verification") if isinstance(step.get("verification"), dict) else {}
        ev = step.get("evidence") or {}
        if step.get("provenance") == "manual_verified" or ver.get("source") == "manual_verification":
            v_by = ver.get("verified_by") or ev.get("verified_by") or step.get("confirmed_by") or "人工办理人"
            v_at = ver.get("verified_at") or ev.get("verified_at") or ""
            v_note = ver.get("note") or ev.get("note") or ""
            block = ["> 人工核实登记（未收到外部接口终态回执）", f"> - 核实人：{v_by}"]
            if v_at:
                block.append(f"> - 核实时间：{v_at}")
            if v_note:
                block.append(f"> - 核实依据：{v_note}")
            lines.extend([*block, ""])
        elif ver.get("source") == "external_api" and ver.get("request_id"):
            ref_part = f"，外部单号：{ver['external_ref']}" if ver.get("external_ref") else ""
            lines.extend([f"> 外部接口回执（请求号：{ver['request_id']}{ref_part}）", ""])
        if step.get("confirmation_mode") == "full_auto":
            lines.extend([f"> {step.get('confirmed_by') or '办理人'} 授权全自动执行", ""])
        if step.get("kind") == "delivery" and (step.get("evidence") or {}).get("provisional") is True:
            lines.append("暂用待补 · " + str(step["evidence"].get("provisional_note") or ""))
        summary = step.get("summary")
        if summary:
            lines.extend([str(summary), ""])
        for file in step.get("files") or []:
            label = " · 补充文件" if file.get("file_source") == "supplemental" else ""
            lines.append(f"- {file.get('filename') or '未命名文件'}{label}")
        if step.get("skip_reason"):
            lines.append(f"已跳过：{step['skip_reason']}")
        lines.append("")
    return "\n".join(lines)
