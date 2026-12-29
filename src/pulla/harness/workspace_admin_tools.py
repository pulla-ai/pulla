"""Role-scoped workspace and enterprise management tools for everyday chat sessions.

- `ManageMyWorkspace`: mounted for every authenticated user in normal chat; covers all
  personal modules under 「我的」 (skills, mcp subscriptions, jobs, settings, notifications,
  sessions, files).
- `ManageEnterprise`: mounted in normal chat only when the actor holds at least one
  enterprise management role; covers permitted modules under 「企业管理」 (mcp_pool,
  skill_pool, connectors, templates, settings) with strict per-module RBAC checks.
"""

from __future__ import annotations

from typing import Any

from pulla.harness.runtime import InProcessTool
from pulla.templates.board import operate as board_operate
from pulla.work.errors import Conflict, Missing


def enterprise_modules_for(access, actor: str) -> list[str]:
    """Return the enterprise management modules this actor is permitted to operate."""
    if access is None or not actor:
        return []
    modules: list[str] = []
    if access.can_manage_mcp(actor):
        modules.append("mcp_pool")
    if access.can_manage_skills(actor):
        modules.append("skill_pool")
    if access.can_manage_connectors(actor):
        modules.append("connectors")
    if access.can_design_templates(actor):
        modules.append("templates")
    if access.is_super_admin(actor):
        modules.append("settings")
    return modules


def _compact_mcp_service(svc: dict) -> dict:
    tools = list(svc.get("tools") or [])
    return {
        "name": svc.get("name"),
        "title": svc.get("title") or svc.get("name"),
        "description": svc.get("description") or "",
        "transport": svc.get("transport"),
        "status": svc.get("status"),
        "config": svc.get("config") or {},
        "auth_schema": svc.get("auth_schema") or [],
        "tool_count": len(tools),
        "readonly_count": sum(1 for t in tools if t.get("readonly")),
        "sealed_count": sum(1 for t in tools if t.get("seal_for_work")),
        "tools_sample": [t.get("name") for t in tools[:25]],
        "health": svc.get("health"),
    }


_SECRET_HEADER_NAMES = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
    "api-key",
    "x-auth-token",
    "x-access-token",
})


def _reject_plaintext_secrets(payload: dict) -> None:
    if payload.get("credentials"):
        raise ValueError(
            "严禁在对话工具参数中直接传递明文凭据 credentials；"
            "请先通过 auth_schema 声明凭据字段，再由用户在安全表单或加密凭证卡中录入。"
        )
    for headers in (payload.get("headers"), (payload.get("config") or {}).get("headers") if isinstance(payload.get("config"), dict) else None):
        if isinstance(headers, dict):
            bad = [str(k) for k, v in headers.items() if str(k).strip().lower() in _SECRET_HEADER_NAMES and str(v or "").strip()]
            if bad:
                raise ValueError(
                    f"严禁在 headers 中传递明文鉴权头（{', '.join(bad)}）；"
                    "请改用 auth_schema 声明鉴权头与 prefix，由管理员在安全表单或加密凭证卡中录入密钥。"
                )


