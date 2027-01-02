"""Administrator-only builder sessions, imports, isolated trial orders and verification."""

from uuid import uuid4

from pulla.templates.materials import MAX_IMPORT, import_files, supported

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from pulla.templates.board import operate
from pulla.work.file_contract import missing_files, sample_names
from pulla.templates.rehearsal import rehearsal_pack, sub_order_samples
from pulla.work.declaration import load_pack
from pulla.work.errors import Conflict
from pulla.work.hashing import fingerprint
from pulla.work.registry import Registry
from pulla.work.connector_slots import slot_key
from pulla.work.service import WorkService
from pulla.work.uploads import uploads as decode_uploads


def _format_friction_brief(detail: dict, version: int, record: dict) -> str:
    title = detail.get("title") or detail.get("kind") or "当前模板"
    orders = int(record.get("orders") or 0)
    slots = {
        s.get("id"): s.get("label") or s.get("id")
        for s in ((detail.get("draft") or {}).get("body") or {}).get("slots") or []
        if isinstance(s, dict)
    }
    lines = [f"请基于「{title}」v{version} 的真实办单摩擦数据（累计 {orders} 单），为下一版提出具体的工单模板改进建议："]
    steps = record.get("steps") or {}
    if steps:
        for sid, stat in steps.items():
            label = slots.get(sid, sid)
            parts = []
            if stat.get("redo"):
                parts.append(f"重做 {stat['redo']} 次")
            if stat.get("skip_rate"):
                parts.append(f"跳过率 {round(stat['skip_rate'] * 100, 1)}%")
            if stat.get("step_closed"):
                parts.append(f"截断 {stat['step_closed']} 次")
            if stat.get("failed_rate"):
                parts.append(f"动作失败率 {round(stat['failed_rate'] * 100, 1)}%")
            if stat.get("pending_rate"):
                parts.append(f"等待回执率 {round(stat['pending_rate'] * 100, 1)}%")
            if stat.get("fallback_rate"):
                parts.append(f"自述替代率 {round(stat['fallback_rate'] * 100, 1)}%")
            if parts:
                lines.append(f"- 「{label}」：{'，'.join(parts)}")
    else:
        lines.append("- 暂无各步骤的办理统计。")
    reasons = record.get("redo_reasons") or []
    if reasons:
        formatted_reasons = []
        for r in reasons[:8]:
            lbl = slots.get(r["step"], r["step"])
            cnt = int(r.get("count") or 1)
            suffix = f"（{cnt} 次）" if cnt > 1 else ""
            formatted_reasons.append(f"「{lbl}」{r['reason']}{suffix}")
        lines.append("历史退回理由摘录与次数：" + "；".join(formatted_reasons) + "。")
    lines.append("统计只反映已记录的操作。请区分已知问题与猜想，本次仅讨论建议。")
    return "\n".join(lines)


