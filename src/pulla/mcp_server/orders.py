"""Adapt the existing work service and scoped ledger; all file and receipt rules live there."""

import base64
from urllib.parse import urlencode

from pulla.tabular import table_options
from pulla.work.errors import Conflict, Missing
from pulla.work.uploads import FILE_LIMIT, uploads
from pulla.work.view import agent_receipts, current_receipts

LEDGER_FACTS = (
    "external_attempt_count external_receipt_count external_adopted_count external_error_count "
    "external_unadopted_count last_source_at"
)


def select(data, keys):
    return {key: data[key] for key in keys.split() if key in data}


def catalogue(ctx, args):
    offset = max(0, args.get("offset", 0))
    limit = max(1, min(50, args.get("limit", 20)))
    page = ctx.board.templates.catalogue_page(
        ctx.actor, access=ctx.access, query=args.get("query", ""), kind=args.get("kind"), offset=offset, limit=limit,
    )
    if page["more"]:
        page["next_offset"] = offset + limit
    detailed = args.get("detail", bool(args.get("kind")) or page["total"] <= limit)
    result = []
    for row in page["templates"]:
        if not detailed:
            result.append(select(row, "kind title domain trigger_hint tags version visibility connector_names connector_unverified sealed_capabilities capability_sources"))
            continue
        pack = ctx.work.registry.get(row["kind"], version=row["version"])
        item = select(
            row,
            "kind title domain trigger_hint tags version opening_fields visibility connector_names connector_unverified sealed_capabilities capability_sources",
        )
        item["routes"] = [
            {
                "id": r.id,
                "label": r.label,
                "steps": list(r.steps),
                "confirm": list(r.confirm),
            }
            for r in pack.routes
        ]
        item["steps"] = [
            {
                "id": s.id,
                "label": s.label,
                "kind": s.kind,
                "optional": s.optional,
                "expected_files": list(s.expected_files),
                **({"sub_kind": s.sub_kind} if s.kind == "sub_order" else {}),
            }
            for s in pack.slots
        ]
        result.append(item)
    return {**page, "templates": result, "detail": detailed}


def order_kind(ctx, args):
    kind = args.get("kind")
    if kind:
        ctx.access.require_template_use(ctx.actor, kind)
        return kind
    kinds = ctx.work.candidate_kinds(order_id=args["order_id"])
    for kind in ctx.access.template_scope(ctx.actor, kinds):
        try:
            ctx.ledger.archived(
                ctx.actor, kind, args["order_id"], allow_in_progress=True
            )
            return kind
        except Missing:
            continue
    raise Missing("找不到可访问的工单")


def delivery_state(view):
    if view.get("frozen"):
        return "frozen"
    if view.get("goal_met"):
        return "archived"
    if view.get("preview") or any(s.get("waiting_confirm") for s in (view.get("steps") or ())):
        return "waiting_confirm"
    return "in_progress"


