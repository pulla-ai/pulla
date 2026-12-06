"""First-run guide. All sample content is rendered from local source files."""

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from pulla.packs.onboarding import (
    EXPENSE,
    FILES,
    RELEASE,
    SAMPLES,
    TITLES,
    install_templates,
)
from pulla.work.errors import Conflict


def routes(harness, templates, actor_for):
    work = harness.work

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
        orders = {}
        for kind in TITLES:
            if kind in work.registry:
                matches = [
                    r
                    for r in work.store(kind).list_documents(actor)
                    if r.get("origin", {}).get("kind") == "onboarding"
                ]
                if matches:
                    orders[kind] = work.read(actor, kind, matches[0]["order_id"])
        demos_ok = len(orders) == 2 and all(v["goal_met"] for v in orders.values())
        return {
            "visible": not (model_ok and demos_ok and row[1]),
            "model_ok": model_ok,
            "demos_ok": demos_ok,
            "started": bool(row[1]),
            "orders": orders,
            "sources": [
                {"name": f.name, "text": f.read_text()}
                for f in sorted(SAMPLES.glob("*.md"))
            ],
        }

    def run(actor, data):
        op = data.get("op")
        if op in {"dismiss", "start"}:
            with harness.accounts.tx() as db:
                col = "dismissed" if op == "dismiss" else "started"
                db.execute(f"UPDATE onboarding SET {col}=1 WHERE actor=?", (actor,))
            return progress(actor)
        state = progress(actor)
        if not state.get("visible"):
            raise Conflict("首启引导已结束")
        if op == "import":
            install_templates(templates)
            for kind, title in TITLES.items():
                work.open(
                    actor,
                    kind,
                    title,
                    {"route": "standard", "goal": "standard"},
                    approved_goal="standard",
                    request_id="onboarding-v1",
                    origin={"kind": "onboarding"},
                )
        else:
            kind = data.get("kind")
            order = state["orders"].get(kind)
            if not order:
                raise ValueError("请先导入示范单")
            oid = order["order_id"]
            if data.get("revision") != order["revision"]:
                raise Conflict("工单已更新，请重新打开")
            if kind == RELEASE and op == "deliver":
                step = data.get("step")
                content = str(data.get("text") or "").strip()
                if step not in FILES or not content or len(content) > 32000:
                    raise ValueError("请填写交付文件的内容")
                work.put(
                    actor, kind, oid, step, uploads={FILES[step]: content.encode()}
                )
            elif kind == EXPENSE and op == "budget":
                work.capture(actor, kind, oid, "balance")
            elif kind == EXPENSE and op == "prepare":
                prepared = work.prepare_action(actor, kind, oid, "book", {})
                return {**progress(actor), "confirm_token": prepared["token"]}
            elif kind == EXPENSE and op == "confirm":
                work.submit_action(
                    actor,
                    kind,
                    oid,
                    "book",
                    token=data.get("token"),
                    user_confirmed=True,
                )
            else:
                raise ValueError("未知演练操作")
        return progress(actor)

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
