"""Boundary between work orders and skills.

Work orders record what was delivered (immutable facts on the line).
Skills record how to do the same kind of work faster next time.

A skill is guidance. It must not close a slot, confirm evidence, or execute a
core advancement action. Those stay on the work order. Enterprise skills are managed separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime


def cannot_close_slot():
    raise PermissionError("技能不能关闭或填写工单槽位；交付和核心推进由工单执行")


@dataclass
class SkillDraft:
    name: str
    body: str
    source_order_id: str | None = None
    notes: str = ""


@dataclass
class SkillRecord:
    name: str
    body: str
    version: int
    source_order_id: str | None
    saved_at: str
    notes: str = ""


class SkillJournal:
    """In-memory journal used until the account skill store is migrated."""

    def __init__(self):
        self._items: dict[str, list[SkillRecord]] = {}

    def save(self, draft: SkillDraft) -> SkillRecord:
        if not draft.name.strip() or not draft.body.strip():
            raise ValueError("技能需要名称和正文")
        history = self._items.setdefault(draft.name, [])
        record = SkillRecord(
            name=draft.name,
            body=draft.body,
            version=len(history) + 1,
            source_order_id=draft.source_order_id,
            saved_at=datetime.now(UTC).isoformat(),
            notes=draft.notes,
        )
        history.append(record)
        return record

    def current(self, name: str) -> SkillRecord | None:
        history = self._items.get(name) or []
        return history[-1] if history else None

    def history(self, name: str) -> list[SkillRecord]:
        return list(self._items.get(name) or [])
