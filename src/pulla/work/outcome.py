"""Facts about one revision, independent of whether the active line has ended."""

from pulla.work import line


LABELS = {
    "unresolved": "外部回执未决",
    "protocol_error": "含协议错误回执",
    "early_close": "提前结束",
    "no_original": "无交付原件",
    "fallback": "含自述替代",
    "provisional": "含暂用待补原件",
    "skipped": "含跳过步骤",
}


def summarize(steps, closed, receipts, *, ended):
    """Only use facts in this revision. Never follow a link to a newer child."""
    flags, children = set(), set()
    if closed:
        flags.add("early_close")
    if any(r.get("status") == "unresolved" for r in receipts):
        flags.add("unresolved")
    count = 0
    for step in steps:
        if step["state"] == line.SKIPPED:
            flags.add("skipped")
        if step["state"] != line.DONE:
            continue
        for receipt in step.get("receipts") or ():
            if not receipt.get("adopted"):
                continue
            status = receipt.get("http_status")
            if receipt.get("protocol_error") or (status is not None and int(status) >= 400):
                flags.add("protocol_error")
                break
        if step["kind"] == "delivery" and (step.get("evidence") or {}).get("provisional") is True:
            flags.add("provisional")
        if step["is_fallback"]:
            flags.add("fallback")
        if step["kind"] != "sub_order":
            count += len(step["files"])
            continue
        sub = step["sub_order"]
        if saved := sub.get("outcome"):
            count += saved["original_count"]
            children.update(saved["flags"])
            children.update(saved["child_flags"])
        else:
            # Earlier snapshots copied files with from_step. Only the generated
            # summary lacked it. A user file with the same name is still a file.
            originals = [f for f in step["files"] if f.get("from_step") or f["filename"] != "sub_order_summary.json"]
            count += len(originals)
            if not originals:
                children.add("no_original")
            if sub.get("truncated"):
                children.add("early_close")
            if sub.get("has_fallback"):
                children.add("fallback")
    if ended and not count:
        flags.add("no_original")
    return {
        "flags": [key for key in LABELS if key in flags],
        "child_flags": [key for key in LABELS if key in children],
        "original_count": count,
    }


def details(outcome):
    if not outcome:
        return ""
    labels = [LABELS[key] for key in outcome["flags"]]
    if outcome["child_flags"]:
        labels.append("子单" + "、".join(LABELS[key] for key in outcome["child_flags"]))
    return " · ".join(labels)


def archive_label(outcome):
    if extra := details(outcome):
        return "已归档 · " + extra
    return "已交付 · 已归档" if outcome and outcome["original_count"] else "已归档"


def skill_completion(view):
    """0 unfinished, 1 eligible completed order, 2 completed but excluded from ranking."""
    if not view.get("goal_met"):
        return 0
    outcome = view.get("outcome") or {}
    flags = set(outcome.get("flags", [])) | set(outcome.get("child_flags", []))
    if not outcome.get("original_count") or flags & {"fallback", "no_original", "provisional", "unresolved", "protocol_error"}:
        return 2
    return 1


def actual_endpoint(steps, closed, receipts, history):
    last = next((s for s in reversed(steps) if s["state"] == "done"), None)
    if not last or not closed:
        return ""
    text = f"已交「{last['label']}」" if last["kind"] == "delivery" else f"办至「{last['label']}」"
    actions = {s["id"] for s in closed if s["kind"] == "action"}
    if any(r.get("status") == "unresolved" for r in receipts):
        return text + " · 外部回执未决"
    if actions:
        # Moving steps off the line never retracts historical external effects.
        if any(r.get("step") in actions for r in receipts) or any(
                h.get("step") in actions and (h.get("dispatched") or h.get("value") or h.get("result") or h.get("closed")) for h in history):
            return text + " · 已移出写回，请核对历史回执"
        return text + " · 本单未执行后续写回"
    return text