def _normalize_transport(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    if val in {"streamable_http", "streamable-http", "streamablehttp", "http"}:
        return "http"
    return val or "http"


def _apply_tool_flags(tools: list[dict], readonly_tools: list[str] | None, write_tools: list[str] | None, seal_tools: list[str] | None) -> list[dict]:
    ro = {str(x).strip() for x in (readonly_tools or ()) if str(x).strip()}
    wr = {str(x).strip() for x in (write_tools or ()) if str(x).strip()}
    sealed = {str(x).strip() for x in (seal_tools or ()) if str(x).strip()}
    if not (ro or wr or sealed):
        return tools
    out = []
    for t in tools:
        item = dict(t)
        tname = item.get("name")
        if tname in ro:
            item["readonly"] = True
            item["readonly_source"] = "admin"
        elif tname in wr:
            item["readonly"] = False
            item["readonly_source"] = "admin"
        if tname in sealed:
            item["seal_for_work"] = True
        out.append(item)
    return out


def personal_workspace_tool(board, actor: str, session_id: str, workspace=None) -> InProcessTool:
    app = board.app

    def handle(arguments: dict[str, Any]):
        args = dict(arguments or {})
        module = str(args.get("module") or "").strip().lower()
        action = str(args.get("action") or "").strip().lower()
        payload = dict(args.get("payload") or {})
        if not module or not action:
            raise ValueError("请指定 module 和 action")

        if module == "skills":
            skills = app.skills
            if action == "list":
                mine = [
                    {
                        k: s.get(k)
                        for k in ("name", "title", "description", "source", "enabled", "mandatory", "version", "follow_latest")
                        if k in s
                    }
                    for s in skills.effective_pool(actor)
                ]
                catalog = [
                    {k: c.get(k) for k in ("name", "title", "description", "current_version", "mandatory")}
                    for c in skills.catalog(actor, include_disabled=False)[:50]
                ]
                return {"my_skills": mine, "enterprise_catalog": catalog}
            if action == "get":
                return skills.detail(actor, str(payload.get("name") or "").strip())
            if action == "save_personal":
                return skills.save_personal(
                    actor,
                    name=str(payload.get("name") or "").strip(),
                    body=str(payload.get("body") or ""),
                    title=str(payload.get("title") or ""),
                    description=str(payload.get("description") or ""),
                )
            if action == "install":
                return skills.install(
                    actor,
                    str(payload.get("name") or "").strip(),
                    version=payload.get("version"),
                    follow=payload.get("follow_latest"),
                    overwrite_personal=bool(payload.get("overwrite_personal")),
                )
            if action == "set_enabled":
                return skills.set_enabled(actor, str(payload.get("name") or "").strip(), bool(payload.get("enabled", True)))
            if action == "uninstall":
                return skills.uninstall(actor, str(payload.get("name") or "").strip())
            if action == "submit_to_enterprise":
                return skills.submit(
                    actor,
                    str(payload.get("name") or "").strip(),
                    note=str(payload.get("note") or ""),
                    target_name=str(payload.get("target_name") or ""),
                )
            raise ValueError(f"skills 不支持 action={action}（支持：list, get, save_personal, install, set_enabled, uninstall, submit_to_enterprise）")

        if module == "mcp":
            mcp = app.mcp
            if action == "list":
                subs = mcp.subscriptions(actor)
                cat = [_compact_mcp_service(s) for s in mcp.catalog(actor, include_disabled=False)]
                return {"subscriptions": subs, "enterprise_catalog": cat}
            if action == "subscribe":
                _reject_plaintext_secrets(payload)
                return mcp.subscribe(actor, payload)
            if action == "update":
                _reject_plaintext_secrets(payload)
                name = str(payload.get("name") or payload.get("service") or "").strip()
                if not name:
                    raise ValueError("请提供要更新的 MCP 服务名 name")
                return mcp.update_subscription(actor, name, payload)
            if action == "unsubscribe":
                name = str(payload.get("name") or payload.get("service") or "").strip()
                if not name:
                    raise ValueError("请提供要取消订阅的 MCP 服务名 name")
                return mcp.unsubscribe(actor, name)
            raise ValueError(f"mcp 不支持 action={action}（支持：list, subscribe, update, unsubscribe）")

        if module == "jobs":
            jobs = app.jobs
            if action == "list":
                return {"jobs": jobs.list(actor)}
            if action == "get":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return {"job": jobs.get(actor, jid), "runs": jobs.runs(actor, jid)[:10]}
            if action == "create":
                return jobs.create(actor, payload)
            if action == "update":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return jobs.update(actor, jid, payload)
            if action == "set_enabled":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return jobs.set_enabled(actor, jid, bool(payload.get("enabled", True)))
            if action == "run_now":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return jobs.run_one(actor, jid)
            if action == "runs":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return {"runs": jobs.runs(actor, jid)[:20]}
            if action == "delete":
                jid = str(payload.get("job_id") or payload.get("id") or "").strip()
                return jobs.delete(actor, jid)
            raise ValueError(f"jobs 不支持 action={action}（支持：list, get, create, update, set_enabled, run_now, runs, delete）")

        if module == "settings":
            exec_store = app.sessions.store.execution
            if action == "get":
                is_admin = app.access.is_super_admin(actor)
                return {
                    "execution_preferences": exec_store.preferences(actor),
                    "current_session_execution": exec_store.session(actor, session_id) if session_id else None,
                    "models": app.settings.models_overview(actor, is_admin),
                }
            if action == "set_execution_mode":
                mode = str(payload.get("mode") or payload.get("permission_level") or "").strip()
                if mode == "full_auto":
                    raise ValueError("全自动模式（full_auto）必须由本人在界面勾选同意条款并完成确认后开启，禁止由助手直接切换")
                if mode not in {"strict", "default", "permissive"}:
                    raise ValueError("请指定执行模式 mode（strict | default | permissive）；开启 full_auto 请由本人在界面操作")
                if session_id and payload.get("scope", "session") != "default_only":
                    return exec_store.switch(actor, session_id, mode, None, make_default=bool(payload.get("make_default")))
                return exec_store.set_default(actor, mode)
            if action == "set_model_slots":
                return app.settings.presets.set_slots("personal", actor, payload)
            raise ValueError(f"settings 不支持 action={action}（支持：get, set_execution_mode, set_model_slots）")

        if module == "notifications":
            store = app.sessions.store
            if action == "list":
                with store.tx(write=False) as db:
                    rows = db.execute(
                        "SELECT id, sender, work_kind, work_id, revision, created_at FROM archive_handoff WHERE recipient=? ORDER BY created_at DESC LIMIT 30",
                        (actor,),
                    ).fetchall()
                    async_rows = db.execute(
                        "SELECT id, session_id, work_kind, work_id, step, step_label, request_id, receipt_id, created_at "
                        "FROM async_receipt_notification WHERE actor=? ORDER BY created_at DESC LIMIT 30",
                        (actor,),
                    ).fetchall()
                    read_ids = {
                        r[0] for r in db.execute("SELECT item_id FROM notification_read WHERE actor=?", (actor,)).fetchall()
                    }
                    dismissed_ids = {
                        r[0] for r in db.execute("SELECT item_id FROM notification_dismissed WHERE actor=?", (actor,)).fetchall()
                    }
                items = [
                    {
                        "id": f"handoff:{r['id']}",
                        "type": "handoff",
                        "sender": r["sender"],
                        "work_kind": r["work_kind"],
                        "work_id": r["work_id"],
                        "revision": r["revision"],
                        "created_at": r["created_at"],
                        "read": f"handoff:{r['id']}" in read_ids,
                    }
                    for r in rows
                    if f"handoff:{r['id']}" not in dismissed_ids
                ] + [
                    {
                        "id": f"async_receipt:{r['receipt_id']}",
                        "type": "async_receipt",
                        "session_id": r["session_id"] or None,
                        "work_kind": r["work_kind"],
                        "work_id": r["work_id"],
                        "step": r["step"],
                        "step_label": r["step_label"],
                        "request_id": r["request_id"],
                        "receipt_id": r["receipt_id"],
                        "created_at": r["created_at"],
                        "read": f"async_receipt:{r['receipt_id']}" in read_ids,
                    }
                    for r in async_rows
                    if f"async_receipt:{r['receipt_id']}" not in dismissed_ids
                ]
                items.sort(key=lambda item: item["created_at"], reverse=True)
                return {"notifications": items[:30]}
            if action in {"mark_read", "dismiss"}:
                item_id = str(payload.get("item_id") or payload.get("id") or "").strip()
                if not item_id:
                    raise ValueError("请提供通知 item_id")
                from pulla.persist import now
                table = "notification_read" if action == "mark_read" else "notification_dismissed"
                col = "read_at" if action == "mark_read" else "dismissed_at"
                with store.tx() as db:
                    db.execute(
                        f"INSERT INTO {table}(actor, item_id, {col}) VALUES(?,?,?) ON CONFLICT(actor, item_id) DO UPDATE SET {col}=excluded.{col}",
                        (actor, item_id, now()),
                    )
                return {"ok": True, "item_id": item_id, "action": action}
            raise ValueError(f"notifications 不支持 action={action}（支持：list, mark_read, dismiss）")

        if module == "sessions":
            if action == "list":
                items = app.sessions.list(actor)
                return {
                    "sessions": [
                        {k: s.get(k) for k in ("id", "title", "updated_at", "work_kind", "work_id") if k in s}
                        for s in items[:30]
                    ]
                }
            if action == "rename":
                sid = str(payload.get("session_id") or session_id or "").strip()
                title = str(payload.get("title") or "").strip()
                if not title:
                    raise ValueError("请填写新标题 title")
                app.sessions.store.rename(actor, sid, title)
                return {"ok": True, "session_id": sid, "title": title}
            if action == "delete":
                sid = str(payload.get("session_id") or "").strip()
                if not sid or sid == session_id:
                    raise Conflict("不能删除当前正在进行的对话，请指定其他 session_id")
                app.sessions.delete(actor, sid)
                return {"ok": True, "deleted": sid}
            raise ValueError(f"sessions 不支持 action={action}（支持：list, rename, delete）")

        if module == "files":
            if action == "list":
                if workspace is None:
                    return {"files": []}
                found = []
                for entry in workspace.list()[:100]:
                    found.append(entry if isinstance(entry, dict) else {"path": str(entry)})
                return {"files": found}
            raise ValueError(f"files 不支持 action={action}（支持：list）")

        raise ValueError(f"不支持的个人模块「{module}」（支持：skills, mcp, jobs, settings, notifications, sessions, files）")

    return InProcessTool(
        name="ManageMyWorkspace",
        description=(
            "操作当前用户「我的」全部个人模块（严格限定本人数据，不泄露明文密钥）："
            "skills(我的技能: list/get/save_personal/install/set_enabled/uninstall/submit_to_enterprise)、"
            "mcp(我的MCP订阅: list/subscribe/update/unsubscribe)、"
            "jobs(定时任务: list/get/create/update/set_enabled/run_now/runs/delete)、"
            "settings(我的设置: get/set_execution_mode/set_model_slots)、"
            "notifications(通知: list/mark_read/dismiss)、"
            "sessions(对话: list/rename/delete)、"
            "files(我的文件: list)。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "module": {
                    "type": "string",
                    "enum": ["skills", "mcp", "jobs", "settings", "notifications", "sessions", "files"],
                },
                "action": {"type": "string", "description": "要执行的操作名"},
                "payload": {"type": "object", "description": "操作所需参数对象"},
            },
            "required": ["module", "action"],
        },
        handler=handle,
        auto_allow=False,
    )


