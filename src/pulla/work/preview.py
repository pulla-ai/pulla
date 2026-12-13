"""Identify the source and target of a sealed write on the order's published route."""

from pulla.work import line


def _source(pack, slot):
    handler = (pack.actions if slot.kind == "action" else pack.captures).get(slot.id)
    spec = getattr(handler, "spec", {})
    reference = spec.get("connector_tool") or slot.connector_tool
    namespace, separator, _ = slot.handler.partition(".")
    # Generated handler names (e.g. connector.step) describe local bindings, not systems.
    builtin = namespace if separator and not spec and namespace != "connector" else ""
    return reference, spec.get("credential_slot") or slot.credential_slot, builtin


def current_snapshot(pack, doc, step):
    return (snapshot_slot(pack, doc, step) or {}).get("data")


def snapshot_slot(pack, doc, step):
    action = pack.slot(step)
    reference, credential, namespace = _source(pack, action)
    explicit = action.compare_step or getattr(pack.actions.get(step), "spec", {}).get("compare_step")
    best, best_rank = None, 0
    states = line.states(doc)
    route = doc["line"]
    if step not in route:
        return None
    for sid in reversed(route[:route.index(step)]):
        slot = pack.slot(sid)
        if slot.kind != "capture" or states[sid] != line.DONE:
            continue
        value = doc["slots"][sid]
        if value.get("provenance") == "self_reported":
            continue
        if explicit:
            if sid == explicit:
                return value
            continue
        if value.get("data") is None:
            continue
        ref, cred, ns = _source(pack, slot)
        if reference and ref:
            if reference.split(".", 1)[0] == ref.split(".", 1)[0]:
                return value
        elif credential and cred:
            if credential == cred and best_rank < 2:
                best, best_rank = value, 2
        elif namespace and namespace == ns and best_rank < 1:
            best, best_rank = value, 1
    return best


def action_target(pack, step, prepared):
    reference, credential, namespace = _source(pack, pack.slot(step))
    system = pack.connector_names.get(reference) or reference.split(".", 1)[0] or credential or namespace
    identifiers = ("ticketid", "ticketkey", "issuekey", "issueid", "orderid", "orderno", "ordernumber",
                   "sku", "skuid", "ticketno", "workorderno", "businessid", "billno", "documentid",
                   "recordid", "单号", "订单号", "工单号", "id", "key")
    for values in (prepared.get("after"), prepared.get("proposal"), prepared):
        if not isinstance(values, dict):
            continue
        keys = {key.replace("_", "").replace("-", "").lower(): value for key, value in values.items()}
        for key in identifiers:
            value = keys.get(key)
            if type(value) in (str, int) and str(value).strip():
                return {"system": system, "identifier": str(value)}
    return {"system": system, "identifier": ""}
