"""Adapt the existing work service and scoped ledger; all file and receipt rules live there."""

import base64
import binascii
from urllib.parse import urlencode

from pulla.work.errors import Conflict, Missing

FILE_LIMIT = 64 * 1024 * 1024


def select(data, keys):
    return {key: data[key] for key in keys.split() if key in data}


def catalogue(ctx):
    result = []
    for row in ctx.board.templates.catalogue(ctx.actor):
        if not ctx.access.can_access_template(ctx.actor, row["kind"]):
            continue
        pack = ctx.work.pack(row["kind"])
        item = select(
            row,
            "kind title domain trigger_hint tags version opening_fields visibility connector_names connector_unverified",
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
                "expected_files": list(s.expected_files),
                **({"sub_kind": s.sub_kind} if s.kind == "sub_order" else {}),
            }
            for s in pack.slots
        ]
        result.append(item)
    return result


def order_kind(ctx, args):
    kind = args.get("kind")
    if kind:
        ctx.access.require_template_use(ctx.actor, kind)
        return kind
    for kind in ctx.work.kinds():
        if not ctx.access.can_access_template(ctx.actor, kind):
            continue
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


def order_card(ctx, view, *, revision=None):
    result = select(
        view,
        "kind order_id intent title subject revision current_revision historical status goal_met outcome steps closed_steps next frozen last_cascade unresolved_receipts can_write can_approve result_summary parent_chain parent_lit",
    )
    result["delivery_state"] = delivery_state(view)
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
        result.update(can_write=False, can_approve=False)
    if view.get("preview") and revision is None:
        preview = view["preview"]
        result["preview"] = {
            **select(preview, "step prepared target current_snapshot prior_executions parameter_sources order_revision"),
            "preview_digest": preview["token"],
        }
    return result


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


def uploads(files):
    result = {}
    for f in files:
        name = f["filename"]
        if (
            not name.strip()
            or name in (".", "..")
            or any(ch in name for ch in ("/", "\\", "\0"))
            or name in result
        ):
            raise ValueError("文件名必须有效且不重复")
        if ("content_text" in f) == ("content_base64" in f):
            raise ValueError("请为每个文件选择文本或 Base64 内容")
        if "content_text" in f:
            raw = f["content_text"].encode()
        else:
            try:
                raw = base64.b64decode(f["content_base64"], validate=True)
            except (ValueError, binascii.Error):
                raise ValueError("文件的 Base64 内容无效") from None
        if len(raw) > FILE_LIMIT:
            raise ValueError(f"单份文件最多 {FILE_LIMIT // (1024 * 1024)} MiB")
        result[name] = raw
    return result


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
                    "order_id kind title subject intent owner updated revision status outcome",
                )
                for row in result["items"]
            ],
            "total": result["total"],
            "web_url": ctx.base + "/ledger",
        }
    kind = order_kind(ctx, a)
    oid = a["order_id"]
    view = ctx.ledger.archived(ctx.actor, kind, oid)
    if not view.get("goal_met"):
        raise Missing("找不到可访问的归档工单")
    result = order_card(ctx, view)
    return with_file(ctx, result, a, archived=True)


def with_file(ctx, result, args, *, archived=False):
    filename = args.get("filename")
    if not filename:
        return result
    hashes = {
        f["sha256"]
        for s in result["steps"]
        for f in s["files"]
        if f["filename"] == filename
    }
    if args.get("sha256"):
        hashes &= {args["sha256"]}
    if not hashes:
        raise Missing("没有找到这份原件")
    if len(hashes) != 1:
        raise ValueError("有多份同名原件，请提供文件摘要或在工单网页查看")
    read = ctx.ledger.artifact if archived else ctx.work.get_artifact
    body = read(ctx.actor, result["kind"], result["order_id"], hashes.pop(),
                **({"revision": args.get("revision")} if archived else {}))
    if len(body) > FILE_LIMIT:
        raise ValueError(f"原件超过 {FILE_LIMIT // (1024 * 1024)} MiB，请从工单网页下载")
    try:
        content = {"content_text": body.decode("utf-8")}
    except UnicodeDecodeError:
        content = {"content_base64": base64.b64encode(body).decode("ascii")}
    result["file"] = {"filename": filename, **content}
    return result


