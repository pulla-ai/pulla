"""The same ordered steps for the workbench and any executor."""

import json

from pulla.work import line, parameters
from pulla.work.errors import Conflict, Missing
from pulla.work.outcome import actual_endpoint, summarize
from pulla.work.pack import BusinessPack
from pulla.work.parameters import is_locked_binding, proposal_fields


READS_FIELD = {
    "type": "array", "minItems": 1, "maxItems": 12,
    "description": "同一步的独立查询并行读取，每项指定读取 handler 和可选 proposal。按请求顺序返回 read_results，失败项可单独重查。",
    "items": {"type": "object", "required": ["handler"], "properties": {
        "handler": {"type": "string"}, "proposal": {"type": "object"},
    }},
}


def agent_receipts(view, *, read_with="ReadWorkFile(sha256, offset) / RestoreWorkFile(sha256)"):
    """Inline each receipt once, newest first. Keep large originals addressable by digest."""
    remaining = 72 * 1024
    current = view.get("receipt") or {}

    def present(receipt):
        nonlocal remaining
        if "raw_body" not in receipt:
            return receipt
        size = len(json.dumps(receipt["raw_body"], ensure_ascii=False).encode())
        if size <= remaining and not receipt.get("newer_receipt_id"):
            remaining -= size
            return receipt
        meta = {k: v for k, v in receipt.items() if k != "raw_body"}
        meta.update(body_inline=False, body_json_bytes=size, read_with=read_with)
        return meta

    out = dict(view)
    if current:
        out["receipt"] = present(current)
    for key in ("steps", "closed_steps", "not_reached_steps"):
        if key not in view:
            continue
        out[key] = []
        for row in reversed(view[key]):
            if row.get("receipts"):
                originals = []
                for receipt in reversed(row["receipts"]):
                    if current and receipt["receipt_id"] == current["receipt_id"]:
                        originals.append({k: v for k, v in receipt.items() if k != "raw_body"})
                    else:
                        originals.append(present(receipt))
                row = {**row, "receipts": originals[::-1]}
                if row.get("receipt_ids"):
                    row.pop("evidence", None)  # Already available in adopted receipts.
            out[key].append(row)
        out[key].reverse()
    return out


