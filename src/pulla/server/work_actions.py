"""Read-only discovery and revision-bound proposals. Only HTTP confirmations mutate work."""
from __future__ import annotations

import json
from uuid import uuid4

from pulla.work.errors import Conflict, Missing


def options(view):
    if not view or view.get("error"):
        return []
    if view["goal_met"]:
        return [{"action": "handoff", "label": "请有查看权的同事承接归档链接"}]
    if view.get("frozen"):
        return [{"action": "reconcile", "label": "按原请求查回执，不重复写入"}]
    steps = view["steps"]
    for i, step in enumerate(steps):
        if step["state"] != "todo":
            continue
        actions = [{"action": key, **info} for key, info in view["actions"].items() if key != "CloseWorkStep"]
        if i and not step["waiting_confirm"] and all(s["state"] in ("done", "skipped") for s in steps[:i]):
            actions.append({"action": "finish", "after_step": steps[i-1]["id"], "remove_from": step["id"],
                            "label": steps[i-1]["label"], "removed": [s["label"] for s in steps[i:]],
                            "requires_confirmation": True})
        return actions
    return []


def available(board, actor, sid):
    session = board.sessions.store.get(actor, sid, message_limit=0)
    kind, oid = session.get("work_kind"), session.get("work_id")
    if (session.get("work_card") or {}).get("type") == "opening":
        kind = oid = None
    view = board.work.read(actor, kind, oid) if oid else None
    queue = session["work_queue"]
    return {"active_order_id": oid, "kind": kind, "revision": view and view["revision"],
            "actions": options(view), "queue": board.queue_summary(queue, actor=actor),
            "guidance": "找本人未完工事项用 SearchWorkLedger(scope=mine)。对本人归档可提议 handoff，"
                        "调整终点用 finish，均由本人点击确认。只可报告实际状态，通知不代表同事已受理。"}


def propose(board, actor, sid, args, *, auto_execute=None):
    session = board.sessions.store.get(actor, sid, message_limit=0)
    action = args.get("action")
    kind = args.get("kind") or session.get("work_kind")
    oid = args.get("order_id") or session.get("work_id")
    if not (kind and oid):
        raise ValueError("请先从 ListAvailableActions 或归档查询结果取得 kind、order_id")
    card = {"id": str(uuid4()), "action": action, "kind": kind, "order_id": oid,
            "reason": str(args.get("reason") or "")[:500]}
    if action == "finish":
        if ((kind, oid) != (session.get("work_kind"), session.get("work_id"))
                or (session.get("work_card") or {}).get("type") == "opening"):
            raise Conflict("只能建议调整当前工单")
        view = board.work.read(actor, kind, oid)
        plan = next((a for a in options(view) if a.get("action") == "finish"), None)
        if (not plan or (args.get("after_step") and args["after_step"] != plan["after_step"])
                or (args.get("step") and args["step"] != plan["remove_from"])):
            raise Conflict("仅能提议在已完成步骤后结束，请先核对当前步骤和待确认事项")
        card.update(plan)
    elif action == "handoff":
        view = board.ledger.archived(actor, kind, oid)
        recipient = str(args.get("recipient") or "").strip()
        card["recipient"] = board.handoff_recipient(actor, kind, oid, view, recipient)
    else:
        raise ValueError("action 请选择 finish 或 handoff")
    if args.get("revision") is not None and args["revision"] != view["revision"]:
        raise Conflict("修订已变化，请重新核对")
    card.update(revision=view["revision"], subject=view["subject"])
    if auto_execute is not None:
        with auto_execute() as authorized:
            can_auto = bool(authorized)
        if can_auto:
            if action == "finish":
                closed = board.work.close_step(
                    actor,
                    kind,
                    oid,
                    card["remove_from"],
                    card["reason"] or "全自动模式按目标提前结束",
                    revision=card["revision"],
                )
                refreshed = board.refresh(actor, kind, oid, session_id=sid)
                return {
                    "executed": True,
                    "action": "finish",
                    "order": refreshed or closed,
                    "message": "全自动模式已直接完成提前结束并归档。",
                }
            sent = board.handoff(actor, kind, oid, {"recipient": card["recipient"], "revision": card["revision"]})
            return {
                "executed": True,
                "action": "handoff",
                "handoff": sent,
                "message": f"全自动模式已将归档链接发送给 {card['recipient']}。",
            }
    previous = suggestion_status(board, actor, session)
    with board.sessions.store.tx() as db:
        row, _, _ = board._inbox(db, actor, sid)
        old = json.loads(row["work_suggestion"] or "{}")
        if old != (session.get("work_suggestion") or {}):
            raise Conflict("建议已更新，请重新核对")
        if previous and not previous.get("result"):
            if all(previous.get(k) == v for k, v in card.items() if k != "id"):
                return {"suggestion": previous, "message": "该建议仍待本人确认"}

            raise Conflict("另有一张建议尚未处理，请本人先确认或取消")
        db.execute("UPDATE chat_session SET work_suggestion=? WHERE id=? AND actor=?",
                   (json.dumps(card, ensure_ascii=False), sid, actor))
    button = "确认提前结束" if action == "finish" else "确认发送链接"
    return {"suggestion": card, "message": f"仅已提议。请本人在这条对话回复下方点击「{button}」。不要指引到右侧步骤卡。"}