def handle_order(ctx, name, a):
    if name == "open_order":
        return open_order(ctx, a)
    if name == "search_archive":
        return archive(ctx, a)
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
        try:
            view = ctx.work.read(actor, kind, oid, revision=a.get("revision"))
        except Missing:
            view = ctx.ledger.archived(actor, kind, oid, revision=a.get("revision"))
            return with_file(ctx, order_card(ctx, view, revision=a.get("revision")), a, archived=True)
        return with_file(ctx, order_card(ctx, view, revision=a.get("revision")), a)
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
    submitted_rev = None
    submitted_files = None
    submitted_prov = None
    if name == "submit_step":
        if "proposal" in a:
            if a.get("files"):
                raise ValueError("读取步骤只需提供读取参数")
            cap_view = ctx.work.capture(actor, kind, oid, step, a["proposal"])
            cap_step = next((s for s in (cap_view.get("steps") or ()) if s.get("id") == step), None)
            submitted_rev = (cap_step or {}).get("recorded_revision") or cap_view.get("revision")
            submitted_files = (cap_step or {}).get("files") or []
            submitted_prov = (cap_step or {}).get("provenance") or "system_issued"
        else:
            put_res = ctx.work.put(
                actor,
                kind,
                oid,
                step,
                data={
                    "summary": a.get("summary"),
                    "submitted_by": actor,
                    "source": "mcp",
                },
                uploads=uploads(a.get("files", [])),
            )
            post_put = ctx.work.read(actor, kind, oid)
            put_step = next((s for s in (post_put.get("steps") or ()) if s.get("id") == step), None)
            submitted_rev = (put_step or {}).get("recorded_revision") or (put_res or {}).get("revision") or post_put.get("revision")
            submitted_files = (put_step or {}).get("files") or []
            submitted_prov = (put_step or {}).get("provenance") or "self_reported"
    elif name == "prepare_action":
        ctx.work.prepare_action(actor, kind, oid, step, a["proposal"])
    elif name == "reconcile_action":
        ctx.work.reconcile(actor, kind, oid, step, request_id=a.get("request_id"))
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
                actor, kind, oid, step, a["proposal"], editing_token=a["preview_digest"]
            )
        else:
            if "proposal" in a:
                raise Conflict("修改业务参数后请先更新预览")
            ctx.work.submit_action(
                actor, kind, oid, step, token=a["preview_digest"], user_confirmed=True
            )
    else:
        op, rev = a["op"], a["revision"]
        if op == "rename":
            ctx.work.rename(actor, kind, oid, a["subject"], revision=rev)
        elif op == "confirm":
            ctx.work.confirm(actor, kind, oid, a["step"], rev)
        else:
            method = {"skip": ctx.work.skip, "redo": ctx.work.redo, "close": ctx.work.close_step}[op]
            method(actor, kind, oid, a["step"], a.get("reason"), revision=rev)
    card = order_card(ctx, ctx.board.refresh(actor, kind, oid))
    if name == "submit_step":
        step_row = next((s for s in (card.get("steps") or ()) if s.get("id") == step), None)
        files_source = submitted_files if submitted_files is not None else ((step_row or {}).get("files") or ())
        receipt_files = [
            {k: f[k] for k in ("filename", "size", "sha256") if k in f}
            for f in files_source
        ]
        recorded_rev = submitted_rev or (step_row or {}).get("recorded_revision") or card["revision"]
        card["submitted_receipt"] = {
            "step": step,
            "revision": recorded_rev,
            "recorded_revision": recorded_rev,
            "provenance": submitted_prov or (step_row or {}).get("provenance") or ("system_issued" if "proposal" in a else "self_reported"),
            "files": receipt_files,
            "verified_note": "以上文件已按所列字节数与 SHA-256 不可变落盘；与本地文件摘要一致即已完整归档，无需再次调用 get_order 下载回读正文。",
        }
    return card
