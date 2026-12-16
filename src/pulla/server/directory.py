"""Enterprise configuration endpoints. Template use is evaluated separately at each work surface."""

from starlette.responses import JSONResponse
from starlette.routing import Route

from pulla.work.errors import Missing


def directory_routes(board):
    app, templates = board.app, board.templates
    store, access = app.accounts, app.access

    async def roles(request):
        access.require_super_admin(app._actor(request))
        name = request.path_params["name"]
        store.update_member(name, await request.json())
        return JSONResponse({"name": name, **access.capabilities(name)})

    async def groups(request):
        actor = app._actor(request)
        if request.method == "GET":
            access.require_template_admin(actor)
            items = store.groups()
            if not access.is_super_admin(actor):
                items = [{"id": g["id"], "name": g["name"]} for g in items]
            return JSONResponse({"groups": items})
        access.require_super_admin(actor)
        body = await request.json() if request.method != "DELETE" else {}
        result = store.change_group(
            request.path_params.get("gid"),
            request.method,
            body,
            membership=request.url.path.endswith("/members"),
        )
        return JSONResponse(result, status_code=201 if request.method == "POST" else 200)

    async def policy(request):
        actor = access.require_template_admin(app._actor(request))
        kind = request.path_params.get("kind")
        declared_tags = []
        visibility = "enterprise_archive"
        if kind is None:
            draft = templates.get(actor, request.path_params["tid"])
            kind = draft.get("kind") or draft["draft"]["body"].get("kind")
            declared_tags = draft["draft"]["body"].get("tags", [])
            visibility = draft["draft"]["body"].get("visibility") or "enterprise_archive"
        elif kind not in app.work.kinds():
            raise Missing("找不到此模板")
        else:
            visibility = app.work.pack(kind).visibility
        if not kind:
            raise ValueError("请先保存模板标识")
        result = store.template_policy(kind)
        if not result["updated_at"]:
            try:
                pack_obj = app.work.pack(kind)
                declared_tags = list(pack_obj.tags)
                visibility = pack_obj.visibility
            except Missing:
                pass
            result["tags"] = declared_tags
        if request.method == "PUT":
            result = store.save_policy(kind, {"tags": result["tags"], **await request.json()})
        result = {**result, "visibility": visibility}
        return JSONResponse(result)

    return [
        Route(path, app._catch(fn), methods=methods)
        for path, fn, methods in [
            ("/api/auth/accounts/{name}/roles", roles, ["PUT"]),
            ("/api/groups", groups, ["GET", "POST"]),
            ("/api/groups/{gid}", groups, ["PUT", "DELETE"]),
            ("/api/groups/{gid}/members", groups, ["PUT"]),
            ("/api/templates/{tid}/access", policy, ["GET", "PUT"]),
            ("/api/work/templates/{kind}/access", policy, ["GET", "PUT"]),
        ]
    ]
