import difflib
from urllib.parse import quote, urlsplit

from pulla.mcp_server.orders import order_kind, select
from pulla.server.builder import run_trial
from pulla.skills.service import skill_name_for_read
from pulla.templates.access import Forbidden
from pulla.templates.board import operate
from pulla.work.errors import Conflict, Missing
from pulla.work.hashing import fingerprint
from pulla.work.outcome import skill_completion
from pulla.work.sealed_runner import SealedHandler


def account_skills(ctx):
    skills = ctx.board.app.skills
    entries = {}
    for item in skills.effective_pool(ctx.actor, bodies=False, counts=True):
        if not item.get("enabled", True) or item.get("unavailable"):
            continue
        entries[item["name"]] = {
            "name": item["name"],
            "title": item.get("title") or item["name"],
            "description": item.get("description") or "",
            "source": item.get("source") or "personal",
            "version": item.get("version"),
            "mandatory": bool(item.get("mandatory")),
            **select(item, "follow_latest pin_version"),
            "file_count": int(item.get("file_count") or 0),
            "updated_at": item.get("updated_at"),
        }
    return entries


def prompt_inventory(ctx):
    return {
        name: (item, item["source"] == "personal")
        for name, item in account_skills(ctx).items()
    }


def list_skills(ctx, a):
    items = list(account_skills(ctx).values())
    source = (a.get("source") or "").strip()
    if source:
        items = [item for item in items if item["source"] == source]
    query = (a.get("query") or "").strip().casefold()
    if query:
        items = [
            item
            for item in items
            if query in item["name"].casefold()
            or query in item["title"].casefold()
            or query in item["description"].casefold()
        ]
    total = len(items)
    offset = max(0, int(a.get("offset") or 0))
    limit = min(50, max(1, int(a.get("limit") or 20)))
    page = items[offset : offset + limit]
    return {
        "items": [
            select(item, "name title description source version mandatory follow_latest pin_version file_count")
            for item in page
        ],
        "total": total,
        "more": offset + len(page) < total,
        "scope": "account_pool",
        "web_url": ctx.base + "/me/capabilities",
    }


def read_skill(ctx, a):
    name = (a.get("name") or "").strip()
    skills = ctx.board.app.skills
    if not name:
        raise Missing("找不到本账号技能池中的该技能")
    order_id = (a.get("order_id") or "").strip() or None
    work_kind = None
    order_completed = False
    bound_view = None
    if order_id:
        try:
            work_kind = order_kind(ctx, {"kind": a.get("kind"), "order_id": order_id})
            bound_view = ctx.work.read(ctx.actor, work_kind, order_id)
            order_completed = skill_completion(bound_view)
        except (Missing, PermissionError, Forbidden):
            order_id = None
            work_kind = None
            bound_view = None
    try:
        effective = skills.resolve_effective(ctx.actor, name, require_enabled=True)
    except Missing:
        related = skills.work_skills(ctx.actor, bound_view) if bound_view else []
        account = account_skills(ctx)
        linked = {s["name"]: s for s in related if s["name"] not in account}
        name = skill_name_for_read(name, (*account.values(), *linked.values()))
        if name not in linked and name not in account:
            raise Missing("找不到本账号技能池中的该技能") from None
        effective = linked.get(name) or skills.resolve_effective(ctx.actor, name, require_enabled=True)
    source = effective.get("source") or "personal"
    version = effective.get("version")
    title = effective.get("title") or name
    if a.get("file"):
        file_info = skills.read_effective_file(ctx.actor, effective, a["file"])
        if not file_info.get("text"):
            raise ValueError("该配套文件不是文本文件，请在网页查看")
        result = {
            "name": name,
            "version": version,
            "source": source,
            "file": file_info["path"],
            "content": file_info["content"],
        }
    else:
        files = skills._file_index(ctx.actor, effective)
        result = {
            "name": name,
            "title": title,
            "description": effective.get("description") or "",
            "source": source,
            "version": version,
            "mandatory": bool(effective.get("mandatory")),
            **select(effective, "follow_latest pin_version"),
            **({"has_shadowed_personal": True} if effective.get("has_shadowed_personal") else {}),
            "body": effective.get("body") or "",
            "files": [
                {"path": f["path"], "size": f.get("size")}
                for f in (files or [])
            ],
        }
    if hasattr(skills, "record_usage"):
        skills.record_usage(
            ctx.actor,
            name=name,
            source=source,
            version=version,
            ok=True,
            order_id=order_id,
            work_kind=work_kind,
            order_completed=order_completed,
        )
    if bound_view is not None and work_kind and order_id:
        ctx.work.record_reference(
            ctx.actor,
            work_kind,
            order_id,
            "skill",
            name,
            title,
        )
    return result


