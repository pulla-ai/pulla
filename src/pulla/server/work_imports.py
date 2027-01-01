"""Bring explicitly selected, visible archived originals into this session."""
from pathlib import Path

from pulla.execution import check_active
from pulla.work.errors import Conflict, Missing
from pulla.work.store import MAX_ARTIFACT
from pulla.work.view import agent_receipts, evidence_metadata


def _read(board, actor, session, args):
    kind, oid = args.get("kind"), args.get("order_id")
    if not all(isinstance(v, str) and v.strip() for v in (kind, oid)):
        raise ValueError("ReadArchivedWork 必须同时提供 kind（模板标识）和 order_id（工单 ID）。请从 SearchWorkLedger 同一条结果复制。")
    try:
        share = board.ledger.archived(actor, kind, oid, revision=args.get("revision"))
    except Missing:
        brief = board.work._lookup_brief(actor, oid, kind=kind, allow_enterprise=False)
        if brief and brief.get("owner") == actor and brief.get("status") != "goal_met":
            raise Conflict(
                '该工单仍在办理中尚未归档，请勿用归档接口读取。请用 SearchWorkLedger(scope="mine") 查进度并引导用户回到原单办理。'
            ) from None
        raise
    if session.get("work_id") and session.get("work_kind") and (session.get("work_card") or {}).get("type") != "opening":
        board.work.record_reference(actor, session["work_kind"], session["work_id"], "archived_work",
                                    f"{kind}:{oid}", share.get("intent") or share.get("title") or oid)
    if args.get("step"):
        share["steps"] = [s for s in share["steps"] if s["id"] == args["step"]]
    return share


def _copy(ledger, actor, workspace, share, remaining):
    imported, skipped = [], []
    seen = set()
    for step in share["steps"]:
        for file in step["files"]:
            check_active()
            if file.get("generated_summary"):
                continue
            sha = file["sha256"]
            name = Path(file.get("filename") or sha).name
            key = step["id"], sha, name
            if key in seen:
                continue
            seen.add(key)
            meta = {"step": step["id"], "filename": name, "sha256": sha, "provenance": step["provenance"],
                    **evidence_metadata(step)}
            if step.get("later_status"):
                meta["later_status"] = step["later_status"]
            if step.get("kind") == "delivery" and (step.get("evidence") or {}).get("provisional") is True:
                meta["provisional"] = True
            try:
                if not remaining or (file.get("size") or 0) > remaining:
                    raise OverflowError
                body = ledger._artifact_from_share(actor, share, sha)
                if len(body) > remaining:
                    raise OverflowError
                check_active()
                written = workspace.import_original(name, body, sha)
            except (InterruptedError, TimeoutError):
                raise
            except OverflowError:
                skipped.append({**meta, "reason": "超出单次导入的总大小限制，请分批导入"})
            except (Missing, ValueError, OSError):
                skipped.append({**meta, "reason": "未能读取或保存原件，请核对访问权限和会话目录"})
            else:
                remaining -= len(body)
                imported.append({**meta, **written})
    share["imported_files"] = imported
    if skipped:
        share["skipped_files"] = skipped
    return remaining


def read_one(board, actor, sid, args):
    if args.get("view") in {"process", "updates"}:
        return board.process_page(actor, args["kind"], args["order_id"], step=args.get("step"), updates=args["view"] == "updates",
                                  offset=args.get("offset", 0), limit=args.get("limit", 20))
    session = board.sessions.store.work_context(actor, sid) if sid else {}
    share = agent_receipts(_read(board, actor, session, args),
                           read_with="ReadArchivedWork(kind, order_id, revision, copy_sha256)")
    board.with_updates(actor, share)
    if not (args.get("copy_files") or args.get("copy_sha256")):
        return share
    if not session:
        raise Missing("没有这个会话")
    workspace = board.sessions.workspace(actor, sid)
    if args.get("copy_files"):
        _copy(board.ledger, actor, workspace, share, MAX_ARTIFACT)
    if sha := args.get("copy_sha256"):
        if args.get("copy_files"):
            copied = next((f for f in share["imported_files"] if f["sha256"] == sha), None)
            if copied:
                share["imported"] = copied
        else:
            body = board.ledger._artifact_from_share(actor, share, sha)
            name = next((f["filename"] for s in share["steps"] for f in s["files"] if f["sha256"] == sha), sha)
            check_active()
            share["imported"] = workspace.import_original(name, body, sha)
    return share


def import_batch(board, actor, sid, orders, turn_id):
    if not isinstance(orders, list) or not 1 <= len(orders) <= 20:
        raise ValueError("请在 orders 中逐张列出要导入的归档工单，每批 1 至 20 张")
    for order in orders:
        if (not isinstance(order, dict) or not all(isinstance(order.get(k), str) and order[k].strip()
                                                  for k in ("kind", "order_id"))
                or ("revision" in order and type(order["revision"]) is not int)
                or ("step" in order and not isinstance(order["step"], str))):
            raise ValueError("每张归档必须提供 kind 和 order_id，可指定整数 revision 和步骤 step")
    session = board.sessions.store.work_context(actor, sid)
    workspace = board.sessions.workspace(actor, sid)
    remaining = MAX_ARTIFACT
    results = []
    count = incomplete = 0
    for entry in orders:
        check_active()
        try:
            share = _read(board, actor, session, entry)
        except (Missing, ValueError):
            item = {k: entry[k] for k in ("kind", "order_id", "revision", "step") if k in entry}
            item.update(status="unavailable", reason="该归档或修订不存在、未归档或无权查看")
        else:
            remaining = _copy(board.ledger, actor, workspace, share, remaining)
            item = {k: share[k] for k in ("kind", "order_id", "subject", "revision", "current_revision",
                                         "outcome", "imported_files", "skipped_files") if k in share}
            count += len(item["imported_files"])
            if item.get("skipped_files"):
                item["status"] = "partial" if item["imported_files"] else "skipped"
            elif not item["imported_files"]:
                item.update(status="empty", reason="所选范围无可导入原件，请核对步骤和修订")
            else:
                item["status"] = "complete"
        results.append(item)
        incomplete += item["status"] != "complete"
        if turn_id:
            board.sessions.report_import_progress(sid, turn_id, len(results), len(orders), count, incomplete)
    return {"orders": results, "imported_count": count, "incomplete_orders": incomplete,
            "total_bytes": MAX_ARTIFACT - remaining}