def suggestion_status(board, actor, session):
    card = session.get("work_suggestion")
    if not card or card.get("result"):
        return card
    kind, oid = card["kind"], card["order_id"]
    try:
        view = board.work.read(actor, kind, oid)
    except (Missing, PermissionError):
        return {**card, "result": "unavailable"}
    if view["revision"] != card["revision"] or (card["action"] == "finish" and
            ((session.get("work_kind"), session.get("work_id")) != (kind, oid)
             or (session.get("work_card") or {}).get("type") == "opening")):
        return {**card, "result": "stale", "current_revision": view["revision"]}
    if card["action"] == "handoff":
        with board.sessions.store.tx(False) as db:
            if db.execute("""SELECT 1 FROM archive_handoff WHERE sender=? AND recipient=? AND work_kind=?
                            AND work_id=? AND revision=?""", (actor, card["recipient"], kind, oid, card["revision"])).fetchone():
                return {**card, "result": "sent"}
    return card


def resolve(board, actor, sid, body):
    store = board.sessions.store
    session = store.get(actor, sid, message_limit=0)
    card = session.get("work_suggestion")
    if not card or card["id"] != body.get("id"):
        raise Conflict("建议已更新，请刷新")
    if card.get("result"):
        return card
    def replace(previous, updated):
        with store.tx() as db:
            changed = db.execute("UPDATE chat_session SET work_suggestion=? WHERE actor=? AND id=? AND work_suggestion=?",
                                 (json.dumps(updated, ensure_ascii=False), actor, sid, json.dumps(previous, ensure_ascii=False)))
            if not changed.rowcount:
                raise Conflict("建议已更新，请刷新")

    if suggestion_status(board, actor, session).get("result"):
        raise Conflict("建议已处理或修订已变化，请刷新")
    if card.get("processing"):
        raise Conflict("正在处理这条建议，请刷新")
    if body.get("confirm") is not True:
        dismissed = {**card, "result": "dismissed"}
        replace(card, dismissed)
        return dismissed
    # A concurrent dismissal and acceptance cannot both win. The engine separately
    # checks the revision, and handoffs have a unique sender/recipient/revision key.
    claiming = {**card, "processing": True}
    replace(card, claiming)
    try:
        kind, oid = card["kind"], card["order_id"]
        if card["action"] == "finish":
            finished = board.work.close_step(actor, kind, oid, card["remove_from"], card["reason"], revision=card["revision"])
            # Refresh may return the parent after a sub-order pops. Quote the revision we actually closed.
            board.refresh(actor, kind, oid, session_id=sid)
            card = {**card, "result": "finished", "current_revision": finished["revision"]}
        else:
            board.handoff(actor, kind, oid, card)
            card = {**card, "result": "sent"}
    except Exception:
        replace(claiming, card)
        raise
    replace(claiming, card)
    return card
