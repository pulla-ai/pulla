"""HTTP routes for 「我的文件」. Mounted by HarnessApp.routes()."""

from __future__ import annotations

from urllib.parse import quote


def account_file_routes(app) -> list:
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    from pulla.accounts.files import AccountFiles
    from pulla.accounts.files_api import filesystem_routes

    files = AccountFiles(app.data_dir, app.sessions)

    async def _body(request) -> dict:
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                data = await request.json()
            except ValueError:
                return {}
            return data if isinstance(data, dict) else {}
        return {}

    async def overview(request):
        return JSONResponse(files.overview(app._actor(request)))

    async def list_shared(request):
        actor = app._actor(request)
        return JSONResponse({"files": files.list(actor, request.query_params.get("subdir") or "")})

    async def upload_shared(request):
        actor = app._actor(request)
        form = await request.form(max_part_size=32 * 1024 * 1024, max_files=32, max_fields=64)
        upload = form.get("file")
        if upload is None:
            raise ValueError("请选择要放进资料库的文件")
        rel = str(form.get("path") or getattr(upload, "filename", None) or "upload.bin")
        return JSONResponse(files.write(actor, rel, await upload.read()), status_code=201)

    async def mkdir_shared(request):
        payload = await _body(request)
        return JSONResponse(files.mkdir(app._actor(request), payload.get("path") or ""), status_code=201)

    async def import_shared(request):
        payload = await _body(request)
        result = files.import_from_session(
            app._actor(request), payload.get("session_id") or "", payload.get("path") or "", payload.get("dest") or ""
        )
        return JSONResponse(result, status_code=201)

    async def read_shared(request):
        actor = app._actor(request)
        rel = request.path_params["path"]
        if request.query_params.get("download") in {"1", "true", "yes"}:
            data, name = files.download(actor, rel)
            return Response(
                data,
                media_type="application/octet-stream",
                headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(name)},
            )
        return JSONResponse(files.read(actor, rel))

    async def delete_shared(request):
        return JSONResponse(files.delete(app._actor(request), request.path_params["path"]))

    wrap = app._catch
    return [
        *filesystem_routes(app),
        Route("/api/files", wrap(overview), methods=["GET"]),
        Route("/api/files/shared", wrap(list_shared), methods=["GET"]),
        Route("/api/files/shared", wrap(upload_shared), methods=["POST"]),
        Route("/api/files/shared-mkdir", wrap(mkdir_shared), methods=["POST"]),
        Route("/api/files/shared-import", wrap(import_shared), methods=["POST"]),
        Route("/api/files/shared/{path:path}", wrap(read_shared), methods=["GET"]),
        Route("/api/files/shared/{path:path}", wrap(delete_shared), methods=["DELETE"]),
    ]