def order_card(ctx, view, *, revision=None, receipt=None):
    result = select(
        view,
        "kind order_id intent title subject revision current_revision template_version visibility historical status goal_met "
        "outcome steps closed_steps not_reached_steps next frozen last_cascade unresolved_receipts can_write can_approve "
        "result_summary_step result_summary result_sources external_requests parent_chain parent_lit "
        "external_attempt_count external_adopted_count external_write_count external_error_count "
        "external_receipt_count external_unadopted_count external_attempted",
    )
    result["delivery_state"] = delivery_state(view)
    current = next((s for s in result["steps"] if s["state"] == "todo"), None)
    if current:
        receipts = current_receipts(current.get("receipts", ()))
        result["current"] = {"step": current["id"], "label": current["label"],
                             "received": [r["receipt_id"] for r in receipts],
                             "missing": current.get("missing"), "open": current.get("step_open", False)}
        if not view.get("frozen") and revision is None and view.get("can_write") is not False:
            seen = {r["handler"] for r in receipts if r["kind"] == "capture"}
            card = result["current"]
            card["unread_sources"] = [c["handler"] for c in current.get("capabilities", ())
                                      if c["kind"] == "capture" and c["handler"] not in seen]
            card["can_pause"] = True
            card["can_close_from_here"] = current is not result["steps"][0]
            card["guidance"] = "可保留当前进度。先核对已有原件，缺资料时再查。后续步骤超出用户目标时可由本人在工单卡收尾。"
    if view.get("capture_notice"):
        result["capture_notice"] = view["capture_notice"]
    if result.get("visibility"):
        result["archive_notice"] = ("私密归档：仅办理人和有权查看的总管理员可查阅原件。" if result["visibility"] == "private"
                                    else "企业归档：有模板使用权的成员可查阅原件。") + "如有来源会话，可见人也能查阅全部用户与助手正文。"
    if view.get("parent_lit"):
        p = view["parent_lit"]
        result["parent_lit"] = {**p, "web_url": ctx.base + "/ledger?" + urlencode({"kind": p["kind"], "order": p["order_id"], "in_progress": "1"})}
    result["web_url"] = (
        ctx.base
        + "/ledger?"
        + urlencode(
            {"kind": view["kind"], "order": view["order_id"], "in_progress": "1",
             **({"rev": revision} if revision is not None else {})}
        )
    )
    if revision is not None:
        result.update(can_write=False, can_approve=False, snapshot_revision=revision)
    if view.get("preview") and revision is None:
        preview = view["preview"]
        result["preview"] = {
            **select(preview, "step handler capability_title keep_open prepared target current_snapshot snapshot_metadata "
                              "prior_executions parameter_sources previous_values order_revision"),
            "preview_digest": preview["token"],
        }
    if receipt:
        result["receipt"] = receipt
    return agent_receipts(result, read_with="pulla_get_order(order_id, filename, sha256, offset)")


def compact_card(card, *, submitted=None):
    """Keep evidence for the submitted and current steps. Full records remain in get_order."""
    steps = card.get("steps", [])
    done = [s for s in steps if s["state"] == "done"]
    latest = done[-1]["id"] if done else None
    card["progress"] = {"total": len(steps), "done": len(done),
                        "skipped": sum(s["state"] == "skipped" for s in steps)}
    card["steps"] = [
        select(s, "id label kind state optional skip_reason") if s["state"] == "skipped" else s
        for s in steps if s["id"] in (submitted, latest) or s["state"] in {"todo", "skipped"}
        or s.get("waiting_confirm") or s["id"] == (card.get("frozen") or {}).get("step")
    ]
    if submitted is None:
        for row in card["steps"]:
            row.pop("evidence", None)
            row.pop("executions", None)
            row["receipts"] = [select(r, "handler connector_tool receipt_id request_id recorded_at http_status "
                                         "protocol_error adopted kind transport_status files sha256 stale_upstream "
                                         "baseline_revision newer_receipt_id truncated") for r in row.get("receipts", ())]
        for key in ("closed_steps", "not_reached_steps"):
            card[key] = [select(s, "id label state") for s in card.get(key, [])]
        card["read_with"] = "pulla_get_order(order_id, filename, sha256, offset=0)"
    card["compact"] = True
    return card


def open_order(ctx, a):
    kind = a["kind"]
    ctx.access.require_template_use(ctx.actor, kind)
    parent, parent_kind = a.get("continues"), None
    if parent:
        parent_kind = order_kind(
            ctx, {"kind": a.get("continues_kind"), "order_id": parent}
        )
        archived = ctx.ledger.archived(ctx.actor, parent_kind, parent)
        if not archived["goal_met"]:
            raise Conflict("请选择已归档的前序工单")
    card = ctx.board.opening_details(
        ctx.actor,
        kind,
        a["intent"],
        a.get("scope"),
        continues=parent,
        continues_kind=parent_kind,
    )
    origin = {"kind": "mcp"}
    if parent:
        origin.update(continues=parent, continues_kind=parent_kind)
    view = ctx.work.open(
        ctx.actor,
        kind,
        a["intent"],
        card["scope"],
        approved_goal=card["goal"],
        expected_version=card["version"],
        request_id=a.get("request_id"),
        origin=origin,
    )
    return order_card(ctx, ctx.board.refresh(ctx.actor, kind, view["order_id"]))