def skill_review(ctx, sid):
    skills = ctx.board.app.skills
    item = skills.submission_detail(ctx.actor, sid)
    try:
        current = skills.enterprise(ctx.actor, item["target_name"])
    except Missing:
        current = {}
    before, after = current.get("body", ""), item["body"]
    diff = "\n".join(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), "企业版本", "投稿版本", lineterm=""
        )
    )
    return {
        **select(item, "id title name actor note status target_name"),
        "diff": diff,
        "body": after,
        "base_version": current.get("version", 0),
        "preview_digest": fingerprint(
            [sid, item["status"], current.get("version", 0), before, after]
        ),
        "mode": "skill_review",
        "web_url": ctx.base + "/admin/skills?submission=" + quote(sid, safe=""),
    }


def template_card(ctx, detail):
    body = ctx.board.templates._business_body(detail["draft"]["body"])
    return {
        **select(detail, "id title kind issues warnings ready focus versions current_version pending_publication draft_diff binding_help"),
        "draft": body,
        "draft_no": detail["draft"]["draft_no"],
        "web_url": ctx.base + "/admin/templates/" + quote(detail["id"], safe=""),
    }


def capability_target(tool):
    """Identify the binding without exporting scripts, headers or URL parameters."""
    spec = tool["spec"]
    phase = "capture" if tool["kind"] == "capture" else "execute"
    if tool["driver"] == "mcp_sealed":
        main = ".".join(filter(None, (spec.get("service"), spec.get(phase))))
        return " / ".join(filter(None, (main, spec.get("reconcile"))))
    if tool["driver"] == "http_declarative":
        endpoint = spec.get("endpoint") or spec.get("relative_endpoint") or (spec.get("test") or {}).get(phase) or ""
        return f"{SealedHandler.http_method(spec, phase)} {urlsplit(endpoint).path}".strip()
    return ""


def connector(ctx, cid):
    directory = ctx.board.templates.connectors
    item = directory.get(cid)
    caps = [
        {
            **directory.public_tool(t),
            "driver": t["driver"],
            "target": capability_target(t),
            "updated_at": t["updated_at"],
            "preview_digest": fingerprint(
                [cid, t["name"], t["updated_at"], item["updated_at"]]
            ),
        }
        for t in item["capabilities"]
    ]
    return {
        **directory.public_system(item, ctx.actor),
        "capabilities": caps,
        "mode": "connector",
        "web_url": ctx.base + "/admin/connectors?connector=" + quote(cid, safe=""),
    }


