"""A work order is one line of steps. A step is grey, todo, done, or explicitly skipped.

    grey  an earlier step is not done: this step takes no file, confirmation or action
    todo  every earlier step is done and this one is not
    done  this step has content (and its confirmation, if it needs one)

Changing a step clears everything after it from the current line. The files stay in the
history. There is one revision baseline for the receipts of each reset step.

One more rule covers outside systems: an action that has been sent and has no answer yet
freezes the whole order. Nothing is accepted until the person or the Agent closes that action.
The order never moves on its own.

The line itself can always be edited by the person or the Agent, whatever the state, even while
frozen. Nothing refuses it and nothing judges it:

    redo     this step and everything after it go back to todo
    close    this step and everything after it leave the line; the line gets shorter, so when
             every step that is left is done the order is done
    restore  closed steps come back at the end of the line as todo

Whatever leaves the line is kept in the history. If an unanswered outside action is one of
the steps that leave, it is closed with them.
"""

from pulla.work.errors import Blocked, Conflict, Frozen

GREY, TODO, DONE, SKIPPED = "grey", "todo", "done", "skipped"


def new_order(line, needs_confirm, actions=(), *, plan=None, optional=()):
    """Fresh content for an order. `actions` are the steps done by an outside system.

    `plan` is the full line the order may walk (a closed step can be restored from it).
    It defaults to `line` itself."""
    return dict(
        line=list(line),
        plan=list(plan or line),
        needs_confirm=sorted(needs_confirm),
        actions=sorted(actions),
        optional=sorted(optional), skipped={},
        slots={},
        receipts={},
        sub_orders={},
        confirmed={},
        history=[],
        pending=None,
        unresolved_receipts=[],
    )


def is_done(doc, step):
    if step in doc.get("skipped", {}):
        return True
    slot = doc["slots"].get(step)
    if not slot or slot.get("_open"):
        return False
    return step not in doc["needs_confirm"] or step in doc["confirmed"]


def states(doc):
    """{step: GREY|TODO|DONE}, in line order."""
    out, open_ = {}, True
    for step in doc["line"]:
        if not open_:
            out[step] = GREY
        elif step in doc.get("skipped", {}):
            out[step] = SKIPPED
        elif is_done(doc, step):
            out[step] = DONE
        else:
            out[step] = TODO
            open_ = False
    return out


def current(doc):
    """The first step that is not done, or None when the line is finished."""
    for step, state in states(doc).items():
        if state not in (DONE, SKIPPED):
            return step
    return None


def first_missing(doc, step):
    for earlier in doc["line"][: doc["line"].index(step)]:
        if not is_done(doc, earlier):
            return earlier
    return None


def _frozen(doc, labels):
    if doc.get("pending"):
        p = doc["pending"]
        req = p.get("request") or ""
        raise Frozen(
            p["step"],
            [p["step"]],
            f"「{labels[p['step']]}」外部请求（{req}）结果未知，不能直接推进或重做并重发；"
            "请先只读对账，或终止等待移出本步骤 / 人工登记外部核实结论。",
        )


def require(doc, labels, step):
    """Raise if `step` cannot be used yet. The message says what to hand in first."""
    if step not in doc["line"]:
        raise Blocked(step, [], "本单没有这一步")
    _frozen(doc, labels)
    missing = first_missing(doc, step)
    if missing is None:
        return
    waiting = doc["slots"].get(missing) and missing in doc["needs_confirm"]
    why = "等你在确认卡上核对" if waiting else "还没办"
    raise Blocked(step, [missing], f"先办「{labels[missing]}」：{why}")


def put(doc, labels, step, value):
    """Store content in a step and clear every later step. Returns the cleared steps."""
    require(doc, labels, step)
    old = doc["slots"].get(step)
    if old == value:
        return []
    if value.get("provenance") == "self_reported" and is_external_executed(doc, step):
        raise Conflict(f"「{labels[step]}」已采纳外部写入回执，不能用自述替代文件覆盖已签发回执。如确实需要重办，请显式重做或基于此单新建后续工单。")
    protect_downstream(doc, labels, step)
    doc.get("skipped", {}).pop(step, None)
    doc["slots"][step] = value
    doc["confirmed"].pop(step, None)
    return clear_after(doc, step)


def is_external_executed(doc, step):
    """Legacy completed actions stay protected; explicit file substitutes do not."""
    if step not in doc["actions"] or step in doc.get("skipped", {}):
        return False
    slot = doc["slots"].get(step) or {}
    if slot.get("provenance") == "self_reported":
        return False
    if "receipt_ids" in slot:
        return any(e.get("kind") == "action" for e in slot.get("executions", ()))
    return is_done(doc, step) or bool(slot.get("_open") and slot.get("executions"))


def protect_downstream(doc, labels, step):
    for later in doc["line"][doc["line"].index(step) + 1:]:
        if is_external_executed(doc, later):
            raise Conflict(f"下游「{labels[later]}」已采纳外部写入回执，不能通过修改上游回退。请基于此单新建后续工单。")


def clear_after(doc, step):
    """Later steps leave the line. Their content is kept in the history."""
    return _clear(doc, doc["line"][doc["line"].index(step) + 1 :])


def stale_receipt(doc, step, receipt):
    baseline = doc.get("step_baseline_revision", {}).get(step, 0)
    return (receipt.get("dispatched_revision") or receipt.get("recorded_revision") or 0) < baseline


