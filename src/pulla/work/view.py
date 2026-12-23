"""The same ordered steps for the workbench and any executor."""

import json
import re

from pulla.work import line
from pulla.work.outcome import actual_endpoint, summarize
from pulla.work.pack import BusinessPack
from pulla.work.parameters import is_locked_binding, proposal_fields

_SECRET_FIELD_RE = re.compile(r"auth|cookie|token|secret|passw|api.?key|cred|private.?key", re.I)
_SECRET_VALUE_RE = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._\-]{12,}|basic\s+[A-Za-z0-9+/=]{12,}|\b(?:sk|ak|pk|rk|ghp|gho)-[A-Za-z0-9_\-]{12,}|-----BEGIN\s+[A-Z ]*PRIVATE KEY-----)"
)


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
        if _SECRET_VALUE_RE.search(text):
            return None
        return text[:160] + ("…" if len(text) > 160 else "")
    try:
        rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        rendered = str(value)
    if _SECRET_VALUE_RE.search(rendered):
        return None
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
    slots = doc.get("slots") or {}
    items: list[dict] = []
    for param_name, rule in bindings.items():
        if not isinstance(rule, dict):
            continue
        src = rule.get("from")
        if src not in {"scope", "slot_data", "slot_files", "const"}:
            continue
        if _SECRET_FIELD_RE.search(str(param_name)):
            continue
        raw_value = None
        if src == "scope":
            key = str(rule.get("key") or param_name)
            if _SECRET_FIELD_RE.search(key):
                continue
            raw_value = scope.get(key)
        elif src == "const":
            raw_value = rule.get("value")
        elif src == "slot_data":
            slot_id = str(rule.get("slot") or "")
            sdata = (slots.get(slot_id) or {}).get("data") or {}
            key = rule.get("key") or rule.get("path")
            if key:
                if _SECRET_FIELD_RE.search(str(key)):
                    continue
                cur = sdata
                for part in str(key).split("."):
                    if isinstance(cur, dict) and part in cur:
                        cur = cur[part]
                    else:
                        cur = None
                        break
                raw_value = cur
            else:
                raw_value = sdata or None
        elif src == "slot_files":
            slot_id = str(rule.get("slot") or "")
            filename = rule.get("filename")
            slot_files = (slots.get(slot_id) or {}).get("files") or []
            names = [str(f.get("filename")) for f in slot_files if f.get("filename")]
            if filename:
                raw_value = str(filename) if str(filename) in names else None
            elif names:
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
        if field.get("unit"):
            entry["unit"] = str(field["unit"])
        items.append(entry)
    return items


def _extract_external_ref(ev: dict) -> str | None:
    if not isinstance(ev, dict):
        return None
    for key in ("external_ref", "external_id", "application_no", "receipt_id", "voucher_no", "doc_no", "order_no", "key"):
        val = ev.get(key)
        if isinstance(val, (str, int)) and str(val).strip():
            return str(val).strip()
    for nested_key in ("ticket", "received", "record", "data"):
        nested = ev.get(nested_key)
        if isinstance(nested, dict):
            for key in ("key", "external_ref", "external_id", "application_no", "id", "voucher_no"):
                val = nested.get(key)
                if isinstance(val, (str, int)) and str(val).strip():
                    return str(val).strip()
    return None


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
                   "sent_at", "executed_at", "reconciled_at")


def evidence_metadata(value):
    return {key: value[key] for key in EVIDENCE_FIELDS if value.get(key) is not None}


def snapshot_version(data):
    if not isinstance(data, dict):
        return None
    for key in ("snapshot_version", "version"):
        version = data.get(key)
        if type(version) in (str, int) and str(version).strip():
            return str(version).strip()
    nested_keys = ("ticket", "record", "document", "bill", "order", "statement", "data", "response")
    for obj in (data.get(k) for k in nested_keys):
        if isinstance(obj, dict):
            for key in ("snapshot_version", "version", "revision"):
                version = obj.get(key)
                if type(version) in (str, int) and str(version).strip():
                    return str(version).strip()
    return None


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
    ev = value.get("data") if isinstance(value.get("data"), dict) else {}
    req_id = str(ev.get("request") or ev.get("request_id") or "")
    if not req_id:
        for h in reversed(doc.get("history") or ()):
            if h.get("step") == step and h.get("completed"):
                req_id = str(h.get("completed") or "")
                break
    if provenance == "manual_verified" or ev.get("manual_resolution") == "confirmed_done":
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
            "external_ref": _extract_external_ref(ev),
        }
    return None