def search_orders(ctx, a):
    scope, status = a.get("scope", "mine"), a.get("status", "active")
    page = ctx.ledger.search(ctx.actor, scope=scope, status="" if status == "all" else status,
                             authorized_only=True, **select(a, "q kind domain tag offset limit"))
    url = ctx.base + "/ledger?tab=" + scope
    result = []
    for row in page["items"]:
        item = select(row, "kind order_id title subject intent owner domain tags status revision next updated done_count total_count")
        item["step"] = next((s for s in row["lamps"] if s["state"] in {"todo", "pending"}), None)
        # Other people's active work is discoverable, but its drafts remain private.
        item["can_open"] = row["role"] == "owner" or row["status"] == "goal_met"
        item.update(select(row, LEDGER_FACTS))
        if item["can_open"] or row.get("result_summary"):
            item.update(select(row, "result_summary result_summary_step"))
        if item["can_open"]:
            item.update(select(row, "outcome confirmed_by confirmation_mode continues continued_count"))
            item["web_url"] = url + "&" + urlencode({"kind": row["kind"], "order": row["order_id"], "in_progress": "1"})
        result.append(item)
    payload = {**page, "items": result, "scope": scope, "status": status, "web_url": url}
    if not result and status == "active":
        payload["hint"] = '当前默认仅搜索在办工单（status="active"）；如需查找已归档工单，请传 status="all" 或调用 pulla_search_archive。'
    return payload


def archive(ctx, a):
    if not a.get("order_id"):
        if a.get("kind"):
            ctx.access.require_template_use(ctx.actor, a["kind"])
        result = ctx.ledger.search(
            ctx.actor, status="goal_met", **select(a, "q kind offset limit")
        )
        return {
            "items": [
                select(
                    row,
                    "order_id kind title subject intent owner updated revision status outcome result_summary result_summary_step " + LEDGER_FACTS,
                )
                for row in result["items"]
            ],
            "total": result["total"], "more": result["more"],
            "web_url": ctx.base + "/ledger",
        }
    kind = order_kind(ctx, a)
    oid = a["order_id"]
    view = ctx.ledger.archived(ctx.actor, kind, oid)
    if not view.get("goal_met"):
        raise Missing("找不到可访问的归档工单")
    result = order_card(ctx, view)
    return with_file(ctx, result, a, archived=True)


def with_file(ctx, result, args, *, archived=False, paged=False):
    filename = args.get("filename")
    if not filename:
        return result
    candidates: dict[str, dict] = {}
    for s in [*result["steps"], *result.get("closed_steps", [])]:
        step_id = s.get("id") or ""
        step_label = s.get("label") or step_id
        for f in s.get("files", []):
            if f.get("filename") == filename and f.get("sha256"):
                candidates.setdefault(
                    f["sha256"],
                    {
                        "sha256": f["sha256"],
                        "step": step_id,
                        "step_label": step_label,
                        "receipt_id": f.get("receipt_id"),
                        "revision": f.get("recorded_revision") or s.get("recorded_revision") or result.get("revision"),
                        "adopted": True,
                    },
                )
        for r in s.get("receipts", []):
            for f in r.get("files", []):
                if f.get("filename") == filename and f.get("sha256"):
                    candidates.setdefault(
                        f["sha256"],
                        {
                            "sha256": f["sha256"],
                            "step": step_id,
                            "step_label": step_label,
                            "receipt_id": r.get("receipt_id"),
                            "revision": r.get("recorded_revision"),
                            "adopted": bool(r.get("adopted")),
                        },
                    )
    hashes = set(candidates)
    if args.get("sha256"):
        hashes &= {args["sha256"]}
    if not hashes:
        raise Missing("没有找到这份原件")
    if len(hashes) != 1:
        lines = []
        for sha, info in candidates.items():
            parts = [f"sha256={sha}（前12位 {sha[:12]}）", f"步骤 {info['step']}（{info['step_label']}）"]
            if info.get("receipt_id"):
                parts.append(f"回执 {info['receipt_id']}")
            if info.get("revision") is not None:
                parts.append(f"修订 r{info['revision']}")
            parts.append("已采纳" if info.get("adopted") else "未采纳")
            lines.append("- " + " · ".join(parts))
        raise ValueError(
            f"有多份同名原件「{filename}」，请提供文件摘要 sha256（或在工单网页查看）：\n" + "\n".join(lines)
        )
    if paged and ("offset" in args or table_options(args)):
        page = ctx.ledger.artifact_text if archived else ctx.work.read_artifact_text
        result["file"] = {"filename": filename, "sha256": next(iter(hashes)), "representation": "preview", "offset": args.get("offset", 0), **page(
            ctx.actor, result["kind"], result["order_id"], hashes.pop(),
            offset=args.get("offset", 0), revision=args.get("revision"), **table_options(args),
        )}
        return result
    read = ctx.ledger.artifact if archived else ctx.work.get_artifact
    sha = hashes.pop()
    body = read(ctx.actor, result["kind"], result["order_id"], sha,
                **({"revision": args.get("revision")} if archived else {}))
    if len(body) > FILE_LIMIT:
        raise ValueError(f"原件超过 {FILE_LIMIT // (1024 * 1024)} MiB，请从工单网页下载")
    try:
        content = {"content_text": body.decode("utf-8")}
    except UnicodeDecodeError:
        content = {"content_base64": base64.b64encode(body).decode("ascii")}
    result["file"] = {"filename": filename, "representation": "original", "sha256": sha, "size": len(body), **content}
    return result


