"""On-demand projection of an archive. No replay, extra model call or background indexing."""
import json

from pulla.work.connector_policy import redact_material


def process_page(share, dialogue, events, *, offset, limit, step=None):
    entries = []
    for row in (*share["steps"], *share.get("closed_steps", [])):
        sid = row["id"]
        entries.append({"role": "requirement", "step": sid, "name": row["label"],
                        "text": row.get("description", ""), "expected_files": row.get("expected_files", []),
                        "files": row.get("files", []), "state": row.get("state")})
        for receipt in row.get("receipts", []):
            # Include superseded and unadopted attempts. Bodies stay in the original artifact.
            entries.append({"role": "receipt", "step": sid, "created_at": receipt.get("recorded_at"),
                            "revision": receipt.get("recorded_revision"),
                            **{k: receipt[k] for k in ("receipt_id", "request_id", "handler", "http_status",
                               "adopted", "sha256", "files", "truncated", "captured_at", "executed_at", "reconciled_at") if k in receipt}})
    for event in reversed(events):
        entries.append({"role": "event", "created_at": event.get("at"), "step": event.get("stage"), **event})
    for message in (dialogue or {}).get("items", []):
        text = redact_material(message["text"])
        if len(text) <= 6000:
            entries.append({**message, "text": text})
        else:
            entries.extend({**message, "text": text[i:i + 6000], "text_offset": i, "text_length": len(text)}
                           for i in range(0, len(text), 6000))
    if step:
        entries = [e for e in entries if (e.get("step") or e.get("slot")) == step]
    entries.sort(key=lambda e: e.get("created_at") or "")
    offset, limit = max(0, offset), min(50, max(1, limit))
    # Leave room for the tool envelope. Split long chat messages without losing any text.
    def fit(rows):
        size = 0
        for count, item in enumerate(rows):
            size += len(json.dumps(item, ensure_ascii=False).encode())
            if count and size > 32_000:
                return count
        return len(rows)

    offset = min(offset, len(entries))
    previous = entries[max(0, offset - limit):offset]
    page = entries[offset:offset + limit]
    page = page[:fit(page)]
    end = offset + len(page)
    return {
        **{k: share[k] for k in ("order_id", "kind", "title", "intent", "subject", "template_version", "revision")},
        "view": "process", "read_only": True, "items": page, "total": len(entries), "offset": offset, "limit": limit, "step": step,
        "previous_offset": offset - fit(previous[::-1]) if offset else None,
        "next_offset": end if end < len(entries) else None,
        "dialogue": ("snapshot" if dialogue["archived"] else "live") if dialogue else "unavailable",
        "tool_records": "summary" if any(e["role"] == "tool" for e in entries) else "unavailable",
    }