def _enrich_unresolved_receipt(entry: dict) -> dict:
    item = dict(entry)
    receipt = item.get("receipt") if isinstance(item.get("receipt"), dict) else {}
    req_id = str(item.get("request") or receipt.get("request") or "")
    prov = item.get("provenance")
    if prov == "manual_verified" or receipt.get("manual_resolution") == "confirmed_done":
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
            "external_ref": _extract_external_ref(receipt),
        }
    return item


def _receipt_text(box: dict, *keys: str) -> str | None:
    for key in keys:
        value = box.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return None


def _rejection_reason(receipt: dict) -> str | None:
    for box in (receipt, receipt.get("rejection"), receipt.get("error"), receipt.get("data")):
        if isinstance(box, dict):
            reason = _receipt_text(box, "conflict_reason", "error_message", "message", "detail", "reason", "summary")
            if reason:
                return reason
    return None


def extract_external_conflict(receipt: dict | None) -> dict | None:
    """Only structured references to an existing record establish its existence."""
    if not isinstance(receipt, dict):
        return None
    # Never combine an operator echoed from the submitted payload with a different record.
    # A version conflict, error message, ticket ID or submitted order number alone proves nothing.
    for envelope in (receipt, receipt.get("rejection"), receipt.get("error"), receipt.get("data")):
        if not isinstance(envelope, dict):
            continue
        for key in ("existing_record", "existing", "external_conflict", "conflict", None):
            box = envelope.get(key) if key else envelope
            if not isinstance(box, dict):
                continue
            ref = _receipt_text(box, "existing_application_no", "existing_id", "external_id", "application_no")
            operator = _receipt_text(box, "existing_operator", "existing_owner")
            if key in ("existing_record", "existing"):
                ref = ref or _receipt_text(box, "id", "record_id", "claim_id", "order_no", "key")
            if key in ("existing_record", "existing", "external_conflict") or ref:
                operator = operator or _receipt_text(box, "operator", "owner", "submitted_by", "created_by")
            if not (ref or operator):
                continue
            reason = _rejection_reason(box) or _rejection_reason(receipt)
            out = {"external_id": ref, "operator": operator, "summary": reason or ""}
            if reason:
                out["conflict_reason"] = reason
            for source in (box, envelope, receipt):
                status = _receipt_text(source, "http_status", "status_code")
                if status and re.fullmatch(r"[1-5][0-9]{2}", status):
                    out["http_status"] = int(status)
                    break
            return out
    return None


def _last_unapplied_action(doc: dict, step: str) -> dict | None:
    for h in reversed(doc.get("history") or ()):
        if not isinstance(h, dict) or h.get("step") != step:
            continue
        if h.get("completed"):
            return None
        if h.get("absent") or h.get("failed"):
            status = "absent" if h.get("absent") else "failed"
            req_id = str(h.get("request_id") or h.get("absent") or h.get("failed") or "")
            requested_by = str(h.get("requested_by") or h.get("by") or "")
            receipt = h.get("result") if isinstance(h.get("result"), dict) else {}
            if not receipt and isinstance(h.get("value"), dict):
                val_data = h["value"].get("data")
                if isinstance(val_data, dict):
                    receipt = val_data
            # Recompute from the original receipt. Older cached summaries classified
            # ordinary validation errors as pre-existing records.
            ext_out = extract_external_conflict(receipt or h.get("external_conflict"))
            reason = _rejection_reason(receipt)
            statement = f"本次请求 {req_id} 未生效（status={status}）。"
            if reason:
                statement += f"外部反馈：{reason}。"
            if ext_out:
                operator = ext_out["operator"]
                ref = ext_out["external_id"]
                statement += "外部已有记录" + (f"（申请号 {ref}）" if ref else "") + "。"
                if operator and requested_by and operator == requested_by:
                    statement += f"经办人标识 {operator} 与本次提交人标识相同，属于另一笔请求。"
                elif operator and requested_by:
                    statement += f"已有记录经办人 {operator} 与本次提交人 {requested_by} 标识不同，请核对归属。"
                else:
                    statement += (f"记录经办人 {operator}，" if operator else "") + "归属待核对。"
            statement += "系统保持不重发。"
            return {
                "request_id": req_id,
                **evidence_metadata(h),
                "requested_by": requested_by,
                "status": status,
                "applied_by_self": False,
                "rejection_reason": reason,
                "external_conflict": ext_out,
                "statement": statement,
            }
    return None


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
        fields = proposal_fields(spec)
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
    if slot_kind == "action" and isinstance(spec, dict):
        bindings = spec.get("input_bindings") or {}
        declared_params = [str(p) for p in (spec.get("parameters") or []) if str(p)]
        auto_bound: list[str] = []
        proposal_keys: list[str] = []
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


