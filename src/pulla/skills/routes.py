"""HTTP routes for folder skills, fork, import/export, make-skill and review.

Mounted by HarnessApp.routes(); handlers reuse the app's actor lookup and error
wrapper so Forbidden/Missing/Conflict map to 403/404/409.
"""

from __future__ import annotations

from urllib.parse import quote

from pulla.skills.bundle import MAX_ARCHIVE_BYTES
from pulla.skills.distill import draft_skill


def skill_routes(app) -> list:
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    skills = app.skills

    async def body(request) -> dict:
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                data = await request.json()
            except ValueError:
                return {}
            return data if isinstance(data, dict) else {}
        return {}

    def ok(payload, status=200):
        return JSONResponse(payload, status_code=status)

    def zip_response(data: bytes, filename: str):
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(filename)},
        )

    def flag(value) -> bool:
        return str(value).lower() in {"1", "true", "yes", "on"}

    async def detail(request):
        return ok(skills.detail(app._actor(request), request.path_params["name"]))

    async def read_file(request):
        return ok(skills.read_file(app._actor(request), request.path_params["name"], request.path_params["path"]))

    async def read_enterprise_file(request):
        version = request.query_params.get("version")
        return ok(skills.read_enterprise_file(
            app._actor(request), request.path_params["name"], request.path_params["path"],
            int(version) if version else None,
        ))

    async def put_file(request):
        payload = await body(request)
        return ok(skills.put_file(app._actor(request), request.path_params["name"], request.path_params["path"], payload.get("content") or ""))

    async def delete_file(request):
        return ok(skills.delete_file(app._actor(request), request.path_params["name"], request.path_params["path"]))

    async def fork(request):
        actor = app._actor(request)
        payload = await body(request)
        name = request.path_params["name"]
        if payload.get("target") == "workspace":
            session_id = payload.get("session_id") or ""
            if not session_id:
                raise ValueError("缺少会话")
            workspace = app.sessions.workspace(actor, session_id)
            return ok(skills.fork_to_workspace(actor, name, workspace), 201)
        version = payload.get("version")
        return ok(
            skills.fork(
                actor,
                name,
                version=int(version) if version else None,
                new_name=payload.get("new_name") or "",
                overwrite=bool(payload.get("overwrite")),
            ),
            201,
        )

    async def export(request):
        data, filename = skills.export_zip(app._actor(request), request.path_params["name"])
        return zip_response(data, filename)

    async def export_enterprise(request):
        version = request.query_params.get("version")
        data, filename = skills.export_enterprise_zip(app._actor(request), request.path_params["name"], int(version) if version else None)
        return zip_response(data, filename)

    async def import_zip(request):
        actor = app._actor(request)
        length = int(request.headers.get("content-length") or 0)
        if length > MAX_ARCHIVE_BYTES + 64 * 1024:
            raise ValueError("ZIP 超过大小上限")
        form = await request.form(max_part_size=32 * 1024 * 1024, max_files=32, max_fields=64)
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise ValueError("请选择 ZIP 文件")
        data = await upload.read(MAX_ARCHIVE_BYTES + 1)
        result = await run_in_threadpool(
            skills.import_zip,
            actor,
            data,
            name=str(form.get("name") or ""),
            filename=getattr(upload, "filename", "") or "",
            overwrite=flag(form.get("overwrite")),
        )
        return ok(result, 201)

    async def import_git(request):
        actor = app._actor(request)
        payload = await body(request)
        result = await run_in_threadpool(
            skills.import_git,
            actor,
            payload.get("url") or "",
            ref=payload.get("ref") or "",
            subdir=payload.get("subdir") or "",
            name=payload.get("name") or "",
            overwrite=bool(payload.get("overwrite")),
        )
        return ok(result, 201)

    async def make_skill(request):
        actor = app._actor(request)
        payload = await body(request)
        item = app.sessions.store.get(actor, request.path_params["session_id"])
        model = None
        try:
            model = app.sessions._model()  # noqa: SLF001 - same model the session uses
        except Exception:
            model = None
        draft = await run_in_threadpool(
            draft_skill,
            item.get("messages") or [],
            model=model,
            title=payload.get("title") or "",
            hint=payload.get("hint") or "",
            name=payload.get("name") or "",
        )
        draft["session_id"] = item["id"]
        return ok(draft)

    async def submit(request):
        payload = await body(request)
        return ok(
            skills.submit(app._actor(request), request.path_params["name"], note=payload.get("note") or "", target_name=payload.get("target_name") or ""),
            201,
        )

    async def my_submissions(request):
        return ok({"submissions": skills.my_submissions(app._actor(request))})

    async def submission(request):
        return ok(skills.submission_detail(app._actor(request), request.path_params["sid"]))

    async def withdraw(request):
        return ok(skills.withdraw(app._actor(request), request.path_params["sid"]))

    async def review_queue(request):
        return ok({"submissions": skills.review_queue(app._actor(request), request.query_params.get("status") or None)})

    async def approve(request):
        payload = await body(request)
        return ok(skills.approve(app._actor(request), request.path_params["sid"], note=payload.get("note") or ""))

    async def reject(request):
        payload = await body(request)
        return ok(skills.reject(app._actor(request), request.path_params["sid"], note=payload.get("note") or ""))

    async def usage(request):
        actor = app._actor(request)
        scope = request.query_params.get("scope") or "mine"
        return ok({"items": skills.usage_stats(actor, scope=scope), "scope": scope})

    w = app._catch  # noqa: SLF001
    return [
        Route("/api/skills/usage", w(usage), methods=["GET"]),
        Route("/api/skills/import", w(import_zip), methods=["POST"]),
        Route("/api/skills/import-git", w(import_git), methods=["POST"]),
        Route("/api/skills/{name}/detail", w(detail), methods=["GET"]),
        Route("/api/skills/{name}/export", w(export), methods=["GET"]),
        Route("/api/skills/{name}/fork", w(fork), methods=["POST"]),
        Route("/api/skills/{name}/submit", w(submit), methods=["POST"]),
        Route("/api/skills/{name}/files/{path:path}", w(read_file), methods=["GET"]),
        Route("/api/skills/{name}/files/{path:path}", w(put_file), methods=["PUT"]),
        Route("/api/skills/{name}/files/{path:path}", w(delete_file), methods=["DELETE"]),
        Route("/api/skill-submissions", w(my_submissions), methods=["GET"]),
        Route("/api/skill-submissions/{sid}", w(submission), methods=["GET"]),
        Route("/api/skill-submissions/{sid}/withdraw", w(withdraw), methods=["POST"]),
        Route("/api/enterprise/skill-submissions", w(review_queue), methods=["GET"]),
        Route("/api/enterprise/skill-submissions/{sid}/approve", w(approve), methods=["POST"]),
        Route("/api/enterprise/skill-submissions/{sid}/reject", w(reject), methods=["POST"]),
        Route("/api/enterprise/skills/{name}/export", w(export_enterprise), methods=["GET"]),
        Route("/api/enterprise/skills/{name}/files/{path:path}", w(read_enterprise_file), methods=["GET"]),
        Route("/api/sessions/{session_id}/make-skill", w(make_skill), methods=["POST"]),
    ]