def handle_order(ctx, name, a):
    if name == "open_order":
        return open_order(ctx, a)
    if name == "search_archive":
        return archive(ctx, a)
    if name == "search_orders":
        return search_orders(ctx, a)
    kind = order_kind(ctx, a)
    actor, oid, step = ctx.actor, a["order_id"], a.get("step")
    if name in {"open_sub_order", "attach_sub_order"}:
        parent = ctx.work.store(kind).read(actor, oid)
        spec = ctx.work.store(kind).pack_for(parent).slot(step)
        if name == "open_sub_order":
            ctx.access.require_template_use(actor, spec.sub_kind)
            result = ctx.work.spawn_sub_order(actor, kind, oid, step, intent=a.get("intent"), scope=a.get("scope"))
            child = result["child"]
            return order_card(ctx, ctx.board.refresh(actor, child["kind"], child["order_id"]))
        child_kind = a.get("child_kind") or spec.sub_kind
        ctx.ledger.archived(actor, child_kind, a["child_order_id"])
        ctx.work.attach_sub_order(actor, kind, oid, step, child_kind, a["child_order_id"])
        return order_card(ctx, ctx.board.refresh(actor, kind, oid))
    if name == "get_order":
        archived = False
        try:
            view = ctx.work.read(actor, kind, oid, revision=a.get("revision"))
        except Missing:
            view = ctx.ledger.archived(actor, kind, oid, revision=a.get("revision"))
            archived = True
        result = with_file(ctx, order_card(ctx, view, revision=a.get("revision")), a, archived=archived, paged=True)
        return compact_card(result) if a.get("compact") else result
    if name == "app_order_control" and a["op"] == "continue":
        parent = ctx.ledger.archived(actor, kind, oid)
        if a["revision"] != parent["revision"]:
            raise Conflict("工单已更新，请重新核对")
        return open_order(
            ctx,
            {
                "kind": a.get("target_kind") or kind,
                "intent": a["intent"],
                "scope": a.get("scope"),
                "continues": oid,
                "continues_kind": kind,
                "request_id": a["request_id"],
            },
        )
    ctx.work.writable(actor, kind, oid)
    accepted = {}
    if name == "submit_step":
        if "proposal" in a or "reads" in a:
            if a.get("files") or a.get("receipt_ids"):
                raise ValueError("读取步骤只需提供读取参数")
            accepted = ctx.work.capture(actor, kind, oid, step, a.get("proposal"), reads=a.get("reads"), revision=a.get("revision"),
                                        handler_name=a.get("handler"), keep_open=a.get("keep_open"))
        elif (not any(a.get(k) for k in ("files", "receipt_ids", "keep_open"))
              and any(s["id"] == step and s["step_open"] for s in ctx.work.read(actor, kind, oid)["steps"])):
            if "revision" not in a:
                raise Conflict("请核对已采纳的材料，带上当前 revision 完成本步骤")
            accepted = ctx.work.complete_step(actor, kind, oid, step, revision=a["revision"], summary=a.get("summary"))
        else:
            accepted = ctx.work.put(
                actor,
                kind,
                oid,
                step,
                data={
                    "summary": a.get("summary"),
                    "submitted_by": actor,
                    "source": "mcp",
                },
                uploads=uploads(a.get("files", [])), receipt_ids=a.get("receipt_ids"), keep_open=a.get("keep_open") is True,
                confirm_stale_receipt=a.get("confirm_stale_receipt") is True, stale_receipt_note=a.get("stale_receipt_note", ""),
                confirm_modified_receipt=a.get("confirm_modified_receipt") is True, modification_note=a.get("modification_note", ""),
                revision=a.get("revision"), create_only="revision" not in a,
            )
    elif name == "prepare_action":
        prepared = ctx.work.prepare_action(actor, kind, oid, step, a["proposal"], revision=a.get("revision"),
                                           handler_name=a.get("handler"), keep_open=a.get("keep_open"))
        if a.get("execute_if_authorized") and ctx.work.is_step_auto(actor, kind, oid, step):
            # The engine rechecks the grant inside the dispatch transaction.
            accepted = ctx.work.submit_action(actor, kind, oid, step, token=prepared["token"],
                                              step_auto_authorized=True, keep_open=a.get("keep_open")) or {}
    elif name == "reconcile_action":
        accepted = ctx.work.reconcile(actor, kind, oid, step, request_id=a.get("request_id"))
    elif name == "app_confirm_action":
        view = ctx.work.read(actor, kind, oid)
        if a["revision"] != view["revision"]:
            raise Conflict("工单已更新，请重新核对预览")
        op = a["op"]
        if op in ("edit", "confirm"):
            preview = view.get("preview") or {}
            if (
                preview.get("step") != step
                or not preview.get("token")
                or preview["token"] != a["preview_digest"]
            ):
                raise Conflict("预览已失效，请重新核对再确认")
        if op == "resolve":
            if not a["request_id"] or not a["note"].strip():
                raise ValueError("请选择要核实的写入请求，并填写核实依据")
            ctx.work.resolve_pending(
                actor, kind, oid,
                step,
                outcome=a["outcome"],
                note=a["note"],
                request_id=a["request_id"],
                revision=a["revision"],
            )
        elif op == "edit":
            ctx.work.prepare_action(
                actor, kind, oid, step, a["proposal"], editing_token=a["preview_digest"], revision=a["revision"]
            )
        else:
            if "proposal" in a:
                raise Conflict("修改业务参数后请先更新预览")
            accepted = ctx.work.submit_action(
                actor, kind, oid, step, token=a["preview_digest"], user_confirmed=True, auto_step=a.get("auto_step", False)
            )
    else:
        op, rev = a["op"], a["revision"]
        if op == "rename":
            ctx.work.rename(actor, kind, oid, a["subject"], revision=rev)
        elif op == "confirm":
            ctx.work.confirm(actor, kind, oid, a["step"], rev)
        elif op == "complete":
            ctx.work.complete_step(actor, kind, oid, a["step"], revision=rev)
        elif op == "revoke_auto":
            ctx.work.revoke_step_auto(actor, kind, oid, a["step"], revision=rev)
        elif op == "skip":
            ctx.work.skip(
                actor,
                kind,
                oid,
                a["step"],
                a.get("reason"),
                revision=rev,
                allow_required=a.get("allow_required") is True,
            )
        else:
            method = {"redo": ctx.work.redo, "close": ctx.work.close_step, "restore": ctx.work.restore_step}[op]
            method(actor, kind, oid, a["step"], a.get("reason"), revision=rev)
    read = ctx.work.read if "read_results" in accepted else ctx.board.refresh
    card = order_card(ctx, read(actor, kind, oid), receipt=accepted.get("receipt"))
    if "read_results" in accepted:
        card["read_results"] = accepted["read_results"]
    if accepted.get("submission_status"):
        card["submission_status"] = accepted["submission_status"]
    if accepted.get("submitted_receipt"):
        card["submitted_receipt"] = {
            **accepted["submitted_receipt"],
            "verified_note": "本次原件已保存，大小与 SHA-256 一致无需回读。整单状态与外部回执另看当前工单。",
        }
        if a.get("compact", len(card["steps"]) > 8):
            return compact_card(card, submitted=step)
    return card