def _step_entry_epoch(doc, step: str) -> int:
    """Incremented every time a step is redone/cleared so one-time guidance re-shows on redo."""
    count = 0
    for entry in doc.get("history") or ():
        if not isinstance(entry, dict):
            continue
        if entry.get("step") == step and ("value" in entry or "skipped" in entry):
            count += 1
    return count


def view(doc, pack: BusinessPack):
    labels, descriptions, tools = pack.labels(), pack.descriptions(), pack.tools()
    needs_confirm, actions_on_line = doc["needs_confirm"], doc["actions"]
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
                    if step_open:
                        actions["CompleteWorkStep"] = {"order_id": oid, "step": step, "revision": doc["revision"]}
        if state == line.TODO and not pending and slot_spec.optional:
            actions["SkipWorkStep"] = {"step": step, "revision": doc["revision"]}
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
        action_params = _handler_action_params(doc, handler, slot_kind)
        executions = [dict(e) for e in (value.get("executions") or ()) if isinstance(e, dict)]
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
            step_open=step_open,
            step_auto_active=step_auto_active,
            step_auto_by=str(sa.get("by") or "") if step_auto_active else "",
            executions=executions,
            waiting_confirm=waiting,
            skip_reason=doc.get("skipped", {}).get(step), confirmed_by=doc["confirmed"].get(step),
            confirmation_mode=value.get("confirmation_mode", "manual") if step in doc["confirmed"] else None,
            needs_confirm=step in needs_confirm,
            is_action=step in actions_on_line,
            missing=missing,
            files=value.get("files", []),
            evidence=value.get("data", {}),
        )
        if step_caps_meta:
            row_data["capabilities"] = step_caps_meta
        row_data.update(evidence_metadata(value))
        if slot_kind == "sub_order":
            spec_slot = pack.slot(step)
            link = doc.get("sub_orders", {}).get(step) or {}
            snapshot = value.get("data", {}).get("sub_order") or {}
            row_data["sub_order"] = {"sub_kind": spec_slot.sub_kind, "sub_title": spec_slot.sub_kind,
                                     "missing_opening_fields": [], **link, **snapshot}
        if row_data["kind"] == "action" and state == line.DONE:
            from pulla.work.ledger import result_summary
            row_data["receipt_summary"] = result_summary([row_data])
        verification = _step_verification(doc, step, slot_kind, provenance, value)
        if verification is not None:
            row_data["verification"] = verification
        if slot_kind == "action" and state != line.DONE and (not pending or pending.get("step") != step):
            unapplied = _last_unapplied_action(doc, step)
            if unapplied is not None:
                row_data["last_unapplied_action"] = unapplied
        if action_params is not None:
            row_data["action_params"] = action_params
        rows.append(row_data)
    plan = doc.get("plan") or doc["line"]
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
            state="closed",
            needs_confirm=step in needs_confirm,
            is_action=step in actions_on_line,
            missing=why,
            files=value.get("files", []), evidence=value.get("data", {}),
            confirmed_by=value.get("dispatched_by"), confirmation_mode=value.get("confirmation_mode"),
        )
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
                f"「{labels[step]}」外部请求（{req_id}）已发出，回执未知。请先只读核对结果；"
                "可终止等待并移出此步骤，也可登记经人工核实的结果。"
            ),
        }
        actions = {
            "ReconcileWorkEffect": {"order_id": oid, "stage": step, "request": req_id},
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
    outcome = summarize(rows, closed, receipts, ended=ended)
    if ended and (endpoint := actual_endpoint(rows, closed, receipts, doc["history"])):
        outcome["endpoint"] = endpoint
    return {
        k: doc[k] for k in ("order_id", "intent", "revision", "goal", "kind", "scope")
    } | {
        "title": pack.title, "domain": pack.domain, "template_version": pack.version,
        "subject": doc.get("subject") or doc["intent"],
        "route_label": pack.route_labels.get(pack.variant(doc["scope"])) or pack.route(pack.variant(doc["scope"])).label,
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
        "history_count": len(doc["history"]),
        "carried_files": doc.get("carried_files", {}),
        "status": "pending" if pending else ("goal_met" if current is None else "in_progress"),
    }