def _format_bound_value(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return text[:160] + ("…" if len(text) > 160 else "")
    try:
        rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        rendered = str(value)
    return rendered[:160] + ("…" if len(rendered) > 160 else "")


def _bound_preview(doc: dict, spec: dict) -> list[dict]:
    """Read-only summary of auto-bound input_bindings values, never leaking credentials."""
    bindings = spec.get("input_bindings") or {}
    if not isinstance(bindings, dict) or not bindings:
        return []
    fields_by_name = {
        f["name"]: f
        for f in (spec.get("param_schema") or [])
        if isinstance(f, dict) and f.get("name")
    }
    scope = doc.get("scope") or {}
    items: list[dict] = []
    for param_name, rule in bindings.items():
        if not isinstance(rule, dict):
            continue
        src = rule.get("from")
        if src not in {"scope", "slot_data", "slot_files", "const"}:
            continue
        raw_value = None
        if src == "scope":
            key = str(rule.get("key") or param_name)
            raw_value = scope.get(key)
        elif src == "const":
            raw_value = rule.get("value")
        elif src == "slot_data":
            slot_id = str(rule.get("slot") or "")
            try:
                sdata = parameters.slot_data(doc, slot_id, rule.get("handler"))
            except ValueError as exc:
                items.append({"name": param_name, "label": param_name, "value": str(exc), "unresolved": True})
                continue
            key = rule.get("key") or rule.get("path")
            if key:
                cur = sdata
                for part in str(key).split("."):
                    if isinstance(cur, dict) and part in cur:
                        cur = cur[part]
                    else:
                        cur = None
                        break
                raw_value = cur
            else:
                raw_value = sdata
        elif src == "slot_files":
            slot_id = str(rule.get("slot") or "")
            filename = rule.get("filename")
            try:
                slot_files = parameters.slot_files(doc, slot_id, filename, rule.get("handler"))
            except ValueError as exc:
                items.append({"name": param_name, "label": param_name, "value": str(exc), "unresolved": True})
                continue
            names = [f["filename"] for f in slot_files]
            if names:
                raw_value = "、".join(names[:4]) + (f" 等 {len(names)} 份" if len(names) > 4 else "")
        formatted = _format_bound_value(raw_value)
        if formatted is None:
            continue
        field = fields_by_name.get(param_name) or {}
        entry = {
            "name": str(param_name),
            "label": str(field.get("label") or param_name),
            "value": formatted,
        }
        if rule.get("handler"):
            entry["handler"] = rule["handler"]
        if field.get("unit"):
            entry["unit"] = str(field["unit"])
        items.append(entry)
    return items


def _manual_verification_payload(*, request_id: str, verified_by: str, verified_at: str, note: str) -> dict:
    by = verified_by or "人工办理人"
    at_part = f"于 {verified_at} " if verified_at else ""
    note_part = f"（依据：{note}）" if note else ""
    statement = f"此结果由 {by} {at_part}人工核实登记{note_part}，外部系统尚未返回最终接口回执。"
    return {
        "source": "manual_verification",
        "has_api_receipt": False,
        "request_id": request_id,
        "verified_by": by,
        "verified_at": verified_at,
        "note": note,
        "statement": statement,
    }


EVIDENCE_FIELDS = ("recorded_at", "recorded_revision", "captured_at", "snapshot_version",
                   "sent_at", "dispatched_revision", "executed_at", "reconciled_at")


def evidence_metadata(value):
    return {key: value[key] for key in EVIDENCE_FIELDS if value.get(key) is not None}


def annotate_history(view, latest):
    """Report later changes alongside a revision, never inside the original."""
    for row in [*view["steps"], *view.get("closed_steps", [])]:
        sid = row["id"]
        current = latest["slots"].get(sid, {})
        if (latest.get("pending") or {}).get("step") == sid or any(
            u.get("step") == sid and u.get("status") == "unresolved" for u in latest.get("unresolved_receipts", [])
        ):
            row["later_status"] = "pending"
        elif row["files"] and (row["files"] != current.get("files", [])
                               or row.get("recorded_revision") != current.get("recorded_revision")):
            row["later_status"] = "replaced" if current else "removed"


def _step_verification(doc: dict, step: str, kind: str, provenance: str | None, value: dict) -> dict | None:
    if kind != "action" or not value:
        return None
    executions = value.get("executions", ())
    actions = [e for e in executions if e.get("kind") == "action"]
    if not actions and (executions or value.get("captured_at")):
        return None
    ev = value.get("data") if isinstance(value.get("data"), dict) else {}
    if len(actions) > 1 and provenance != "manual_verified":
        return None  # Each write has its own evidence in receipts.
    req_id = actions[0].get("request_id", "") if len(actions) == 1 else ""
    if not req_id:
        for h in reversed(doc.get("history") or ()):
            if h.get("step") == step and h.get("completed"):
                req_id = str(h.get("completed") or "")
                break
    if provenance == "manual_verified":
        # A later notification in an open step has its own reply and request ID.
        manual = [r for r in doc.get("receipts", {}).get(step, ())
                  if r.get("provenance") == "manual_verified" and r["receipt_id"] in value.get("receipt_ids", ())]
        if len(manual) > 1:
            return None
        if manual:
            ev, req_id = manual[0]["raw_body"], manual[0]["request_id"]
        verified_by = str(ev.get("verified_by") or value.get("dispatched_by") or doc.get("confirmed", {}).get(step) or "")
        verified_at = str(ev.get("verified_at") or "")
        note = str(ev.get("note") or ev.get("summary") or "")
        return _manual_verification_payload(
            request_id=req_id,
            verified_by=verified_by,
            verified_at=verified_at,
            note=note,
        )
    if provenance == "system_issued":
        return {
            "source": "external_api",
            **evidence_metadata(value),
            "has_api_receipt": True,
            "request_id": req_id,
        }
    return None


def _enrich_unresolved_receipt(entry: dict) -> dict:
    item = dict(entry)
    receipt = item.get("receipt") if isinstance(item.get("receipt"), dict) else {}
    req_id = str(item.get("request") or receipt.get("request") or "")
    prov = item.get("provenance")
    if prov == "manual_verified":
        item["verification"] = _manual_verification_payload(
            request_id=req_id,
            verified_by=str(item.get("verified_by") or receipt.get("verified_by") or item.get("by") or ""),
            verified_at=str(item.get("verified_at") or receipt.get("verified_at") or item.get("resolved_at") or ""),
            note=str(item.get("note") or receipt.get("note") or ""),
        )
    elif prov == "system_issued" or (item.get("status") == "done" and prov != "self_reported"):
        item["verification"] = {
            "source": "external_api",
            "has_api_receipt": True,
            "request_id": req_id,
        }
    return item


def _last_unapplied_action(doc: dict, step: str) -> dict | None:
    for h in reversed(doc.get("history", ())):
        if h.get("step") != step:
            continue
        if h.get("completed") or h.get("dispatched"):
            return None
        if h.get("failed") or h.get("absent"):
            return {"request_id": h.get("failed") or h.get("absent"),
                    "status": "failed" if h.get("failed") else "absent",
                    "at": h.get("at"), "requested_by": h.get("requested_by"),
                    "receipt": h.get("result", (h.get("value") or {}).get("data", {})),
                    **evidence_metadata(h)}
    return None


def _is_valid_read_comparison(receipt: dict) -> bool:
    if receipt.get("transport_status") != "received":
        return False
    if receipt.get("protocol_error") or receipt.get("truncated"):
        return False
    http_status = receipt.get("http_status")
    if http_status is not None and not (200 <= int(http_status) < 300):
        return False
    return True


def newer_read(doc, step, receipt):
    """Inspect only the latest valid query with the same inputs; flag only if its body differs."""
    if receipt["kind"] == "capture":
        for other in reversed(doc.get("receipts", {}).get(step, ())):
            if other["receipt_id"] == receipt["receipt_id"]:
                break
            if (other["kind"] == "capture" and other["handler"] == receipt["handler"]
                    and other.get("effective_inputs") == receipt.get("effective_inputs")
                    and other.get("recorded_revision", 0) > receipt.get("recorded_revision", 0)
                    and _is_valid_read_comparison(other)):
                return other if other.get("sha256") != receipt.get("sha256") else None
    return None


def receipt_view(doc, step, receipt, *, adopted=False):
    stale = line.stale_receipt(doc, step, receipt)
    newer = newer_read(doc, step, receipt)
    return {**receipt, "adopted": adopted, "stale_upstream": stale,
            **({"newer_receipt_id": newer["receipt_id"], "newer_at": newer["recorded_at"],
                "body_changed": newer["sha256"] != receipt["sha256"]} if newer else {}),
            **({"baseline_revision": doc["step_baseline_revision"][step]} if stale else {})}


def current_receipts(originals):
    """Keep adopted evidence and fresh replies, leaving superseded originals in history."""
    return [r for r in originals if r.get("adopted") or not (r.get("stale_upstream") or r.get("newer_receipt_id"))]


def _receipts(doc, step, value):
    adopted = set(value.get("receipt_ids", ()))
    return [receipt_view(doc, step, r, adopted=r["receipt_id"] in adopted)
            for r in doc.get("receipts", {}).get(step, ())]


def _slot_provenance(doc, step, kind, value):
    if not value:
        return None
    if value.get("provenance"):
        return value["provenance"]
    if kind == "delivery":
        return "self_reported"
    if kind == "action":
        if (value.get("data") or {}).get("manual_resolution") == "confirmed_done":
            return "manual_verified"
        if value.get("confirmation_mode") or any(
            h.get("step") == step and h.get("completed") for h in doc.get("history") or ()
        ):
            return "system_issued"
    # Old captures and ambiguous file submissions have no authoritative source.
    return None


def _handler_action_params(doc, handler, slot_kind: str):
    spec = getattr(handler, "spec", None)
    if isinstance(spec, dict) and "param_schema" in spec:
        fields = proposal_fields(spec) + parameters.source_choices(doc, spec)
        bindings = spec.get("input_bindings") or {}
        auto_bound = [
            f["name"]
            for f in spec.get("param_schema", [])
            if is_locked_binding(bindings.get(f["name"]))
        ]
        bound = _bound_preview(doc, spec)
        return {
            "proposal_schema": fields,
            "proposal_keys": [f["name"] for f in fields],
            "auto_bound": auto_bound,
            "bound_preview": bound,
        }
    if slot_kind in {"action", "capture"} and isinstance(spec, dict):
        bindings = spec.get("input_bindings") or {}
        declared_params = [str(p) for p in (spec.get("parameters") or []) if str(p)]
        auto_bound: list[str] = []
        proposal_keys = [f["name"] for f in parameters.source_choices(doc, spec)]
        for p_name, rule in bindings.items():
            if not isinstance(rule, dict):
                continue
            if is_locked_binding(rule):
                if p_name not in auto_bound:
                    auto_bound.append(p_name)
            else:
                if p_name not in proposal_keys:
                    proposal_keys.append(p_name)
        for p_name in declared_params:
            if p_name not in bindings and p_name not in proposal_keys:
                proposal_keys.append(p_name)
        return {
            "auto_bound": auto_bound,
            "proposal_keys": proposal_keys,
            "bound_preview": _bound_preview(doc, spec),
        }
    return None


def needs_prior_materials(handler):
    spec = getattr(handler, "spec", {}) or {}
    return bool(spec.get("reads_slots")) or any(
        isinstance(binding, dict) and binding.get("from") in {"slot_data", "slot_files"}
        for binding in (spec.get("input_bindings") or {}).values()
    )


def read_sources(pack):
    """Only a route's entry reads are usable without a prior delivery."""
    sources = []
    for step in dict.fromkeys(r.steps[0] for r in pack.routes if r.steps):
        for name, handler in pack.capture_handlers(step).items():
            if needs_prior_materials(handler):
                continue
            params = _handler_action_params({}, handler, "capture") or {}
            sources.append({"step": step, "handler": name, "title": pack.capability_title(step, name, handler),
                            **{k: params[k] for k in ("proposal_schema", "proposal_keys") if params.get(k)}})
    return sources


def _step_entry_epoch(doc, step: str) -> int:
    """Incremented every time a step is redone/cleared so one-time guidance re-shows on redo."""
    count = 0
    for entry in doc.get("history") or ():
        if not isinstance(entry, dict):
            continue
        if entry.get("step") == step and ("value" in entry or "skipped" in entry):
            count += 1
    return count


def external_requests(doc, received, writes):
    """Only explicit manual resolutions establish effect. Never interpret a business reply."""
    adopted = {h["completed"] for h in writes}
    manual = {h["released"]: h["manual_resolution"] for h in doc["history"]
              if h.get("released") and h.get("manual_resolution")}
    for entries in doc.get("receipts", {}).values():
        for r in entries:
            if r.get("provenance") == "manual_verified":
                manual[r["request_id"]] = "confirmed_done"
    for r in doc.get("unresolved_receipts", ()):
        if r.get("verified_by") and r.get("status") in ("absent", "done"):
            manual[r["request"]] = "confirmed_not_applied" if r["status"] == "absent" else "confirmed_done"
    return [{"request_id": h["dispatched"], "step": h["step"], "sent_at": h.get("at"),
             "received": h["dispatched"] in received, "adopted": h["dispatched"] in adopted,
             "manual_resolution": manual.get(h["dispatched"], "unknown")}
            for h in doc["history"] if h.get("dispatched")]


def view(doc, pack: BusinessPack):
    labels, descriptions, tools = pack.labels(), pack.descriptions(), pack.tools()
    needs_confirm, actions_on_line = doc["needs_confirm"], doc["actions"]
    # A transport reply is not an adopted write.
    received = {r["request_id"] for records in doc.get("receipts", {}).values() for r in records
                if r["kind"] == "action" and r["transport_status"] == "received" and r["provenance"] == "system_issued"}
    writes = [entry for entry in doc["history"] if entry.get("completed")]
    requests = external_requests(doc, received, writes)
    latest = writes[-1] if writes else {}
    rows = []
    states = line.states(doc)
    current = line.current(doc)
    actions = {}
    oid = doc["order_id"]
    pending = doc["pending"]
    for step, state in states.items():
        value = doc["slots"].get(step) or {}
        slot_spec = pack.slot(step)
        slot_kind = slot_spec.kind
        provenance = _slot_provenance(doc, step, slot_kind, value)
        step_open = bool(value.get("_open"))
        originals = _receipts(doc, step, value)
        waiting = step in needs_confirm and bool(value) and not step_open and step not in doc["confirmed"]
        missing = None
        if state == line.GREY:
            why = (
                "等你在确认卡上核对"
                if current in needs_confirm and doc["slots"].get(current) and not (doc["slots"].get(current) or {}).get("_open")
                else "还没办"
            )
            missing = f"先办「{labels[current]}」：{why}"
        elif state == line.TODO:
            missing = "等你在确认卡上核对" if waiting else descriptions[step]
            if not pending:
                if waiting:
                    actions["ConfirmWorkEvidence"] = dict(
                        order_id=oid, stage=step, revision=doc["revision"]
                    )
                else:
                    tool = tools.get(step, "PutWorkSlot")
                    if tool and tool != "PutWorkSlot":
                        actions[tool] = {"order_id": oid, "revision": doc["revision"]}
                    if slot_kind != "sub_order":
                        actions["PutWorkSlot"] = {"order_id": oid, "slot": step}
                    else:
                        actions["OpenSubOrder"] = {"order_id": oid, "step": step}
                        actions["AttachSubOrder"] = {"order_id": oid, "step": step}
                    if step_open or any(r["transport_status"] == "received" for r in originals):
                        actions["CompleteWorkStep"] = {"order_id": oid, "step": step, "revision": doc["revision"]}
        if state == line.TODO and not pending:
            actions["SkipWorkStep"] = {
                "step": step,
                "revision": doc["revision"],
                "optional": bool(slot_spec.optional),
                "required_step": not slot_spec.optional,
            }
        step_caps_meta: list[dict] = []
        cap_handlers_map = pack.capture_handlers(step)
        act_handlers_map = pack.action_handlers(step)
        for bcap in slot_spec.bound_capabilities():
            h_obj = act_handlers_map.get(bcap.name) if bcap.kind == "action" else cap_handlers_map.get(bcap.name)
            if h_obj is None:
                continue
            ref = (getattr(h_obj, "spec", {}) or {}).get("connector_tool") or bcap.connector_tool
            entry_params = _handler_action_params(doc, h_obj, bcap.kind)
            step_caps_meta.append({
                "handler": bcap.name,
                "kind": bcap.kind,
                "title": pack.capability_title(step, bcap.name, h_obj),
                "connector_tool": ref,
                "output_file": (getattr(h_obj, "spec", {}) or {}).get("output_file"),
                "connector_name": pack.connector_names.get(ref, "") if ref else "",
                **({"action_params": entry_params} if entry_params is not None else {}),
            })
        if current == step and not pending and not waiting:
            existing_tool = tools.get(step)
            has_typed = any(
                isinstance(getattr(h, "spec", None), dict) and "param_schema" in getattr(h, "spec", {})
                for h in (*act_handlers_map.values(), *cap_handlers_map.values())
            )
            replace_legacy_tool = has_typed or len(step_caps_meta) > 1 or not existing_tool
            if act_handlers_map and replace_legacy_tool:
                if existing_tool and existing_tool != "PutWorkSlot":
                    actions.pop(existing_tool, None)
                actions["PrepareWorkAction"] = {"order_id": oid, "step": step}
                actions["PutWorkSlot"] = {"order_id": oid, "slot": step}
            if cap_handlers_map and replace_legacy_tool:
                if existing_tool and existing_tool != "PutWorkSlot":
                    actions.pop(existing_tool, None)
                actions["CaptureWorkSlot"] = {"order_id": oid, "step": step}
                actions["PutWorkSlot"] = {"order_id": oid, "slot": step}
        handler = pack.actions.get(step) or pack.captures.get(step)
        action_params = None if len(step_caps_meta) > 1 else _handler_action_params(doc, handler, slot_kind)
        executions = [dict(e) for e in (value.get("executions") or ()) if isinstance(e, dict)]
        step_writes = [e for e in writes if e["step"] == step]
        sa = doc.get("step_auto") if isinstance(doc.get("step_auto"), dict) else None
        step_auto_active = bool(sa and sa.get("step") == step and state == line.TODO and not pending)
        row_data = dict(
            id=step,
            label=labels[step],
            description=descriptions[step],
            kind=slot_kind,
            provenance=provenance,
            is_fallback=slot_kind in {"capture", "action"} and provenance == "self_reported",
            state=state,
            optional=slot_spec.optional, stoppable=slot_spec.stoppable,
            expected_files=list(slot_spec.expected_files),
            skill=slot_spec.skill,
            prompt=slot_spec.prompt,
            step_epoch=_step_entry_epoch(doc, step),
            step_open=step_open, receipts=originals, receipt_ids=value.get("receipt_ids", []),
            receipt_modified=value.get("receipt_modified", False), modification_note=value.get("modification_note", ""),
            original_receipt_ids=value.get("original_receipt_ids", []),
            stale_receipt_adopted=value.get("stale_receipt_adopted", False),
            stale_receipt_ids=value.get("stale_receipt_ids", []), stale_receipt_note=value.get("stale_receipt_note", ""),
            step_auto_active=step_auto_active,
            step_auto_by=str(sa.get("by") or "") if step_auto_active else "",
            executions=executions,
            write_count=len(step_writes),
            locks_upstream=line.is_external_executed(doc, step),
            can_close_without_write=(
                step == current and slot_kind == "action" and state == line.TODO and not pending
                and any(row["state"] == "done" for row in rows)
                and not any(req["step"] == step for req in requests)
                and not originals and not step_open
            ),
            waiting_confirm=waiting,
            skip_reason=doc.get("skipped", {}).get(step), confirmed_by=doc["confirmed"].get(step),
            confirmation_mode=(step_writes[-1].get("confirmation_mode", "manual") if step_writes else
                               value.get("confirmation_mode") if step in doc["confirmed"] and slot_kind != "action" else None),
            needs_confirm=step in needs_confirm,
            is_action=step in actions_on_line,
            missing=missing,
            files=value.get("files", []),
            evidence=value.get("data", {}) if len(value.get("receipt_ids", ())) <= 1 else {},
            summary=value.get("summary") or ("" if value.get("receipt_ids") else (value.get("data") or {}).get("summary", "")),
        )
        if step_caps_meta:
            row_data["capabilities"] = step_caps_meta
            if current == step and not pending and not waiting:
                seen = {r["handler"] for r in current_receipts(originals) if r["kind"] == "capture"}
                ready = []
                for cap in step_caps_meta:
                    params = cap.get("action_params", {})
                    if (cap["kind"] == "capture" and cap["handler"] not in seen
                            and not params.get("proposal_keys")
                            and not any(b.get("unresolved") for b in params.get("bound_preview", ()))):
                        ready.append({"handler": cap["handler"]})
                if 1 < len(ready) <= 12:
                    row_data["ready_reads"] = ready
        if len(value.get("receipt_ids", ())) <= 1:
            row_data.update(evidence_metadata(value))
        if slot_kind == "sub_order":
            spec_slot = pack.slot(step)
            link = doc.get("sub_orders", {}).get(step) or {}
            snapshot = value.get("data", {}).get("sub_order") or {}
            row_data["sub_order"] = {"sub_kind": spec_slot.sub_kind, "sub_title": spec_slot.sub_kind,
                                     "missing_opening_fields": [], **link, **snapshot}
        verification = _step_verification(doc, step, slot_kind, provenance, value)
        if verification is not None:
            row_data["verification"] = verification
        if row_data["kind"] == "action" and step_writes and state == line.DONE:
            from pulla.work.ledger import result_summary
            row_data["receipt_summary"] = result_summary([row_data])
        if slot_kind == "action" and state != line.DONE and (not pending or pending.get("step") != step):
            unapplied = _last_unapplied_action(doc, step)
            if unapplied is not None:
                row_data["last_unapplied_action"] = unapplied
        if action_params is not None:
            row_data["action_params"] = action_params
        rows.append(row_data)
    plan = doc.get("plan") or doc["line"]
    try:
        route_id = pack.variant(doc["scope"])
    except Conflict:
        # Old orders may only have recorded the actual line, without a route ID.
        matches = [r.id for r in pack.routes if list(r.steps) == plan]
        route_id = matches[0] if len(matches) == 1 else None
    moved_off = {
        step for h in doc["history"] for step in h.get("left_the_line", ()) if step in plan
    }

    def off_line(step, why):
        value = doc["slots"].get(step) or {}
        slot_kind = pack.slot(step).kind
        provenance = _slot_provenance(doc, step, slot_kind, value)
        row = dict(
            id=step,
            label=labels[step],
            description=descriptions[step],
            kind=slot_kind,
            provenance=provenance,
            is_fallback=slot_kind in {"capture", "action"} and provenance == "self_reported",
            state="closed", receipts=_receipts(doc, step, value), receipt_ids=value.get("receipt_ids", []),
            summary=value.get("summary") or ("" if value.get("receipt_ids") else (value.get("data") or {}).get("summary", "")),
            receipt_modified=value.get("receipt_modified", False), modification_note=value.get("modification_note", ""),
            original_receipt_ids=value.get("original_receipt_ids", []),
            stale_receipt_adopted=value.get("stale_receipt_adopted", False),
            stale_receipt_ids=value.get("stale_receipt_ids", []), stale_receipt_note=value.get("stale_receipt_note", ""),
            needs_confirm=step in needs_confirm,
            is_action=step in actions_on_line,
            missing=why,
            files=value.get("files", []), evidence=value.get("data", {}) if len(value.get("receipt_ids", ())) <= 1 else {},
            confirmed_by=value.get("dispatched_by"), confirmation_mode=value.get("confirmation_mode"),
        )
        if len(value.get("receipt_ids", ())) <= 1:
            row.update(evidence_metadata(value))
        verification = _step_verification(doc, step, slot_kind, provenance, value)
        if verification is not None:
            row["verification"] = verification
        return row

    closed = [
        off_line(step, "这一步已从本单移出，可以接回")
        for step in plan
        if step not in doc["line"] and step in moved_off
    ]
    not_reached = [
        off_line(step, "本单没有办到这一步，要办可以接回")
        for step in plan
        if step not in doc["line"] and step not in moved_off
    ]
    frozen = None
    if pending:
        step = pending["step"]
        req_id = pending.get("request") or ""
        frozen = {
            "step": step,
            "request": req_id,
            "by": pending.get("by"),
            "confirmation_mode": pending.get("confirmation_mode", "manual"),
            "sent_at": pending.get("sent_at") or "",
            "reconciled_at": pending.get("reconciled_at"),
            "message": (
                f"「{labels[step]}」已尝试发送外部请求（{req_id}），未收到回执。请先只读核对结果；"
                "可终止等待并移出此步骤，也可登记经人工核实的结果。"
            ),
        }
        actions = {
            "ReconcileWorkEffect": {"order_id": oid, "stage": step, "request_id": req_id},
            "CloseWorkStep": {"order_id": oid, "step": step},
        }
    last_cascade = None
    raw_cascade = doc.get("last_cascade")
    if isinstance(raw_cascade, dict) and not pending:
        cleared_ids = [sid for sid in (raw_cascade.get("cleared") or []) if sid in states]
        still_unlit = [sid for sid in cleared_ids if states.get(sid) in {line.TODO, line.GREY}]
        if still_unlit:
            src_step = str(raw_cascade.get("step") or "")
            last_cascade = {
                "revision": raw_cascade.get("revision"),
                "prev_revision": raw_cascade.get("prev_revision"),
                "step": src_step,
                "step_label": labels.get(src_step, src_step),
                "cleared": cleared_ids,
                "cleared_labels": [labels.get(sid, sid) for sid in cleared_ids],
                "action": raw_cascade.get("action") or "slot_changed",
                "reason": raw_cascade.get("reason") or "",
            }
            if last_cascade["action"] == "redo" and last_cascade["revision"] == doc["revision"]:
                old = next((h for h in reversed(doc["history"]) if h.get("step") == src_step), {})
                prior = old.get("value") or {}
                last_cascade["previous_files"] = [f["filename"] for f in prior.get("files", []) if f.get("filename")]
    ended = not pending and current is None
    receipts = [_enrich_unresolved_receipt(u) for u in (doc.get("unresolved_receipts") or []) if isinstance(u, dict)]
    from pulla.work.ledger import result_fields
    outcome = summarize(rows, closed, receipts, ended=ended)
    # Only the selected originals support the operator's conclusion.
    sources = [{"step": row["id"], **{key: r[key] for key in (
        "receipt_id", "handler", "connector_tool", "capability_title", "request_id", "recorded_at",
        "recorded_revision", "sha256", "protocol_error", "http_status", "newer_receipt_id", "stale_upstream",
    ) if key in r}} for row in rows for r in row["receipts"] if r["adopted"]]
    if ended and (endpoint := actual_endpoint(rows, closed, receipts, doc["history"])):
        outcome["endpoint"] = endpoint
    raw_last_title = str(latest.get("capability_title") or "").strip()
    last_step_label = labels.get(latest.get("step"), "")
    if not raw_last_title or raw_last_title.startswith("starters.") or (
        "." in raw_last_title and raw_last_title == latest.get("handler")
    ):
        last_external_label = last_step_label or raw_last_title
    else:
        last_external_label = raw_last_title
    external_error_count = sum(
        1
        for row in rows
        if row["state"] == line.DONE
        for r in row["receipts"]
        if r.get("adopted")
        and r.get("kind") == "action"
        and (
            bool(r.get("protocol_error"))
            or (r.get("http_status") is not None and int(r["http_status"]) >= 400)
        )
    )
    return {
        k: doc[k] for k in ("order_id", "intent", "revision", "goal", "kind", "scope")
    } | {
        "title": pack.title, "domain": pack.domain, "template_version": pack.version,
        "subject": doc.get("subject") or doc["intent"],
        "route_label": (pack.route_labels.get(route_id) or pack.route(route_id).label) if route_id else "",
        "readonly_tools": list(pack.readonly_tools), "starter_skill_draft": pack.starter_skill_draft,
        "visibility": pack.visibility, "starter_skills": list(pack.starter_skills),
        "steps": rows,
        "closed_steps": closed,
        "not_reached_steps": not_reached,
        "next": frozen["message"] if frozen else next((s["missing"] for s in rows if s["id"] == current), None),
        "goal_met": ended,
        "outcome": outcome,
        "actions": actions,
        "frozen": frozen,
        "last_cascade": last_cascade,
        "unresolved_receipts": receipts,
        **result_fields(rows),
        "result_sources": sources,
        "external_receipt_count": len(received),
        "external_unadopted_count": len(received - {h["completed"] for h in writes}),
        "external_write_count": len(writes),  # v0.3 alias, never a business-success count
        "external_adopted_count": len(writes),
        "external_error_count": external_error_count,
        "external_attempt_count": len(requests),
        "external_requests": requests,
        "last_external_write_at": latest.get("at"),
        "last_external_write": last_external_label,
        "external_attempted": bool(received or writes or pending or receipts or any(
            h.get("dispatched") or h.get("failed") or h.get("absent") for h in doc["history"])),
        "history_count": len(doc["history"]),
        "carried_files": doc.get("carried_files", {}),
        "status": "pending" if pending else ("goal_met" if current is None else "in_progress"),
    }

def original_digest(view, *, filename=None, step=None, sha256=None):
    """Resolve only within the caller's visible revision, including unadopted originals."""
    matches = {}
    for node in (*view["steps"], *view.get("closed_steps", ()), *view.get("not_reached_steps", ())):
        if step is not None and node["id"] != step:
            continue
        for source in (node, *node.get("receipts", ())):
            for item in source.get("files", ()):
                digest = item.get("sha256")
                if not digest or (sha256 and digest != sha256):
                    continue
                if filename is not None and item.get("filename") != filename:
                    continue
                receipt = source.get("receipt_id") or item.get("receipt_id")
                revision = item.get("recorded_revision") or source.get("recorded_revision") or view.get("revision")
                adopted = source is node or source.get("adopted")
                origin = [f"步骤 {node['id']}（{node.get('label') or node['id']}）"]
                if receipt:
                    origin.append(f"回执 {receipt}")
                if revision is not None:
                    origin.append(f"修订 r{revision}")
                origin.append("已采纳" if adopted else "未采纳")
                matches.setdefault(digest, set()).add(" · ".join(origin))
    if not matches:
        raise Missing("没有找到这份原件")
    if len(matches) > 1:
        lines = [f"- sha256={digest}（前12位 {digest[:12]}） · " + " / ".join(sorted(origins))
                 for digest, origins in matches.items()]
        raise ValueError(f"有多份同名原件「{filename}」，请提供文件摘要 sha256：\n" + "\n".join(lines))
    return next(iter(matches))


def agent_page(page, args, offset, limit, *, auto_expand=True):
    """List tools keep the same authorized page. Expand a single match by default."""
    page.update(offset=offset, limit=limit, detail=args.get("detail", auto_expand and page["total"] == 1))
    if offset:
        page["previous_offset"] = max(0, offset - limit)
    if page["more"]:
        page["next_offset"] = offset + limit
    return page


def template_brief(row):
    return {key: row[key] for key in (
        "kind", "title", "domain", "tags", "trigger_hint", "version", "visibility", "route_labels",
        "connector_names", "connector_unverified", "sealed_capabilities",
    ) if key in row}


def ledger_brief(row):
    """Project an already filtered row. Keep evidence for drafts the caller cannot open."""
    keys = (
        "kind", "order_id", "title", "subject", "owner", "role", "domain", "tags", "status",
        "version", "revision", "updated", "next", "opening_values", "result_summary", "result_summary_step",
        "continues", "continued_count", "matches", "external_attempt_count", "external_receipt_count",
        "external_adopted_count", "external_unadopted_count", "external_error_count", "last_source_at",
        "read_only_completion", "confirmed_by", "confirmation_mode", "transport_summary", "done_count",
        "total_count", "step", "can_open", "web_url", "outcome",
    )
    item = {k: row[k] for k in keys if k in row and row[k] is not None}
    if row.get("intent") and row["intent"] != row.get("subject"):
        item["intent"] = row["intent"]
    if row.get("can_open") is False or (row.get("role") == "enterprise" and row["status"] != "goal_met"):
        if row.get("result_conclusion"):
            item["result_conclusion"] = row["result_conclusion"]
    return item