def _clear(doc, steps, *, archive_pending_unresolved: bool = False):
    cleared = []
    for later in steps:
        doc.setdefault("step_baseline_revision", {})[later] = doc.get("revision", 0) + 1
        pending = doc.get("pending")
        if pending and pending["step"] == later:
            if archive_pending_unresolved:
                unresolved = doc.setdefault("unresolved_receipts", [])
                if not any(u.get("request") == pending["request"] for u in unresolved):
                    unresolved.append(
                        {
                            **pending,
                            "status": "unresolved",
                        }
                    )
            doc["history"].append(
                {"step": later, "closed": pending["request"], "reason": "已终止等待并移出本步骤，保留只读对账记录"}
            )
            doc["pending"] = None
        if later in doc.get("skipped", {}):
            doc["history"].append({"step": later, "skipped": doc["skipped"].pop(later)})
            cleared.append(later)
        if later in doc["slots"] or later in doc["confirmed"]:
            doc["history"].append({"step": later, "value": doc["slots"].pop(later, None)})
            doc["confirmed"].pop(later, None)
            cleared.append(later)
    return cleared


def confirm(doc, labels, step, by):
    require(doc, labels, step)
    if step not in doc["needs_confirm"]:
        raise Blocked(step, [], f"「{labels[step]}」不需要确认")
    if not doc["slots"].get(step):
        raise Blocked(step, [step], f"「{labels[step]}」还没放内容，没有可确认的")
    doc["confirmed"][step] = by


def skip(doc, labels, step, reason, *, allow_required=False):
    require(doc, labels, step)
    if step != current(doc):
        raise Blocked(step, [], "只能跳过当前步骤")
    is_optional = step in doc.get("optional", ())
    clean_reason = str(reason or "").strip()
    if not is_optional:
        if not allow_required:
            raise Blocked(step, [], "只能跳过当前可选步骤")
        if not clean_reason:
            raise Blocked(step, [], "跳过必经步骤必须填写跳过理由")
    _clear(doc, [step])
    doc.setdefault("skipped", {})[step] = clean_reason or "本人跳过"
    entry = {"step": step, "skipped": doc["skipped"][step]}
    if not is_optional:
        entry["required_override"] = True
    doc["history"].append(entry)


def redo(doc, labels, step, *, rehearsal=False):
    """This step and everything after it go back to todo. Refused while an outside action is pending."""
    if step not in doc["line"]:
        raise Blocked(step, [], "本单没有这一步")
    if doc.get("pending"):
        p = doc["pending"]
        raise Frozen(
            p["step"],
            [p["step"]],
            f"外部请求 {p['request']} 结果未知，不能直接重做并重发；请先只读对账，或终止等待移出本步骤 / 人工登记外部核实结论",
        )
    if not rehearsal:
        protect_downstream(doc, labels, step)
    return _clear(doc, doc["line"][doc["line"].index(step) :])


def close_step(doc, labels, step):
    """This step and everything after it leave the line. Any pending action is archived in unresolved_receipts."""
    if step not in doc["line"]:
        raise Blocked(step, [], "这一步已不在线上")
    # An order saved before the full route was stored remembers it from here on, so that
    # what is about to leave can come back.
    doc.setdefault("plan", list(doc["line"]))
    left = doc["line"][doc["line"].index(step) :]
    _clear(doc, left, archive_pending_unresolved=True)
    doc["line"] = doc["line"][: doc["line"].index(step)]
    doc["history"].append({"step": step, "left_the_line": left})
    return left


def restore_step(doc, labels, step):
    """Closed steps come back, in plan order, up to and including `step`. Refused if any step has an unresolved receipt."""
    plan = doc.setdefault("plan", list(doc["line"]))
    if step not in plan:
        raise Blocked(step, [], "本单没有这一步")
    if step in doc["line"]:
        raise Blocked(step, [], f"「{labels[step]}」已经在线上")
    back = [s for s in plan[: plan.index(step) + 1] if s not in doc["line"]]
    for u in doc.get("unresolved_receipts") or ():
        if u.get("step") in back and u.get("status") == "unresolved":
            st = u["step"]
            raise Frozen(
                st,
                [st],
                f"「{labels.get(st, st)}」仍有未决外部请求 {u.get('request')}，不能在同一张单上接回重发；请先只读对账或人工登记外部核实结论",
            )
    doc["line"] = [s for s in plan if s in doc["line"] or s in back]
    doc["history"].append({"step": step, "back_on_the_line": back})
    return back


# ---- outside systems -------------------------------------------------------------------


def begin(doc, labels, step, request, *, sent_at: str | None = None):
    """Record that an outside action is about to be sent. Only an action step can do this."""
    require(doc, labels, step)
    if step not in doc["actions"]:
        raise Blocked(step, [], f"「{labels[step]}」不是对外动作")
    doc["pending"] = {"step": step, "request": request, **({"sent_at": sent_at} if sent_at else {})}


def finish(doc, labels, step, value, *, keep_open: bool = False):
    """The outside system answered. The result becomes this step's content."""
    if not doc.get("pending") or doc["pending"]["step"] != step:
        raise Blocked(step, [], "没有等待回执的动作")
    doc["pending"] = None
    doc.get("skipped", {}).pop(step, None)
    old = doc["slots"].get(step)
    if keep_open:
        value = {**value, "_open": True}
    else:
        value = {k: v for k, v in value.items() if k != "_open"}
    doc["slots"][step] = value
    doc["confirmed"].pop(step, None)
    return [] if old == value else clear_after(doc, step)


def complete_open(doc, labels, step):
    """Seal an open unsealed step that already recorded one or more executions."""
    require(doc, labels, step)
    slot = doc["slots"].get(step)
    if not isinstance(slot, dict) or not slot.get("_open"):
        raise Conflict(f"「{labels[step]}」当前没有待结束的多步执行记录")
    sealed = {k: v for k, v in slot.items() if k != "_open"}
    doc["slots"][step] = sealed
    return clear_after(doc, step)