def manage(ctx, name, a):
    templates, skills, actor = ctx.board.templates, ctx.board.app.skills, ctx.actor
    if name == "draft_skill":
        # Reuse the personal skill editor's input and publication checks.
        row = skills.save_personal(actor, **select(a, "name body title description"))
        result = select(row, "name title description")
        if a.get("submit"):
            result["submission"] = select(
                skills.submit(actor, row["name"], note=a.get("note", "")), "id status"
            )
        return result
    if name == "template_draft":
        op = a["op"]
        if op == "create":
            detail = templates.create(actor, title=a.get("title", ""))
            card = template_card(ctx, detail)
            card["next_save"] = {"op": "save", "template_id": card["id"], "draft_no": card["draft_no"],
                                 "draft": {"kind": "my_delivery", "title": a.get("title") or "交接单",
                                           "slots": [{"id": "result", "label": "交付成果", "description": "提交结论和原件",
                                                      "kind": "delivery", "expected_files": ["any_file"]}],
                                           "routes": [{"id": "full", "steps": ["result"]}], "goals": {"full": "可交接"}}}
            card["note"] = "本次仅新建草稿。按实际业务修改 next_save 后保存，创建参数里的 draft 不会自动发布或应用。"
            return card
        elif op == "revise":
            detail = templates.begin_revision(
                actor, a["template_id"], from_version=a.get("from_version")
            )
        elif op in {"upsert_step", "remove_step", "reorder"}:
            operation = {"upsert_step": "UpsertLamp", "remove_step": "RemoveLamp", "reorder": "ReorderLamps"}[op]
            detail = operate(templates, actor, a["template_id"], operation, a, editor="mcp")
        else:
            detail = templates.save_draft(
                actor,
                a["template_id"],
                a["draft"],
                base_revision=a["draft_no"],
                editor="mcp",
                bindings_only=True,
            )
        return template_card(ctx, detail)
    if name == "template_insights":
        if a.get("trial_handler"):
            if not ctx.permits("connector_admin"):
                raise Forbidden("读取试跑记录需要连接器管理权限")
            templates.get(actor, a["template_id"])
            return {"trial": templates.store.last_trial(actor, a["template_id"], a["trial_handler"])}
        if not a.get("template_id"):
            return {
                "templates": [
                    select(t, "id kind title status current_version")
                    for t in templates.list(actor)
                ]
            }
        detail = templates.get(actor, a["template_id"])
        version = a.get("version") or detail.get("current_version")
        return {
            **template_card(ctx, detail),
            "friction": ctx.ledger.friction(detail["kind"], version) if version else {},
        }
    if name == "app_publish_template":
        tid, revision = a["template_id"], a["draft_no"]
        detail = templates.get(actor, tid)
        if detail["draft"]["draft_no"] != revision:
            raise Conflict("草稿已经更新，请重新核对")
        if a["op"] == "publish":
            publication = templates.publish(
                actor, tid, confirmed=True, draft_no=revision, once=True
            )
            return {
                **template_card(ctx, templates.get(actor, tid)),
                "publication": publication,
            }
        routes = detail["draft"]["body"]["routes"]
        if not a.get("route") and len(routes) > 1:
            raise ValueError("多条路线可预演，请传 route 指定路线")
        route = a.get("route") or (routes[0]["id"] if routes else "")
        if not route:
            raise ValueError("请先为模板添加路线")
        trial_args = select(
            a.get("trial", {}), "op order_id step revision token proposal handler keep_open request_id "
                                "receipt_ids simulate_supplements confirm_stale_receipt stale_receipt_note"
        )
        trial = run_trial(
            ctx.board,
            actor,
            tid,
            {
                **trial_args,
                "mode": "rehearsal",
                "draft_no": revision,
                "scope": {"route": route},
            },
        )
        return {
            **template_card(ctx, detail),
            "rehearsal": {
                **select(trial, "order_id steps status goal_met next revision preview frozen"),
                "route": route,
            },
        }
    if name == "connector_manage":
        op = a.get("op", "list")
        if op == "list":
            return {
                **templates.connectors.design_page(a.get("query", ""), a.get("offset", 0), a.get("limit", 40)),
                "mode": "connector",
                "web_url": ctx.base + "/admin/connectors",
            }
        directory = templates.connectors
        if "credentials" in a or "credentials" in (a.get("connector") or {}):
            raise ValueError("请由管理员在系统的加密凭证表单录入凭据")
        if op == "register_mcp_source":
            source = a["source"]
            return ctx.board.app.mcp.register_connector_source(actor, source, directory=directory, sync=source.get("sync") is not False)
        if op == "inspect_mcp_source":
            mcp, source = ctx.board.app.mcp, a["source"]
            return {"mode": "mcp_source", **mcp.summarize_connector_source(
                mcp.connector_source(actor, source["name"]),
                **select(source, "query tool_name readonly_only offset limit"),
            )}
        if op == "create_connector":
            system = directory.save_system(actor, a["connector"])
            return connector(ctx, system["id"])
        cid = directory.resolve(cid=a.get("connector_id"), slug=a.get("connector_slug"))
        if op == "last_trial":
            return {**connector(ctx, cid), "trial": directory.last_trial(actor, cid, a["capability_name"])}
        if op == "update_connector":
            directory.save_system(actor, a["connector"], cid)
        elif op == "save":
            saved = directory.save_cap(actor, cid, a["capability"])
            return {**connector(ctx, cid), **select(saved, "ignored_fields warning clone_from changed_fields needs_test")}
        elif op == "probe":
            return {"mode": "connector", "id": cid, "probe": directory.probe(actor, cid, a["probe"])}
        elif op == "batch_save":
            batch = directory.batch_save_caps(actor, cid, a["capabilities"], test_readonly=a.get("test_readonly") is True)
            return {**connector(ctx, cid), "batch": batch}
        elif op == "bind":
            if not ctx.permits("template_admin"):
                raise Forbidden("绑定能力还需要模板管理权限")
            tool_name = directory.verified_tool_name(cid, a["capability_name"])
            detail = operate(templates, actor, a["template_id"], "BindConnectorCapability", {
                **select(a, "step draft_no input_bindings replace"), "library_name": tool_name,
            }, editor="mcp")
            return template_card(ctx, detail)
        return connector(ctx, cid)
    if name == "skill_review_queue":
        if a.get("submission_id"):
            return skill_review(ctx, a["submission_id"])
        return {
            "mode": "skill_review",
            "items": [
                select(i, "id actor title name note target_name")
                for i in skills.review_queue(actor, "pending")
            ],
            "web_url": ctx.base + "/admin/skills",
        }
    if a["op"] == "test":
        cid = a["connector_id"]
        detail = connector(ctx, cid)
        cap = next((c for c in detail["capabilities"] if c["name"] == a["name"]), {})
        if cap.get("preview_digest") != a["preview_digest"]:
            raise Conflict("能力配置已更新，请重新核对")
        trial = templates.connectors.test(
            cid, a["name"], a.get("parameters", {}), actor=actor, expected_digest=a["preview_digest"]
        )
        return {**connector(ctx, cid), "trial": trial}
    review = skill_review(ctx, a["submission_id"])
    if a["preview_digest"] != review["preview_digest"] or review["status"] != "pending":
        raise Conflict("投稿已处理或企业版本已更新，请重新核对")
    if a["op"] == "approve":
        skills.approve(
            actor,
            review["id"],
            note=a.get("note", ""),
            expected_version=review["base_version"],
        )
    else:
        skills.reject(actor, review["id"], note=a.get("note", ""))
    return skill_review(ctx, review["id"])