def enterprise_management_tool(board, actor: str, session_id: str) -> InProcessTool | None:
    app = board.app
    permitted = enterprise_modules_for(app.access, actor)
    if not permitted:
        return None

    def handle(arguments: dict[str, Any]):
        args = dict(arguments or {})
        module = str(args.get("module") or "").strip().lower()
        action = str(args.get("action") or "").strip().lower()
        payload = dict(args.get("payload") or {})
        if not module or not action:
            raise ValueError("请指定 module 和 action")

        if module == "mcp_pool":
            app.access.require_mcp_admin(actor)
            mcp = app.mcp
            if action == "list":
                return {"services": [_compact_mcp_service(s) for s in mcp.catalog(actor, include_disabled=True)]}
            if action == "get":
                name = str(payload.get("name") or "").strip()
                return mcp.enterprise(actor, name)
            if action == "discover":
                _reject_plaintext_secrets(payload)
                probe_payload = {**payload, "transport": _normalize_transport(payload.get("transport"))}
                return mcp.discover(actor, probe_payload)
            if action == "upsert":
                _reject_plaintext_secrets(payload)
                reg_payload = dict(payload)
                reg_payload["transport"] = _normalize_transport(reg_payload.get("transport"))
                if "url" in reg_payload and not isinstance(reg_payload.get("config"), dict):
                    reg_payload["config"] = {"url": reg_payload["url"]}
                if "headers" in reg_payload and isinstance(reg_payload["headers"], dict):
                    reg_payload.setdefault("config", {})
                    if isinstance(reg_payload["config"], dict):
                        reg_payload["config"]["headers"] = reg_payload["headers"]
                sync = reg_payload.pop("sync", True) is not False
                readonly_tools = reg_payload.pop("readonly_tools", None)
                write_tools = reg_payload.pop("write_tools", None)
                seal_tools = reg_payload.pop("seal_tools", None)
                saved = mcp.register(actor, reg_payload)
                sync_result = None
                if sync:
                    try:
                        sync_result = mcp.check(actor, saved["name"], {"sync": True})
                        if sync_result.get("service"):
                            saved = sync_result["service"]
                    except Exception as exc:
                        sync_result = {"ok": False, "error": str(exc)}
                if readonly_tools or write_tools or seal_tools:
                    updated_tools = _apply_tool_flags(saved.get("tools") or [], readonly_tools, write_tools, seal_tools)
                    saved = mcp.set_tools(actor, saved["name"], updated_tools)
                out = {"service": _compact_mcp_service(saved)}
                if sync_result is not None:
                    out["sync"] = {k: sync_result.get(k) for k in ("ok", "status", "error", "elapsed_ms", "added", "missing") if k in sync_result}
                return out
            if action in {"sync", "check"}:
                _reject_plaintext_secrets(payload)
                name = str(payload.get("name") or "").strip()
                res = mcp.check(actor, name, {**payload, "sync": action == "sync" or bool(payload.get("sync"))})
                return {**res, "service": _compact_mcp_service(res["service"])} if "service" in res else res
            if action == "set_tools":
                name = str(payload.get("name") or "").strip()
                if payload.get("tools") is not None:
                    tools = list(payload["tools"])
                else:
                    cur = mcp.enterprise(actor, name)
                    tools = _apply_tool_flags(
                        cur.get("tools") or [],
                        payload.get("readonly_tools"),
                        payload.get("write_tools"),
                        payload.get("seal_tools"),
                    )
                return {"service": _compact_mcp_service(mcp.set_tools(actor, name, tools))}
            if action == "enable":
                return mcp.enable(actor, str(payload.get("name") or "").strip())
            if action == "disable":
                return mcp.disable(actor, str(payload.get("name") or "").strip())
            raise ValueError(f"mcp_pool 不支持 action={action}（支持：list, get, discover, upsert, sync, check, set_tools, enable, disable）")

        if module == "skill_pool":
            app.access.require_skill_admin(actor)
            skills = app.skills
            if action == "list":
                return {"skills": skills.catalog(actor, include_disabled=True)}
            if action == "get":
                return skills.enterprise(actor, str(payload.get("name") or "").strip(), payload.get("version"))
            if action == "publish":
                return skills.publish(
                    actor,
                    name=str(payload.get("name") or "").strip(),
                    body=str(payload.get("body") or ""),
                    title=str(payload.get("title") or ""),
                    description=str(payload.get("description") or ""),
                    mandatory=payload.get("mandatory"),
                )
            if action == "set_mandatory":
                return skills.set_mandatory(actor, str(payload.get("name") or "").strip(), bool(payload.get("mandatory")))
            if action == "disable":
                return skills.disable(actor, str(payload.get("name") or "").strip())
            if action == "enable":
                return skills.enable(actor, str(payload.get("name") or "").strip())
            if action == "list_submissions":
                return {"submissions": skills.store.list_submissions()}
            raise ValueError(f"skill_pool 不支持 action={action}（支持：list, get, publish, set_mandatory, disable, enable, list_submissions）")

        if module == "connectors":
            app.access.require_connector_admin(actor)
            directory = board.templates.connectors
            if action == "list":
                return directory.list(
                    offset=int(payload.get("offset") or 0),
                    limit=min(100, max(1, int(payload.get("limit") or 50))),
                    q=str(payload.get("query") or ""),
                )
            if action == "get":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                return directory.get(cid)
            if action == "upsert_system":
                slug = str(payload.get("slug") or payload.get("connector_slug") or "").strip()
                cid = None
                if slug:
                    try:
                        cid = directory.resolve(slug=slug)
                    except Missing:
                        cid = None
                return directory.save_system(actor, payload, cid=cid)
            if action == "delete_system":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                directory.delete(cid, payload.get("capability_name"))
                return {"ok": True, "id": cid}
            if action == "register_mcp_source":
                saved_src = app.mcp.register_connector_source(
                    actor, payload, directory=directory, sync=payload.get("sync", True) is not False
                )
                return app.mcp.summarize_connector_source(saved_src, limit=40)
            if action == "inspect_mcp_source":
                src = app.mcp.connector_source(actor, str(payload.get("name") or "").strip())
                return app.mcp.summarize_connector_source(
                    src,
                    query=str(payload.get("query") or ""),
                    tool_name=str(payload.get("tool_name") or ""),
                    readonly_only=payload.get("readonly_only") is True,
                    offset=int(payload.get("offset") or 0),
                    limit=int(payload.get("limit") or 30),
                )
            if action == "publish_source_to_pool":
                saved = app.mcp.publish_connector_source_to_pool(
                    actor,
                    str(payload.get("name") or "").strip(),
                    pool_name=str(payload.get("pool_name") or "").strip(),
                    directory=directory,
                )
                return {"service": _compact_mcp_service(saved)}
            if action == "probe":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                return directory.probe(actor, cid, payload)
            if action == "save_capability":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                return directory.save_cap(actor, cid, payload)
            if action == "batch_save_capabilities":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                return directory.batch_save_caps(
                    actor, cid, payload.get("capabilities") or [], test_readonly=bool(payload.get("test_readonly"))
                )
            if action == "test_capability":
                cid = directory.resolve(cid=payload.get("id"), slug=payload.get("slug") or payload.get("connector_slug"))
                return directory.test(
                    actor, cid, str(payload.get("name") or payload.get("capability_name") or "").strip(),
                    payload.get("parameters") or {}, actor=actor,
                )
            if action == "request_credential_slot":
                return board.card(actor, session_id, "RequestCredentialSlot", payload)
            raise ValueError(
                f"connectors 不支持 action={action}（支持：list, get, upsert_system, delete_system, "
                "register_mcp_source, inspect_mcp_source, publish_source_to_pool, probe, save_capability, "
                "batch_save_capabilities, test_capability, request_credential_slot）"
            )

        if module == "templates":
            app.access.require_designer(actor)
            templates = board.templates
            if action == "list":
                return {"templates": templates.list(actor)}
            if action == "get":
                return templates.get(actor, str(payload.get("template_id") or payload.get("id") or "").strip())
            if action == "create":
                return templates.create(actor, title=str(payload.get("title") or ""))
            if action == "operate":
                tid = str(payload.get("template_id") or payload.get("id") or "").strip()
                op = str(payload.get("operation") or "").strip()
                op_args = dict(payload.get("args") or {})
                if "draft_no" not in op_args:
                    op_args["draft_no"] = templates.get(actor, tid)["draft"]["draft_no"]
                return board_operate(templates, actor, tid, op, op_args, editor="assistant")
            if action == "publish":
                tid = str(payload.get("template_id") or payload.get("id") or "").strip()
                draft_no = payload.get("draft_no")
                if draft_no is None:
                    draft_no = templates.get(actor, tid)["draft"]["draft_no"]
                return templates.publish(actor, tid, confirmed=True, draft_no=draft_no)
            if action == "disable":
                app.access.require_template_admin(actor)
                return templates.disable(actor, str(payload.get("template_id") or payload.get("id") or "").strip())
            if action == "enable":
                app.access.require_template_admin(actor)
                return templates.enable(actor, str(payload.get("template_id") or payload.get("id") or "").strip())
            if action == "delete":
                app.access.require_template_admin(actor)
                return templates.delete(actor, str(payload.get("template_id") or payload.get("id") or "").strip())
            if action == "set_access":
                app.access.require_template_admin(actor)
                kind = str(payload.get("kind") or "").strip()
                if not kind:
                    raise ValueError("请指定模板标识 kind")
                return app.accounts.save_policy(kind, payload)
            raise ValueError(f"templates 不支持 action={action}（支持：list, get, create, operate, publish, disable, enable, delete, set_access）")

        if module == "settings":
            app.access.require_super_admin(actor)
            if action == "get_overview":
                return {
                    "execution_policy": app.sessions.store.execution.preferences(actor),
                    "models": app.settings.models_overview(actor, True),
                    "groups": app.accounts.groups(),
                }
            if action == "set_execution_policy":
                key = "allow_full_auto" if "allow_full_auto" in payload else "full_auto_enabled"
                if key not in payload:
                    raise ValueError("请提供 allow_full_auto (true/false)")
                return app.sessions.store.execution.set_enterprise(bool(payload[key]))
            if action == "list_accounts":
                return app.accounts.member_page(
                    str(payload.get("query") or ""),
                    str(payload.get("role") or ""),
                    int(payload.get("offset") or 0),
                    min(100, max(1, int(payload.get("limit") or 50))),
                )
            if action == "update_account":
                name = str(payload.get("name") or payload.get("actor") or "").strip()
                if not name:
                    raise ValueError("请提供账号名 name")
                return app.accounts.update_member(name, payload)
            if action == "list_groups":
                return {"groups": app.accounts.groups()}
            if action == "update_group":
                return app.accounts.change_group(
                    payload.get("group_id") or payload.get("id"),
                    str(payload.get("method") or "POST").upper(),
                    payload,
                    membership=bool(payload.get("membership")),
                )
            raise ValueError(f"settings 不支持 action={action}（支持：get_overview, set_execution_policy, list_accounts, update_account, list_groups, update_group）")

        raise ValueError(f"不支持的企业管理模块「{module}」（当前角色可用：{', '.join(permitted)}）")

    mod_descs = {
        "mcp_pool": "mcp_pool(企业MCP池: list/get/discover/upsert/sync/check/set_tools/enable/disable)",
        "skill_pool": "skill_pool(企业技能池: list/get/publish/set_mandatory/disable/enable/list_submissions)",
        "connectors": "connectors(企业连接器: list/get/upsert_system/delete_system/register_mcp_source/inspect_mcp_source/publish_source_to_pool/probe/save_capability/batch_save_capabilities/test_capability/request_credential_slot)",
        "templates": "templates(工单模板: list/get/create/operate/publish/disable/enable/delete/set_access)",
        "settings": "settings(企业设置: get_overview/set_execution_policy/list_accounts/update_account/list_groups/update_group)",
    }
    return InProcessTool(
        name="ManageEnterprise",
        description=(
            "管理员专属：直接操作「企业管理」中本账号有权限的全部模块（绝不返回明文密钥）："
            + "、".join(mod_descs[m] for m in permitted)
            + "。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "module": {"type": "string", "enum": permitted},
                "action": {"type": "string", "description": "要执行的操作名"},
                "payload": {"type": "object", "description": "操作所需参数对象"},
            },
            "required": ["module", "action"],
        },
        handler=handle,
        auto_allow=False,
    )