def run_trial(board, actor, tid, data):
    templates, app = board.templates, board.app
    visual = data.get("mode") == "rehearsal"
    if not visual:
        templates.access.require_connector_admin(actor)
    if visual and data.get("draft_no") is not None:
        with templates.store.tx(False) as db:
            body = templates.store.draft_at(db, tid, data["draft_no"])["body"]
    else:
        body = templates.get(actor, tid)["draft"]["body"]
    pack = rehearsal_pack(body, (data.get("scope") or {}).get("route"), delayed=data.get("delayed") is True) if visual else load_pack(
        body, handlers=templates.forge.registry(body, "test"))
    directory = "rehearsals" if visual else "trials"
    revision_dir = app.data_dir / directory / tid / fingerprint(body)
    if visual:
        revision_dir /= fingerprint(pack.routes[0].id)
    svc = WorkService(revision_dir, Registry([pack, *(sub_order_samples(pack) if visual else [])]))
    scope = dict(data.get("scope") or {})
    oid = data.get("order_id")
    op = data.get("op", "open")
    if op == "open":
        goal = scope.setdefault("goal", pack.variant(scope))
        oid = svc.open(actor, pack.kind, "在线预演", scope, approved_goal=goal)["order_id"]
    else:
        step = data.get("step")
        uploads = {} if visual else decode_uploads(data.get("files", []))
        if op == "sub-order" and visual:
            child = svc.spawn_sub_order(actor, pack.kind, oid, step)["child"]
            svc.put(actor, child["kind"], child["order_id"], "sample", uploads={
                "sub_order_preview.txt": "仅模拟子单归档与父单联动；未运行真实子模板，也未执行外部操作。".encode()})
        elif op == "deliver":
            uploads = {name: "工单模板预演示例".encode() for name in sample_names(pack.slot(step).expected_files, step)} if visual else uploads
            svc.put(actor, pack.kind, oid, step, data=data.get("data"), uploads=uploads)
        elif op == "capture":
            svc.capture(actor, pack.kind, oid, step, data.get("proposal"),
                        handler_name=data.get("handler"), reads=data.get("reads"), keep_open=data.get("keep_open"))
        elif op == "complete":
            ids = data.get("receipt_ids")
            if visual and ids and data.get("simulate_supplements") is True:
                row = next((s for s in svc.read(actor, pack.kind, oid)["steps"] if s["id"] == step), None)
                if not row:
                    raise Conflict("预演中找不到此步骤")
                files = row["files"] + [f for r in row["receipts"] if r["receipt_id"] in ids for f in r["files"]]
                missing = missing_files(pack.slot(step).expected_files, files)
                uploads = {name: "仅供工单模板预演的模拟补件".encode() for name in sample_names(missing, step)}
            svc.complete_step(actor, pack.kind, oid, step, revision=data.get("revision"), receipt_ids=ids, uploads=uploads,
                              confirm_stale_receipt=data.get("confirm_stale_receipt") is True,
                              stale_receipt_note=data.get("stale_receipt_note", ""))
        elif op == "redo":
            svc.store(pack.kind).redo(actor, oid, step, "预演重做", rehearsal=visual)
        elif op == "confirm":
            svc.confirm(actor, pack.kind, oid, step, data["revision"])
        elif op == "skip":
            svc.skip(actor, pack.kind, oid, step, "预演跳过")
        elif op == "prepare":
            svc.prepare_action(actor, pack.kind, oid, step, data.get("proposal") or {},
                               handler_name=data.get("handler"), keep_open=data.get("keep_open"))
        elif op == "submit":
            svc.submit_action(actor, pack.kind, oid, step, token=data.get("token"), user_confirmed=True,
                              keep_open=data.get("keep_open"))
        elif op == "reconcile":
            svc.reconcile(actor, pack.kind, oid, step, request_id=data.get("request") or data.get("request_id"))
        else:
            raise ValueError("未知预演操作")
    return svc.read(actor, pack.kind, oid)


