"""Local substitutes for sealed capabilities during an interactive lamp rehearsal."""

from dataclasses import replace

from pulla.work.declaration import load_pack
from pulla.work.pack import ActionResult


class SampleCapture:
    def capture(self, doc, proposal=None):
        return {"summary": "已读取预演快照", "order": doc["order_id"]}


class SampleAction:
    def __init__(self, delayed):
        self.delayed = delayed

    def prepare(self, doc, proposal):
        return {"summary": "将本次办理结果写入模拟目标", "after": proposal}

    def execute(self, doc, prepared, request):
        return ActionResult("pending", request) if self.delayed else ActionResult("received", request, {"模拟回执": request})

    def reconcile(self, doc, request):
        return ActionResult("received", request, {"模拟回执": request})


def rehearsal_pack(body, route_id, *, delayed=False):
    # Rehearse the selected route even while other routes are under construction.
    # Test-handler integration and opening conditions are checked separately.
    route = next((r for r in body["routes"] if r["id"] == route_id), None)
    if not route or not route["steps"]:
        raise ValueError("请选择至少包含一个步骤的路线")
    selected = set(route["steps"])
    slots = [
        dict(slot, label=slot.get("label") or "未命名步骤", description=slot.get("description") or "预演交付")
        for slot in body["slots"] if slot["id"] in selected
    ]
    pack = load_pack({
        "kind": "studio_preview",
        "title": body.get("title") or "未命名模板",
        "slots": slots,
        "routes": [dict(route, available_when={})],
        "goals": body["goals"],
    }, require_handlers=False)
    return replace(
        pack,
        step_captures={s.id: {c.name: SampleCapture() for c in s.bound_capabilities() if c.kind == "capture"}
                       for s in pack.slots},
        step_actions={s.id: {c.name: SampleAction(delayed) for c in s.bound_capabilities() if c.kind == "action"}
                      for s in pack.slots},
        captures={s.id: SampleCapture() for s in pack.slots if s.kind == "capture"},
        actions={s.id: SampleAction(delayed) for s in pack.slots if s.kind == "action"},
    )


def sub_order_samples(pack):
    """Model child completion inside the rehearsal database, never run real child effects."""
    routes = {}
    for slot in pack.slots:
        if slot.kind == "sub_order":
            routes.setdefault(slot.sub_kind, set()).add(slot.sub_route or "standard")
    return [load_pack({
        "kind": kind, "title": "子工单归档预演",
        "slots": [{"id": "sample", "label": "模拟归档", "kind": "delivery", "description": "仅用于预演",
                   "expected_files": ["sub_order_preview.txt"]}],
        "routes": [{"id": route, "label": "模拟完成", "steps": ["sample"]} for route in sorted(names)],
        "goals": {route: "模拟完成" for route in names},
    }) for kind, names in routes.items()]
