"""HTTP surface for the administrator's connector directory."""

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from pulla.templates.connectors import PACK_LIMIT, read_pack, zip_pack
from pulla.work.errors import Conflict, Missing


def connector_routes(board):
    app, templates = board.app, board.templates
    directory = templates.connectors

    async def personal(req):
        actor = app._actor(req)
        if req.method == "GET":
            data = {"connectors": await run_in_threadpool(directory.personal, actor)}
        else:
            values = {} if req.method == "DELETE" else await req.json()
            if not isinstance(values, dict) or set(values) - {"environment", "credentials"}:
                raise ValueError("请指定环境与本人的凭证字段")
            env = req.query_params.get("environment") if req.method == "DELETE" else values.get("environment")
            data = await run_in_threadpool(directory.set_personal, actor, req.path_params["cid"], env,
                                           values.get("credentials"), clear=req.method == "DELETE")
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def sources(req, actor):
        name = req.path_params.get("name")
        if req.method == "GET":
            rows = app.mcp.connector_sources(actor)
            from pulla.container.docker import runtime_mode
            return JSONResponse({"sources": rows, "local_stdio": runtime_mode(app.mcp.hub.environ) == "local"})
        if req.method == "DELETE":
            app.mcp.store.delete_connector_source(name)
            return Response(status_code=204)
        data = await req.json()
        if name:
            app.mcp.connector_source(actor, name)
            data["name"] = name
        result = await run_in_threadpool(app.mcp.register_connector_source, actor, data,
                                         directory=directory, sync=data.get("sync", True) is True)
        return JSONResponse(result)

    async def publish_source_to_pool(req, actor):
        name = req.path_params["name"]
        try:
            body = await req.json()
        except Exception:
            body = {}
        result = await run_in_threadpool(
            app.mcp.publish_connector_source_to_pool,
            actor,
            name,
            pool_name=str((body or {}).get("pool_name") or "").strip(),
            directory=directory,
        )
        return JSONResponse(result, status_code=201)

    async def studio(req, actor):
        sessions = board.sessions
        sid = req.path_params.get("sid")
        if sid:
            item = sessions.get(actor, sid)
            if item.get("source") != "connector_studio":
                raise Missing("没有这个接入会话")
            if req.method == "PATCH":
                data = await req.json()
                cid = directory.resolve(cid=data["connector"]) if data.get("connector") else None
                if cid != item.get("connector_id"):
                    if not cid or not sessions.store.bind_connector(actor, sid, cid, directory.get(cid)["name"]):
                        raise Conflict("这场对话已关联系统，请打开目标系统的对话")
                    item = sessions.get(actor, sid)
            return JSONResponse(item)
        if req.method == "GET":
            return JSONResponse({"sessions": sessions.store.connector_sessions(actor)})
        data = await req.json()
        system = directory.get(directory.resolve(cid=data["connector"])) if data.get("connector") else {}
        item = sessions.create(actor, title=system.get("name") or "Connector Studio", source="connector_studio")
        sessions.store.set_flags(actor, item["id"], builder_sandbox=True)
        item["builder_sandbox"] = True
        if system:
            sessions.store.bind_connector(actor, item["id"], system["id"], system["name"])
            item["connector_id"] = system["id"]
        return JSONResponse(item, status_code=201)

    async def systems(req, actor):
        if req.method == "GET":
            params = req.query_params
            if params.get("catalog") == "1":
                return JSONResponse(directory.design_catalogue())
            return JSONResponse(directory.list(max(0, int(params.get("offset", 0))),
                                max(1, min(200, int(params.get("limit", 100)))), params.get("q", "")))
        return JSONResponse(directory.save_system(actor, await req.json()), status_code=201)

    async def system(req, actor):
        cid = req.path_params["cid"]
        if req.method == "DELETE":
            directory.delete(cid)
            return Response(status_code=204)
        if req.method == "PUT":
            return JSONResponse(directory.save_system(actor, await req.json(), cid))
        return JSONResponse(directory.get(cid))

    async def save(req, actor):
        return JSONResponse(directory.save_cap(actor, req.path_params["cid"], await req.json()), status_code=201)

    async def batch_save(req, actor):
        body = await req.json()
        result = await run_in_threadpool(
            directory.batch_save_caps,
            actor,
            req.path_params["cid"],
            body.get("capabilities") or [],
            test_readonly=body.get("test_readonly") is True,
        )
        return JSONResponse(result, status_code=201 if result["saved_count"] else 400)

    async def probe(req, actor):
        body = await req.json()
        try:
            result = await run_in_threadpool(directory.probe, actor, req.path_params["cid"], body)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 400)
        return JSONResponse(result)

    async def remove(req, actor):
        directory.delete(**req.path_params)
        return Response(status_code=204)

    async def trial(req, actor):
        if req.method == "GET":
            return JSONResponse(directory.last_trial(actor, **req.path_params))
        body = await req.json()
        requests, diagnostics = [], {}
        try:
            result = await run_in_threadpool(directory.test, **req.path_params, actor=actor, requests=requests, diagnostics=diagnostics,
                                            values=body.get("parameters", body.get("proposal", {})))
        except ValueError as exc:
            return JSONResponse({"error": str(exc), "request_preview": requests, **diagnostics},
                                status_code=409 if isinstance(exc, Conflict) else 400)
        return JSONResponse(result)

    async def binding(req, actor):
        body = await req.json()
        return JSONResponse(directory.binding(**req.path_params, bindings=body.get("input_bindings", {})))

    async def export(req, actor):
        bundle = directory.export(req.path_params["cid"])
        zipped = req.query_params.get("format") == "zip"
        filename = bundle["connector"]["slug"] + (".zip" if zipped else ".connector.json")
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
        if zipped:
            return Response(zip_pack(bundle), media_type="application/zip", headers=headers)
        return JSONResponse(bundle, headers=headers)

    async def load(req, actor):
        if "multipart/form-data" in req.headers.get("content-type", ""):
            async with req.form(max_files=1, max_fields=1, max_part_size=PACK_LIMIT) as form:
                upload = form.get("file")
                if not hasattr(upload, "read"):
                    raise ValueError("请选择连接器文件")
                bundle = read_pack(await upload.read(PACK_LIMIT + 1))
                confirmed = form.get("confirm") == "true"
        else:
            body = await req.json()
            bundle, confirmed = body.get("pack", body), body.get("confirm") is True
        return JSONResponse(directory.import_pack(actor, bundle, confirmed), status_code=201 if confirmed else 200)

    def route(path, handler, methods):
        async def admin(request):
            actor = app._actor(request)
            if handler in (sources, studio, publish_source_to_pool):
                templates.access.require_connector_admin(actor)
            if not templates.access.can_manage_connectors(actor):
                templates.require_designer(actor)
                if request.method == "GET" and handler in (systems, system):
                    return JSONResponse(directory.design_catalogue(request.path_params.get("cid")))
                if handler is binding:
                    body = await request.json()
                    result = directory.binding(**request.path_params, bindings=body.get("input_bindings", {}))
                    result["spec"] = {k: result["spec"][k] for k in ("connector_tool", "input_bindings", "kind")}
                    return JSONResponse(result)
                templates.require_admin(actor)
            return await handler(request, actor)
        return Route("/api/connectors" + path, app._catch(admin), methods=methods)

    return [
        Route("/api/me/connector-credentials", app._catch(personal), methods=["GET"]),
        Route("/api/me/connector-credentials/{cid}", app._catch(personal), methods=["PUT", "DELETE"]),
        route("", systems, ["GET", "POST"]), route("/import", load, ["POST"]),
        route("/sources", sources, ["GET", "POST"]), route("/sources/{name}", sources, ["PUT", "DELETE"]),
        route("/sources/{name}/publish-pool", publish_source_to_pool, ["POST"]),
        route("/studio", studio, ["GET", "POST"]), route("/studio/{sid}", studio, ["GET", "PATCH"]),
        route("/{cid}", system, ["GET", "PUT", "DELETE"]), route("/{cid}/export", export, ["GET"]),
        route("/{cid}/capabilities", save, ["POST"]),
        route("/{cid}/capabilities/batch", batch_save, ["POST"]),
        route("/{cid}/probe", probe, ["POST"]),
        route("/{cid}/capabilities/{name}", remove, ["DELETE"]),
        route("/{cid}/capabilities/{name}/test", trial, ["GET", "POST"]),
        route("/{cid}/capabilities/{name}/binding", binding, ["POST"]),
    ]
