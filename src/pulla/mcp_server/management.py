import difflib
from urllib.parse import quote

from pulla.mcp_server.orders import select
from pulla.server.builder import run_trial
from pulla.work.errors import Conflict, Missing
from pulla.work.hashing import fingerprint


def prompt_inventory(ctx):
    skills = ctx.board.app.skills
    entries = {s["name"]: (s, False) for s in skills.catalog(ctx.actor)}
    for item in skills.inventory(ctx.actor):
        if item.get("enabled", True) and item.get("source") == "personal":
            entries[item["name"]] = (item, True)
    return entries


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
        **select(detail, "id title kind issues ready focus versions"),
        "draft": body,
        "draft_no": detail["draft"]["draft_no"],
        "web_url": ctx.base + "/admin/templates/" + quote(detail["id"], safe=""),
    }


def connector(ctx, cid):
    directory = ctx.board.templates.connectors
    item = directory.get(cid)
    caps = [
        {
            **directory.public_tool(t),
            "preview_digest": fingerprint(
                [cid, t["name"], t["updated_at"], item["updated_at"]]
            ),
        }
        for t in item["capabilities"]
    ]
    return {
        **select(item, "id slug name description credential_fields personal_credential_fields credentials"),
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
        elif op == "revise":
            detail = templates.begin_revision(
                actor, a["template_id"], from_version=a.get("from_version")
            )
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
        route = a.get("route") or (routes[0]["id"] if routes else "")
        if not route:
            raise ValueError("请先为模板添加路线")
        trial_args = select(
            a.get("trial", {}), "op order_id step revision token proposal"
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
                **select(trial, "order_id steps status next revision preview frozen"),
                "route": route,
            },
        }
    if name == "connector_manage":
        op = a.get("op", "list")
        if op == "list":
            return {
                **templates.connectors.design_catalogue(),
                "mode": "connector",
                "web_url": ctx.base + "/admin/connectors",
            }
        directory = templates.connectors
        if "credentials" in a or "credentials" in (a.get("connector") or {}):
            raise ValueError("请由管理员在系统的加密凭证表单录入凭据")
        if op == "register_mcp_source":
            return ctx.board.app.mcp.register_connector_source(actor, a["source"], directory=directory)
        if op == "create_connector":
            system = directory.save_system(actor, {**a["connector"], **select(a, "credentials")})
            return connector(ctx, system["id"])
        cid = directory.resolve(cid=a.get("connector_id"), slug=a.get("connector_slug"))
        if op == "update_connector":
            directory.save_system(actor, {**a.get("connector", {}), **select(a, "credentials")}, cid)
        elif op == "save":
            directory.save_cap(actor, cid, a["capability"])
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
