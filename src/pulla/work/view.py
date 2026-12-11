"""The same ordered steps for the workbench and any executor."""

from pulla.work import line
from pulla.work.pack import BusinessPack
from pulla.work.parameters import proposal_fields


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
        slot_kind = pack.slot(step).kind
        provenance = _slot_provenance(doc, step, slot_kind, value)
        waiting = step in needs_confirm and bool(value) and step not in doc["confirmed"]
        missing = None
        if state == line.GREY:
            why = (
                "等你在确认卡上核对"
                if current in needs_confirm and doc["slots"].get(current)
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
        if state == line.TODO and not pending and pack.slot(step).optional:
            actions["SkipWorkStep"] = {"step": step, "revision": doc["revision"]}
        action_params = None
        handler = pack.actions.get(step) or pack.captures.get(step)
        spec = getattr(handler, "spec", None)
        if isinstance(spec, dict) and "param_schema" in spec:
            fields = proposal_fields(spec)
            action_params = {"proposal_schema": fields, "proposal_keys": [f["name"] for f in fields]}
            if current == step and not pending and not waiting:
                tool = "PrepareWorkAction" if step in pack.actions else "CaptureWorkSlot"
                existing_tool = tools.get(step)
                if existing_tool and existing_tool != "PutWorkSlot":
                    actions.pop(existing_tool, None)
                actions[tool] = {"order_id": oid, "step": step}
                actions["PutWorkSlot"] = {"order_id": oid, "slot": step}
        elif pack.slot(step).kind == "action":
            spec = getattr(handler, "spec", None)
            if isinstance(spec, dict):
                bindings = spec.get("input_bindings") or {}
                declared_params = [str(p) for p in (spec.get("parameters") or []) if str(p)]
                auto_bound: list[str] = []
                proposal_keys: list[str] = []
                for p_name, rule in bindings.items():
                    if not isinstance(rule, dict):
                        continue
                    src = rule.get("from")
                    if src == "proposal":
                        if p_name not in proposal_keys:
                            proposal_keys.append(p_name)
                    elif src in {"scope", "slot_data", "slot_files", "const"}:
                        if p_name not in auto_bound:
                            auto_bound.append(p_name)
                for p_name in declared_params:
                    if p_name not in bindings and p_name not in proposal_keys:
                        proposal_keys.append(p_name)
                action_params = {"auto_bound": auto_bound, "proposal_keys": proposal_keys}
        row_data = dict(
            id=step,
            label=labels[step],
            description=descriptions[step],
            kind=slot_kind,
            provenance=provenance,
            is_fallback=slot_kind in {"capture", "action"} and provenance == "self_reported",
            state=state,
            optional=pack.slot(step).optional, stoppable=pack.slot(step).stoppable,
            expected_files=list(pack.slot(step).expected_files),
            skill=pack.slot(step).skill,
            waiting_confirm=waiting,
            skip_reason=doc.get("skipped", {}).get(step), confirmed_by=doc["confirmed"].get(step),
            confirmation_mode=value.get("confirmation_mode", "manual") if step in doc["confirmed"] else None,
            needs_confirm=step in needs_confirm,
            is_action=step in actions_on_line,
            missing=missing,
            files=value.get("files", []),
            evidence=value.get("data", {}),
        )
        if slot_kind == "sub_order":
            spec_slot = pack.slot(step)
            link = doc.get("sub_orders", {}).get(step) or {}
            snapshot = value.get("data", {}).get("sub_order") or {}
            row_data["sub_order"] = {"sub_kind": spec_slot.sub_kind, "sub_title": spec_slot.sub_kind,
                                     "missing_opening_fields": [], **link, **snapshot}
        if row_data["kind"] == "action" and state == line.DONE:
            from pulla.work.ledger import result_summary
            row_data["receipt_summary"] = result_summary([row_data])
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
        return dict(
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
        "goal_met": not pending and current is None,
        "actions": actions,
        "frozen": frozen,
        "last_cascade": last_cascade,
        "unresolved_receipts": list(doc.get("unresolved_receipts") or []),
        "history_count": len(doc["history"]),
        "carried_files": doc.get("carried_files", {}),
        "status": "pending" if pending else ("goal_met" if current is None else "in_progress"),
    }
