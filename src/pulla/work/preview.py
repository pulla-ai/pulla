"""Identify the source and target of a sealed write on the order's published route."""

from pulla.work import line


_BUILTIN_SYSTEM_NAMES = {
    "starters.finance.post_month_close": "本地关账系统",
    "starters.finance.read_period_snapshot": "本地关账系统",
    "starters.contract.issue_procurement_approval": "采购审批台",
    "starters.contract.read_vendor_profile": "采购审批台",
}


def _source(pack, slot, handler_name=None):
    handler = None
    if handler_name:
        handler = pack.action_handlers(slot.id).get(handler_name) or pack.capture_handlers(slot.id).get(handler_name)
    if handler is None:
        handler = (pack.actions if slot.kind == "action" else pack.captures).get(slot.id)
    spec = getattr(handler, "spec", {})
    cap = next((c for c in slot.bound_capabilities() if c.name == handler_name), None) if handler_name else None
    reference = spec.get("connector_tool") or (cap.connector_tool if cap else "") or slot.connector_tool
    eff_handler = handler_name or slot.handler
    namespace, separator, _ = eff_handler.partition(".")
    explicit_name = str(getattr(handler, "system_name", "") or "").strip()
    mapped = explicit_name or _BUILTIN_SYSTEM_NAMES.get(eff_handler, "")
    # Generated handler names (e.g. connector.step) describe local bindings, not systems.
    if mapped:
        builtin = mapped
    elif namespace == "starters":
        builtin = "内置业务系统"
    else:
        builtin = namespace if separator and not spec and namespace != "connector" else ""
    return reference, spec.get("credential_slot") or (cap.credential_slot if cap else "") or slot.credential_slot, builtin


def current_snapshot(pack, doc, step, handler_name=None):
    return (snapshot_slot(pack, doc, step, handler_name=handler_name) or {}).get("data")


def snapshot_slot(pack, doc, step, handler_name=None):
    action = pack.slot(step)
    cap = next((c for c in action.bound_capabilities() if c.name == handler_name), None) if handler_name else None
    handler = (pack.action_handlers(step).get(handler_name) if handler_name else None) or pack.actions.get(step)
    explicit = (cap.compare_step if cap else "") or action.compare_step or getattr(handler, "spec", {}).get("compare_step")
    route = doc["line"]
    if not explicit or step not in route or explicit not in route[:route.index(step)]:
        return None
    if pack.slot(explicit).kind != "capture" or line.states(doc)[explicit] != line.DONE:
        return None
    value = doc["slots"].get(explicit)
    if value and len(value.get("receipt_ids", ())) <= 1 and value.get("provenance") != "self_reported":
        return value
    return None


def action_target(pack, step, prepared, handler_name=None):
    reference, credential, namespace = _source(pack, pack.slot(step), handler_name=handler_name)
    system = pack.connector_names.get(reference) or reference.split(".", 1)[0] or credential or namespace
    return {"system": system, "identifier": str(prepared.get("target_identifier") or "")}
