"""Starlette app: template management API and optional static web build."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from pulla.packs.issue_triage import issue_triage_handlers, issue_triage_pack
from pulla.templates.access import Access, Forbidden, load_access
from pulla.templates.service import TemplateService
from pulla.work.errors import Conflict, Missing
from pulla.work.handlers import HandlerRegistry
from pulla.work.registry import Registry
from pulla.work.service import WorkService


def create_app(
    data_dir,
    *,
    access: Access | None = None,
    handlers: HandlerRegistry | None = None,
    registry: Registry | None = None,
    model=None,
    include_issue_triage: bool = True,
    include_starter_packs: bool = False,
    static_dir=None,
    clock=None,
    connectors=None,
    browser=None,
    environ=None,
    manage_runtime=False,
):
    try:
        from starlette.applications import Starlette
        from starlette.concurrency import run_in_threadpool
        from starlette.middleware.cors import CORSMiddleware
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response
        from starlette.routing import Mount, Route
        from starlette.staticfiles import StaticFiles
    except ImportError as exc:
        raise RuntimeError("启动 HTTP 服务需要安装可选依赖 pulla[server]（starlette 与 uvicorn）") from exc

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    from pulla.auth import AccountStore

    accounts = AccountStore(data_dir / "harness.sqlite")
    base_access = access or load_access(environ=environ)
    accounts.initial_admins = base_access.admins
    accounts.initial_designers = base_access.designers
    access = Access(admins=base_access.admins, designers=base_access.designers, directory=accounts)
    use_demo = include_issue_triage and registry is None and handlers is None
    use_starters = include_starter_packs and registry is None
    initial_packs = []
    if include_issue_triage:
        from pulla.packs.general_delivery import general_delivery_pack
        from pulla.packs.issue_triage.backend import PersistentTicket

        backend = PersistentTicket(data_dir / "work" / "issue_triage_source.sqlite")
        handlers = handlers or issue_triage_handlers(backend)
        initial_packs.extend([issue_triage_pack(backend), general_delivery_pack()])
    else:
        handlers = handlers or HandlerRegistry()
    if include_starter_packs:
        from pulla.packs.starters import starter_handlers, starter_packs

        starter_handlers(data_dir / "work" / "starter_ledger.sqlite", registry=handlers)
        initial_packs.extend(starter_packs(handlers))
    registry = registry or Registry(initial_packs)
    work = WorkService(data_dir / "work", registry, access=access, environ=environ)

    from pulla.server.harness_api import HarnessApp

    harness = HarnessApp(
        data_dir,
        access,
        accounts=accounts,
        model=model,
        clock=clock,
        connectors=connectors,
        browser=browser,
        environ=environ,
        work=work,
    )

    templates = TemplateService(
        data_dir / "templates.sqlite",
        access=access,
        handlers=handlers,
        registry=registry,
        work_service=work,
        forge_services=(harness.secrets, harness.mcp),
        test_handlers=issue_triage_handlers() if use_demo else None,
    )

    if use_demo:
        from pulla.packs.general_delivery import DECLARATION_PATH as GENERAL_DELIVERY_PATH
        from pulla.packs.issue_triage import DECLARATION_PATH

        templates.seed_builtin(json.loads(DECLARATION_PATH.read_text(encoding="utf-8")))
        templates.seed_builtin(json.loads(GENERAL_DELIVERY_PATH.read_text(encoding="utf-8")))
    if use_starters:
        from pulla.packs.starters import starter_declarations

        for decl in starter_declarations():
            templates.seed_builtin(decl)

    from pulla.server.workbench import Workbench, work_routes
    from pulla.server.builder import builder_routes
    board = Workbench(harness, templates)
    harness.sessions.workbench = board
    harness.skills.store.reconcile_usage(work)

    def _actor(request: Request) -> str:
        from pulla.auth import request_actor

        return request_actor(request, harness.accounts)

    def _admin(request: Request) -> str:
        return templates.require_admin(_actor(request))

    def _error(exc, status=400):
        return JSONResponse({"error": str(exc)}, status_code=status)

    async def me(request: Request):
        actor = _actor(request)
        if not actor:
            return JSONResponse({"error": "请先登录"}, status_code=401)
        public = harness.settings.public_model(actor) if model is None else {"configured": True, "model": getattr(model, "model", ""), "base_url": getattr(model, "base_url", ""), "source": "injected"}
        return JSONResponse(
            {
                "actor": actor,
                **access.capabilities(actor),
                "personal_connector_credentials": True,
                "model_configured": (model is not None) or public.get("configured"),
                "model": {k: public[k] for k in ("configured", "model", "base_url", "source") if k in public},
            }
        )

    async def list_templates(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            return JSONResponse({"templates": await run_in_threadpool(templates.list, actor)})
        except Forbidden as exc:
            return _error(exc, 403)

    async def create_template(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            payload = await _json(request)
            created = templates.create(actor, title=(payload.get("title") or ""))
            return JSONResponse(created, status_code=201)
        except Forbidden as exc:
            return _error(exc, 403)

    async def get_template(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            return JSONResponse(await run_in_threadpool(
                templates.get, actor, request.path_params["template_id"], since=request.query_params.get("since")
            ))
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)

    async def save_draft(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            payload = await _json(request)
            body = payload.get("draft") or payload.get("body") or payload
            if "draft" in body and set(body) <= {"draft", "body"}:
                body = body["draft"]
            return JSONResponse(await run_in_threadpool(
                templates.save_draft, actor, request.path_params["template_id"], body, base_revision=payload.get("draft_no")
            ))
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)
        except (Conflict, ValueError) as exc:
            return _error(exc, 409)

    async def upload_material(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            form = await request.form(max_part_size=32 * 1024 * 1024, max_files=32, max_fields=64)
            upload = form.get("file") or form.get("material")
            if upload is None:
                return _error(ValueError("请上传一份文本材料"), 400)
            filename = getattr(upload, "filename", None) or form.get("filename") or "material.txt"
            body = await upload.read()
            media_type = getattr(upload, "content_type", None) or ""
            result = templates.upload_material(
                actor, request.path_params["template_id"], str(filename), body, media_type
            )
            # Do not echo huge file bodies on the list endpoint; include a short excerpt.
            result = dict(result)
            text = result.pop("text", "")
            result["excerpt"] = text[:4000]
            return JSONResponse(result, status_code=201)
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)
        except ValueError as exc:
            return _error(exc, 400)

    async def read_material(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            item = templates.material(actor, request.path_params["template_id"], request.path_params["sha"])
            return JSONResponse(item)
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)

    async def post_message(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            template_id = request.path_params["template_id"]
            payload = await _json(request)
            text = (payload.get("text") or payload.get("message") or "").strip()
            if not text:
                return _error(ValueError("请先说一句，或说明上传了什么材料"), 400)
            templates.add_turn(actor, template_id, "user", {"text": text})
            # Model turns can take a while; keep the event loop free so the
            # rest of the API stays responsive.
            result = await run_in_threadpool(_template_runtime_turn, actor, template_id, text)
            templates.add_turn(
                actor,
                template_id,
                "assistant",
                {"text": result["text"], "tool_trace": result.get("tool_trace") or []},
            )
            detail = templates.get(actor, template_id)
            return JSONResponse(
                {
                    "text": result["text"],
                    "tool_trace": result.get("tool_trace") or [],
                    "model_configured": result.get("model_configured"),
                    "draft": detail["draft"],
                    "issues": detail["issues"],
                    "ready": detail["ready"],
                    "focus": detail["focus"],
                    "turns": detail.get("turns") or [],
                }
            )
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)

    async def publish(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            payload = await _json(request)
            confirmed = bool(payload.get("confirmed"))
            result = await run_in_threadpool(templates.publish, actor, request.path_params["template_id"],
                                             confirmed=confirmed, draft_no=payload.get("draft_no"))
            return JSONResponse(result)
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)
        except (Conflict, ValueError, SyntaxError) as exc:
            return _error(exc, 409)

    async def disable(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            return JSONResponse(templates.disable(actor, request.path_params["template_id"]))
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)

    async def enable(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            return JSONResponse(templates.enable(actor, request.path_params["template_id"]))
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)
        except Conflict as exc:
            return _error(exc, 409)

    async def begin_revision(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            payload = await _json(request)
            version = payload.get("from_version")
            return JSONResponse(
                templates.begin_revision(
                    actor, request.path_params["template_id"], from_version=version
                )
            )
        except Forbidden as exc:
            return _error(exc, 403)
        except (Missing, Conflict) as exc:
            return _error(exc, 409 if isinstance(exc, Conflict) else 404)

    async def delete_template(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            template_id = request.path_params["template_id"]
            result = templates.delete(actor, template_id)
            with harness.sessions.store.tx(False) as db:
                builders = db.execute(
                    "SELECT actor, id FROM chat_session WHERE builder_id=? AND source='builder'",
                    (template_id,),
                ).fetchall()
            for owner, sid in builders:
                harness.sessions.delete(owner, sid)
            workspace = (data_dir / "template-sessions" / template_id).resolve()
            root = (data_dir / "template-sessions").resolve()
            if workspace.parent == root and workspace.is_dir():
                import shutil

                shutil.rmtree(workspace, ignore_errors=True)
            return JSONResponse(result)
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)
        except Conflict as exc:
            return _error(exc, 409)

    async def versions(request: Request):
        try:
            actor = access.require_designer(_actor(request))
            return JSONResponse({"versions": templates.versions(actor, request.path_params["template_id"])})
        except Forbidden as exc:
            return _error(exc, 403)
        except Missing as exc:
            return _error(exc, 404)

    async def handlers_catalogue(request: Request):
        try:
            actor = _admin(request)
            return JSONResponse({"handlers": templates.handlers_catalogue(actor)})
        except Forbidden as exc:
            return _error(exc, 403)


    def _template_runtime_turn(actor: str, template_id: str, text: str) -> dict:
        # The older HTTP entry point shares the studio session lifecycle too:
        # permissions, cancellation, isolation, events and restart recovery.
        sid = harness.sessions.builder_session(actor, template_id)
        return harness.sessions.run_turn(actor, sid, text, wait=True)

    async def _json(request: Request) -> dict:
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                data = await request.json()
            except json.JSONDecodeError:
                return {}
            return data if isinstance(data, dict) else {}
        return {}

    from pulla.server.onboarding import routes as onboarding_routes
    routes = [
        *onboarding_routes(harness, templates, harness._actor),
        Route("/api/me", me),
        Route("/api/templates", list_templates, methods=["GET"]),
        Route("/api/templates", create_template, methods=["POST"]),
        Route("/api/templates/{template_id}", get_template, methods=["GET"]),
        Route("/api/templates/{template_id}", delete_template, methods=["DELETE"]),
        Route("/api/templates/{template_id}/draft", save_draft, methods=["PUT"]),
        Route("/api/templates/{template_id}/materials", upload_material, methods=["POST"]),
        Route("/api/templates/{template_id}/materials/{sha}", read_material),
        Route("/api/templates/{template_id}/messages", post_message, methods=["POST"]),
        Route("/api/templates/{template_id}/publish", publish, methods=["POST"]),
        Route("/api/templates/{template_id}/disable", disable, methods=["POST"]),
        Route("/api/templates/{template_id}/enable", enable, methods=["POST"]),
        Route("/api/templates/{template_id}/revisions", begin_revision, methods=["POST"]),
        Route("/api/templates/{template_id}/versions", versions),
        Route("/api/handlers", handlers_catalogue),
    ]
    from pulla.server.directory import directory_routes
    routes.extend(directory_routes(board))
    routes.extend(work_routes(board))
    from pulla.server.connectors import connector_routes
    routes.extend(builder_routes(board))
    routes.extend(connector_routes(board))
    routes.extend(harness.routes())
    from pulla.mcp_server.protocol import routes as mcp_routes
    routes.extend(mcp_routes(board, os.environ if environ is None else environ))

    if static_dir is None:
        dev_dist = Path(__file__).resolve().parents[3] / "web" / "dist"
        pkg_dist = Path(__file__).resolve().parent / "static_dist"
        if dev_dist.is_dir():
            static_dir = dev_dist
        elif pkg_dist.is_dir():
            static_dir = pkg_dist
        else:
            static_dir = None

    if static_dir:

        async def spa(request: Request):
            index = Path(static_dir) / "index.html"
            try:
                html = index.read_text(encoding="utf-8")
            except FileNotFoundError:
                return Response("页面资源正在更新，请稍后刷新。", status_code=503, headers={"Retry-After": "1"})
            return Response(html, media_type="text/html",
                            headers={"Content-Security-Policy":"frame-ancestors 'none'"} if request.url.path.startswith("/me/mcp-card/") else None)

        routes.append(Route("/", spa))
        assets = Path(static_dir) / "assets"
        if assets.is_dir():
            routes.append(Mount("/assets", StaticFiles(directory=assets), name="assets"))
        for prefix in ("login", "chat", "ledger", "me", "admin"):
            routes.append(Route("/"+prefix, spa))
            routes.append(Route("/"+prefix+"/{path:path}", spa))

    from contextlib import asynccontextmanager
    from pulla.server.operations import InstanceLock, RequestMiddleware, health

    async def healthz(request):
        if request.query_params.get("deep") != "1":
            return JSONResponse({"status": "ok"})
        return await readyz(request)

    async def readyz(request):
        deep = request.query_params.get("deep") == "1"
        actor = None
        if deep:
            actor = _admin(request)
        payload, code = await run_in_threadpool(lambda: health(harness, deep=deep, actor=actor))
        return JSONResponse(payload, status_code=code)

    async def tool_metrics(request):
        _admin(request)
        return JSONResponse({"tools": await run_in_threadpool(harness.sessions.store.tool_metrics),
                             "turns": await run_in_threadpool(harness.sessions.store.recent_timings)})

    routes.insert(0, Route("/healthz", healthz))
    routes.insert(0, Route("/readyz", readyz))
    routes.insert(1, Route("/api/operations/tools", tool_metrics))

    @asynccontextmanager
    async def lifespan(app):
        lock = None
        try:
            if manage_runtime:
                lock = InstanceLock(data_dir)
                from pulla.container.docker import manager_for, runtime_mode

                if runtime_mode(environ) == "docker":
                    manager = manager_for(data_dir)
                    manager.revoke_turns()
                    with harness.sessions.store.tx(False) as db:
                        for row in db.execute("SELECT DISTINCT actor FROM chat_session"):
                            manager.touch(row[0])
                    manager._start_reaper()
                else:
                    from pulla.container.local_sandbox import prepare_local_sandbox
                    await run_in_threadpool(prepare_local_sandbox, data_dir)
                harness.sessions.store.recover_running()
                harness.start_scheduler()
            yield
        finally:
            if lock:
                try:
                    await run_in_threadpool(harness._shutdown)
                finally:
                    lock.close()

    from starlette.exceptions import HTTPException as StarletteHTTPException
    from starlette.responses import PlainTextResponse

    async def http_exception_handler(request, exc):
        status_code = getattr(exc, "status_code", 500)
        if status_code == 404:
            path = request.url.path
            # Serve SPA shell on non-API browser routes so vue-router renders its friendly NotFound view.
            if static_dir and request.method in ("GET", "HEAD") and not path.startswith(("/api", "/mcp", "/assets", "/healthz", "/readyz")):
                return await spa(request)
            return PlainTextResponse("Not Found", status_code=404, headers=getattr(exc, "headers", None))
        detail = getattr(exc, "detail", "")
        return PlainTextResponse(str(detail), status_code=status_code, headers=getattr(exc, "headers", None))

    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={StarletteHTTPException: http_exception_handler})
    app.add_middleware(RequestMiddleware)
    config = os.environ if environ is None else environ
    origins = [url.strip() for url in config.get("PULLA_CORS_ORIGINS", "").split(",") if url.strip()]
    if "*" in origins:
        raise ValueError("请为跨域访问配置具体的来源地址")
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True,
                           allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-ID"])
    if os.environ.get("PULLA_ALLOW_INSECURE_HEADER_AUTH") == "1":
        logging.getLogger("pulla.auth").warning("Development header authentication is enabled on an empty instance")
    app.state.access = access
    app.state.templates = templates
    app.state.work = work
    app.state.registry = registry
    app.state.handlers = handlers
    app.state.harness = harness
    return app
