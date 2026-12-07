"""First-run onboarding guide: connect a model and start real enterprise work."""

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route


def routes(harness, templates, actor_for):
    def allowed(request):
        actor = actor_for(request)
        return harness.access.require_super_admin(actor)

    def progress(actor):
        with harness.accounts.tx(False) as db:
            row = db.execute(
                "SELECT dismissed,started FROM onboarding WHERE actor=?", (actor,)
            ).fetchone()
        if not row or row[0]:
            return {"visible": False}
        models = harness.settings.presets.layer_view("enterprise", actor)["presets"]
        model_ok = any((m.get("last_test") or {}).get("ok") for m in models)
        started = bool(row[1])
        return {
            "visible": not (model_ok and started),
            "model_ok": model_ok,
            "started": started,
        }

    def run(actor, data):
        op = data.get("op")
        if op in {"dismiss", "start"}:
            with harness.accounts.tx() as db:
                col = "dismissed" if op == "dismiss" else "started"
                db.execute(f"UPDATE onboarding SET {col}=1 WHERE actor=?", (actor,))
            return progress(actor)
        raise ValueError("不支持的引导操作")

    async def status(request):
        actor = actor_for(request)
        if not harness.access.is_super_admin(actor):
            return JSONResponse({"visible": False})
        return JSONResponse(await run_in_threadpool(progress, actor))

    async def action(request):
        actor = allowed(request)
        return JSONResponse(await run_in_threadpool(run, actor, await request.json()))

    return [
        Route("/api/onboarding/status", status),
        Route("/api/onboarding", action, methods=["POST"]),
    ]
