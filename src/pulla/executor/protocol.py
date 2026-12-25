"""The only interface an Agent harness needs.

The work order lives outside the harness and is kept by the enterprise. An
executor may read the current slots, submit a delivery, and if the delivery is
refused, it is told exactly what is still missing. That refusal is how attention
is pulled back after context compression: the message names the missing fact,
not a quality score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Delivery:
    order_id: str
    slot: str
    data: dict[str, Any] = field(default_factory=dict)
    files: list[dict[str, str]] = field(default_factory=list)
    uploads: dict[str, bytes] = field(default_factory=dict)
    kind: str | None = None
    revision: int | None = None
    receipt_ids: list[str] | None = None
    confirm_modified_receipt: bool = False
    modification_note: str = ""
    keep_open: bool = False
    confirm_stale_receipt: bool = False
    stale_receipt_note: str = ""


@dataclass(frozen=True)
class Rejection:
    """A delivery or action was refused. `missing` and `message` name what to do first."""

    slot: str
    reason: str
    message: str
    missing: list[str]
    view: dict[str, Any]
    attention: str


# OrderView is the rendered work-order dict produced by pulla.work.view.view.
OrderView = dict[str, Any]


class WorkSurface(Protocol):
    """Read slots, submit deliveries, and receive a pull-back when refused."""

    def read(self, actor: str, order_id: str, *, kind: str | None = None) -> OrderView: ...

    def submit(self, actor: str, delivery: Delivery) -> OrderView: ...

    def confirm(self, actor: str, order_id: str, stage: str, revision: int, *, kind: str | None = None) -> OrderView: ...