def builder_routes(board):
    app, templates = board.app, board.templates

    async def studio(request):
        actor = templates.require_designer(app._actor(request))
        data = await request.json()
        tid = data.get("template_id")
        origin = data.get("source_session_id")
        starter = data.get("starter") or "blank"
        if origin:
            app.sessions.store.get(actor, origin)
        if tid:
            detail = templates.get(actor, tid)
        else:
            detail = templates.create(actor, title=str(data.get("title") or "").strip())
            tid = detail["id"]
            if not origin and starter == "sample":
                from pulla.packs.issue_triage.pack import DECLARATION_PATH
                from pulla.work.declaration import read_declaration

                body = read_declaration(DECLARATION_PATH)
                body.pop("version", None)
                body["kind"] = "template_" + uuid4().hex[:12]
                body["routes"].sort(key=lambda r: r["id"] != "standard")
                body["routes"][0]["confirm"] = ["report"]
                detail = templates.save_draft(actor, tid, body, base_revision=detail["draft"]["draft_no"])
            elif not origin or data.get("brief"):
                body = dict(detail["draft"]["body"])
                body["kind"] = "template_" + uuid4().hex[:8]
                body["title"] = str(data.get("title") or "").strip()
                body["domain"] = str(data.get("domain") or "general").strip() or "general"
                body["slots"] = []
                body["routes"] = [{"id": "default", "label": "默认路线", "steps": [], "confirm": []}]
                body["goals"] = {"default": "完整路线"}
                detail = templates.save_draft(actor, tid, body, base_revision=detail["draft"]["draft_no"])
        sid = await run_in_threadpool(app.sessions.builder_session, actor, tid)
        await attach_draft(actor, sid, detail, data, origin)
        return JSONResponse({"session_id": sid, "template_id": tid})

    async def attach(request):
        actor = templates.require_designer(app._actor(request))
        sid = request.path_params["sid"]
        app.sessions.store.get(actor, sid)
        data = await request.json()
        tid = data.get("template_id")
        detail = templates.get(actor, tid) if tid else templates.create(actor, title=data.get("title", ""))
        await attach_draft(actor, sid, detail, data, sid)
        return JSONResponse(templates.get(actor, detail["id"]))

    async def attach_draft(actor, sid, detail, data, origin):
        tid = detail["id"]
        prompt = ""
        if data.get("from_version"):
            if data.get("friction") and detail["kind"]:
                record = board.ledger.friction(detail["kind"], data["from_version"])
                prompt = _format_friction_brief(detail, int(data["from_version"]), record)
            templates.begin_revision(actor, tid, from_version=data["from_version"])
        with app.sessions.store.tx(False) as db:
            paths = [
                r[0]
                for r in db.execute(
                    "SELECT path FROM session_upload WHERE session_id=? ORDER BY path", (origin,)
                )
            ]
        workspace = app.sessions.workspace(actor, origin) if origin else None

        def uploads():
            for path in paths:
                if supported(path) and workspace.resolve(path).is_file():
                    yield path.removeprefix("uploads/"), workspace.download(path)[0]

        imported = await run_in_threadpool(import_files, templates, actor, tid, uploads()) if paths else []
        brief = str(data.get("brief") or "").strip()
        if brief:
            prompt = "\n\n".join(filter(None, (brief, prompt)))
        elif imported and not prompt:
            prompt = "请根据已导入的材料协助设计成果流模板。"
        app.sessions.store.set_builder(actor, sid, tid)
        if prompt:
            await run_in_threadpool(app.sessions.start_turn, actor, sid, prompt, include_session=False)

    async def check(request):
        actor = templates.require_designer(app._actor(request))
        tid = request.path_params["tid"]
        detail = templates.get(actor, tid)
        if request.url.path.endswith("/friction"):
            ver = request.query_params.get("version") or detail["current_version"]
            data = board.ledger.friction(detail["kind"], int(ver)) if ver else {"orders": 0, "steps": {}}
            return JSONResponse(data)
        if request.url.path.endswith("/verify"):
            return JSONResponse(detail["audit"])
        if request.method == "GET" and request.path_params.get("name"):
            templates.access.require_connector_admin(actor)
            return JSONResponse(templates.store.last_trial(actor, tid, request.path_params["name"]))
        args = await request.json()
        if request.path_params.get("name"):
            templates.access.require_connector_admin(actor)
            requests = []
            try:
                result = await run_in_threadpool(templates.forge.test, tid, request.path_params["name"], args, requests=requests, actor=actor)
            except ValueError as exc:
                return JSONResponse({"error": str(exc), "request_preview": requests}, status_code=409 if isinstance(exc, Conflict) else 400)
        else:
            result = await run_in_threadpool(operate, templates, actor, tid, args.get("operation"), args)
        return JSONResponse(result)

    def draft_options(actor, tid, data):
        with templates.store.tx(False) as db:
            templates.store.get(db, tid)
            draft = templates.store.current_draft(db, tid)
        if data.get("draft_no") != draft["draft_no"]:
            raise Conflict("模板草稿已更新，请重新打开预览")
        body = draft["body"]
        pack = load_pack(body, handlers=templates.forge.registry(body, "test"), require_handlers=False)
        return board.opening_card(pack, data.get("intent"), data.get("scope"))

    async def opening_options(request):
        actor = templates.require_designer(app._actor(request))
        data = await request.json()
        return JSONResponse(await run_in_threadpool(draft_options, actor, request.path_params["tid"], data))

    async def trial(request):
        actor = templates.require_designer(app._actor(request))
        data = await request.json()
        result = await run_in_threadpool(run_trial, board, actor, request.path_params["tid"], data)
        return JSONResponse(result)

    async def sealed_sources(request):
        templates.access.require_connector_admin(app._actor(request))
        sealed = request.url.path.endswith("/sealed-sources")
        return JSONResponse(
            [
                {
                    "service": s["name"],
                    "service_title": s.get("title") or s["name"],
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "readonly": bool(t.get("readonly")),
                    "seal_for_work": bool(t.get("seal_for_work")),
                    "input_schema": t.get("input_schema") or {"type": "object"},
                }
                for s in app.mcp.store.list_enterprise(include_connector_sources=sealed)
                for t in s["tools"]
                if ((s.get("connector_only") or t.get("seal_for_work")) if sealed else t.get("readonly") and not t.get("seal_for_work"))
            ]
        )

    async def mcp_catalog(request):
        actor = app._actor(request)
        if not templates.access.can_manage_mcp(actor):
            templates.access.require_connector_admin(actor)
        return JSONResponse(
            [
                {
                    "service": s["name"],
                    "service_title": s.get("title") or s["name"],
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "readonly": bool(t.get("readonly")),
                    "seal_for_work": bool(t.get("seal_for_work")),
                    "input_schema": t.get("input_schema") or {"type": "object"},
                }
                for s in app.mcp.store.list_enterprise(include_connector_sources=templates.access.can_manage_connectors(actor))
                for t in s.get("tools") or []
            ]
        )

    async def mcp_seal(request):
        actor = templates.access.require_mcp_admin(app._actor(request))
        data = await request.json()
        svc_name = str(data.get("service") or "").strip()
        tool_name = str(data.get("tool") or "").strip()
        if not svc_name or not tool_name:
            raise ValueError("请指定企业 MCP 服务和工具名称")
        svc = app.mcp.store.get_enterprise(svc_name)
        tools = [dict(t) for t in svc.get("tools") or []]
        target = next((t for t in tools if t.get("name") == tool_name), None)
        if not target:
            raise ValueError("该企业 MCP 服务中找不到工具：" + tool_name)
        target["seal_for_work"] = bool(data.get("seal_for_work", True))
        if "readonly" in data and data["readonly"] is not None:
            target["readonly"] = bool(data["readonly"])
            target["readonly_source"] = "admin"
        updated = app.mcp.store.upsert_enterprise(actor, {**svc, "tools": tools})
        saved_tool = next((t for t in updated.get("tools") or [] if t.get("name") == tool_name), target)
        return JSONResponse(
            {
                "service": svc_name,
                "name": tool_name,
                "readonly": bool(saved_tool.get("readonly")),
                "seal_for_work": bool(saved_tool.get("seal_for_work")),
                "input_schema": saved_tool.get("input_schema") or {"type": "object"},
            }
        )

    async def parse_curl(request):
        templates.access.require_connector_admin(app._actor(request))
        from pulla.templates.curl_parser import parse_curl_command

        data = await request.json()
        parsed = parse_curl_command(str(data.get("curl") or ""), kind=str(data.get("kind") or "action"))
        return JSONResponse(parsed)

    async def credentials(request):
        actor = templates.access.require_connector_admin(app._actor(request))
        env, name = request.path_params["env"], request.path_params["name"]
        key = slot_key(env, name)
        if request.method == "GET":
            existing = app.secrets.get_json(key) or {}
            return JSONResponse(
                {"environment": env, "name": name, "configured": bool(existing), "keys": sorted(existing)}
            )
        values = await request.json()
        if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
            raise ValueError("凭证应为命名字符串字段")
        with templates.store.tx() as db:
            previous = app.secrets.get_json(key) or {}
            merged = {**previous, **{k: v for k, v in values.items() if v}}
            changed = sorted(k for k in merged if previous.get(k) != merged[k])
            affected = []
            if changed:
                app.secrets.put_json(key, merged)
                if env == "test":
                    affected = templates.connectors.recheck_credentials(db, name, changed)
        sid = request.query_params.get("session_id")
        if sid:
            app.sessions.store.credential_card(actor, sid, saved=(name, env))
        return JSONResponse({"environment": env, "name": name, "configured": bool(merged), "keys": sorted(merged),
                             "changed_keys": changed, "retest": affected})

    async def sealed_library(request):
        actor = templates.access.require_connector_admin(app._actor(request))
        if request.method == "GET":
            kind = request.query_params.get("kind") or None
            return JSONResponse({"tools": templates.list_library(actor, kind=kind)})
        if request.method == "DELETE":
            templates.delete_library_tool(actor, request.path_params["name"])
            return JSONResponse({"deleted": request.path_params["name"]})
        data = await request.json()
        saved = templates.save_library_tool(
            actor,
            str(data.get("name") or "").strip(),
            data.get("spec") or {},
            title=str(data.get("title") or "").strip(),
            description=str(data.get("description") or "").strip(),
            source_template_id=data.get("source_template_id"),
        )
        return JSONResponse(saved, status_code=201)

    async def materials(request):
        actor = templates.require_designer(app._actor(request))
        tid = request.path_params["tid"]
        templates.get(actor, tid)
        form = await request.form(max_part_size=32 * 1024 * 1024, max_files=32, max_fields=64)
        files = []
        total = 0
        for upload in form.getlist("file"):
            raw = await upload.read(MAX_IMPORT - total + 1)
            total += len(raw)
            if total > MAX_IMPORT:
                raise ValueError("本次导入超过 16 MiB")
            files.append((upload.filename, raw))
        items = await run_in_threadpool(import_files, templates, actor, tid, files)
        if not items:
            raise ValueError("没有可读取的参考材料（支持 txt、md、csv、tsv、json、yaml、xlsx、常见脚本及 zip 压缩包）")
        return JSONResponse({"materials": items})

    async def duplicate(request):
        actor = templates.require_admin(app._actor(request))
        tid = request.path_params["tid"]
        src = templates.get(actor, tid)
        body = dict((src.get("draft") or {}).get("body") or {})
        body.pop("version", None)
        body.pop("sealed_services", None)
        base_title = (body.get("title") or src.get("title") or "工单模板").strip()
        body["title"] = f"{base_title}（副本）"
        body["kind"] = "template_" + uuid4().hex[:8]
        created = templates.create(actor, title=body["title"])
        saved = templates.save_draft(actor, created["id"], body, base_revision=created["draft"]["draft_no"])
        return JSONResponse(saved, status_code=201)

    async def export_pack(request):
        actor = templates.require_admin(app._actor(request))
        tid = request.path_params["tid"]
        src = templates.get(actor, tid)
        body = dict((src.get("draft") or {}).get("body") or {})
        body.pop("sealed_services", None)
        body.pop("version", None)
        return JSONResponse(body)

    async def import_pack(request):
        actor = templates.require_admin(app._actor(request))
        data = await request.json()
        raw = data.get("declaration")
        if isinstance(raw, str):
            import yaml
            from pulla.work.declaration import parse_declaration_text

            looks_json = raw.lstrip().startswith(("{", "["))
            if looks_json:
                try:
                    raw = parse_declaration_text(raw, format="json")
                except ValueError as exc:
                    raise ValueError(
                        "JSON 格式错误：模板 JSON 语法不正确，请检查逗号、引号与括号是否完整"
                    ) from exc
            else:
                try:
                    raw = parse_declaration_text(raw, format="yaml")
                except (ValueError, yaml.YAMLError) as exc:
                    raise ValueError(
                        "模板 YAML 格式错误：文件不是合法的 JSON 或 YAML，请检查文件格式"
                    ) from exc
        if not isinstance(raw, dict):
            raise ValueError("请提供合法的模板声明 JSON 或 YAML")
        body = dict(raw)
        body.pop("version", None)
        body.pop("sealed_services", None)
        kind = str(body.get("kind") or "").strip()
        existing_kinds = {t.get("kind") for t in templates.list(actor)}
        if not kind or kind in existing_kinds:
            body["kind"] = (kind + "_" if kind else "template_") + uuid4().hex[:6]
        title = str(body.get("title") or "导入的工单模板").strip()
        body["title"] = title
        created = templates.create(actor, title=title)
        saved = templates.save_draft(actor, created["id"], body, base_revision=created["draft"]["draft_no"])
        return JSONResponse(saved, status_code=201)

    routes = [
        ("/api/builder/studio", studio, "POST"),
        ("/api/sessions/{sid}/builder/attach", attach, "POST"),
        ("/api/templates/import-pack", import_pack, "POST"),
        ("/api/templates/{tid}/duplicate", duplicate, "POST"),
        ("/api/templates/{tid}/export", export_pack, "GET"),
        ("/api/templates/{tid}/readonly-sources", sealed_sources, "GET"),
        ("/api/templates/{tid}/sealed-sources", sealed_sources, "GET"),
        ("/api/templates/{tid}/mcp-catalog", mcp_catalog, "GET"),
        ("/api/templates/{tid}/mcp-seal", mcp_seal, "POST"),
        ("/api/connectors/catalog/mcp-tools", mcp_catalog, "GET"),
        ("/api/connectors/catalog/parse-curl", parse_curl, "POST"),
        ("/api/templates/{tid}/parse-curl", parse_curl, "POST"),
        ("/api/templates/{tid}/verify", check, "POST"),
        ("/api/templates/{tid}/friction", check, "GET"),
        ("/api/templates/{tid}/handlers/{name}/test", check, "POST"),
        ("/api/templates/{tid}/handlers/{name}/test", check, "GET"),
        ("/api/templates/{tid}/board", check, "POST"),
        ("/api/templates/{tid}/opening-options", opening_options, "POST"),
        ("/api/templates/{tid}/trial", trial, "POST"),
        ("/api/templates/{tid}/import", materials, "POST"),
        ("/api/work/credentials/{env}/{name}", credentials, "GET"),
        ("/api/work/credentials/{env}/{name}", credentials, "PUT"),
        ("/api/sealed-library", sealed_library, "GET"),
        ("/api/sealed-library", sealed_library, "POST"),
        ("/api/sealed-library/{name}", sealed_library, "DELETE"),
    ]
    return [Route(path, app._catch(handler), methods=[method]) for path, handler, method in routes]
