"""WorkSurface implemented by the independent work-order engine."""

from __future__ import annotations

from pulla.executor.attention import focus
from pulla.executor.protocol import Delivery, Rejection
from pulla.work.errors import Blocked, Conflict, Frozen, Missing
from pulla.work.service import WorkService


class EngineSurface:
    def __init__(self, service: WorkService):
        self.service = service

    def _kind(self, actor: str, order_id: str, kind: str | None):
        if kind:
            return kind
        found, _ = self.service.locate(actor, order_id)
        return found

    def read(self, actor, order_id, *, kind=None, revision=None):
        kind = self._kind(actor, order_id, kind)
        return self.service.read(actor, kind, order_id, revision=revision)

    def _rejection(self, actor, kind, order_id, slot, exc):
        try:
            view = self.service.read(actor, kind, order_id)
        except Missing:
            view = {"order_id": order_id, "kind": kind, "steps": [], "next": str(exc)}
        detail = getattr(exc, "detail", None) or {}
        return Rejection(
            slot=detail.get("slot", slot),
            reason=detail.get("reason", "conflict"),
            message=str(exc),
            missing=list(detail.get("missing") or []),
            view=view,
            attention=focus(view) if view.get("steps") is not None else str(exc),
        )

    def submit(self, actor, delivery: Delivery):
        kind = self._kind(actor, delivery.order_id, delivery.kind)
        try:
            result = self.service.put(
                actor,
                kind,
                delivery.order_id,
                delivery.slot,
                data=delivery.data,
                files=delivery.files,
                uploads=delivery.uploads,
                receipt_ids=delivery.receipt_ids,
                confirm_stale_receipt=delivery.confirm_stale_receipt, stale_receipt_note=delivery.stale_receipt_note,
                confirm_modified_receipt=delivery.confirm_modified_receipt,
                modification_note=delivery.modification_note, keep_open=delivery.keep_open,
                revision=delivery.revision,
                create_only=delivery.revision is None,
            )
            # Attach a full view so the executor can re-centre on what is still missing.
            view = self.service.read(actor, kind, delivery.order_id)
            return view | {k: result[k] for k in ("cleared", "states", "parent_lit", "submitted_receipt") if k in result}
        except (Blocked, Frozen, Conflict) as exc:
            store = self.service.store(kind)
            from pulla.work.records import now
            with store.tx() as db:
                store.load(db,actor,delivery.order_id)
                db.execute("INSERT INTO work_rejection VALUES(?,?,?,?)",(delivery.order_id,delivery.slot,str(exc),now()))
            return self._rejection(actor, kind, delivery.order_id, delivery.slot, exc)

    def confirm(self, actor, order_id, stage, revision, *, kind=None):
        kind = self._kind(actor, order_id, kind)
        try:
            return self.service.confirm(actor, kind, order_id, stage, revision)
        except (Blocked, Frozen, Conflict) as exc:
            return self._rejection(actor, kind, order_id, stage, exc)
