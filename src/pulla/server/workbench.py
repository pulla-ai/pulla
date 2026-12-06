"""Session-scoped work cards and authenticated workbench endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from pulla.work.errors import Conflict, Missing
from pulla.work.ledger import Ledger, markdown
from pulla.work.store import MAX_ARTIFACT
from pulla.skills.distill import draft_from_order


class Workbench:
    def __init__(self, app, templates):
        self.app = app
        self.sessions = app.sessions
        self.work = app.work
        self.templates = templates
        self.ledger = Ledger(app.work, app.access)

    def preview(self, actor, sid, kind, intent, scope, *, continues=None, continues_kind=None):
        self.sessions.store.get(actor, sid)
        card = self.opening_details(actor, kind, intent, scope, continues=continues, continues_kind=continues_kind)
        card["session_id"] = sid
        self.sessions.store.set_work_card(actor, sid, card)
        return card

    def opening_details(self, actor, kind, intent, scope, *, continues=None, continues_kind=None):
        if not str(intent or "").strip():
            raise ValueError("请填写本单意图")
        scope = dict(scope or {})
        if "ticket_id" in scope:
            scope["ticket_id"] = str(scope["ticket_id"] or "").strip()
        self.app.access.require_template_use(actor, kind)
        pack = self.work.pack(kind)
        for field in pack.opening_fields:
            key = field["name"]
            if key not in scope and "default" in field:
                scope[key] = field["default"]
            if field.get("required") and (scope.get(key) is None or scope[key] == ""):
                raise ValueError("请填写" + field.get("label", field["name"]))
        parent = None
        if continues:
            parent = self.work._lookup_brief(
                actor,
                str(continues).strip(),
                kind=str(continues_kind).strip() if continues_kind else None,
                allow_enterprise=True,
                is_admin=self.app.access.is_admin(actor),
            )
            if not parent:
                raise Missing("找不到要承接的原工单或无权查看")
        preview = self.work.preview_opening(kind, intent, scope)
        route = preview["route_type"]
        if route not in preview["routes"]:
            raise Conflict("当前条件没有适用路线")
        goal = scope.get("goal") or route
        scope.update(route=route, goal=goal)
        steps, _, _ = pack.path(scope)
        card_id = str(uuid4())
        card = {
            **preview,
            "id": card_id,
            "card_id": card_id,
            "type": "opening",
            "scope": {**scope, "goal": goal},
            "goal": goal,
            "steps": steps,
            "note": "这是待确认开单卡 card_id，并非正式工单号；待本人点击确认开单后才会生成正式 order_id。",
            **({"continues": parent} if parent else {}),
        }
        return card

    def open(self, actor, sid, card_id):
        import json

        if not card_id:
            raise ValueError("缺少开单卡标识")
        with self.sessions.store.tx() as db:
            item = db.execute("SELECT * FROM chat_session WHERE actor=? AND id=?", (actor, sid)).fetchone()
            if not item:
                raise Missing("没有这个会话")
            if item["last_open_card"] == card_id and item["work_id"]:
                kind, oid = item["work_kind"], item["work_id"]
            else:
                card = json.loads(item["work_card"] or "{}")
                if card.get("id") != card_id or card.get("type") != "opening":
                    raise Conflict("开单卡已改变，请重新预览")
                kind = card["kind"]
                if self.work.pack(kind).version != card["version"]:
                    raise Conflict("模板已更新，请重新预览")
                self.app.access.require_template_use(actor, kind)
                if list(self.work.pack(kind).path(card["scope"])[0]) != card["steps"]:
                    raise Conflict("路线已更改，请重新预览")
                origin = {"kind": "session", "session_id": sid}
                parent = card.get("continues")
                if isinstance(parent, dict) and parent.get("order_id"):
                    origin["continues"] = parent["order_id"]
                    if parent.get("kind"):
                        origin["continues_kind"] = parent["kind"]
                view = self.work.open(
                    actor,
                    kind,
                    card["intent"],
                    card["scope"],
                    approved_goal=card["goal"],
                    request_id=card_id,
                    expected_version=card["version"],
                    origin=origin,
                )
                oid = view["order_id"]
                db.execute(
                    "UPDATE chat_session SET work_kind=?,work_id=?,work_card=NULL,last_open_card=?,builder_id=NULL "
                    "WHERE actor=? AND id=?",
                    (kind, oid, card_id, actor, sid),
                )
        return self.refresh(actor, kind, oid)

    def delete_order(self, actor, kind, oid):
        receipt = self.work.delete(actor, kind, oid)
        with self.sessions.store.tx() as db:
            db.execute(
                "UPDATE chat_session SET work_id=NULL, work_kind=NULL, work_card=NULL "
                "WHERE actor=? AND work_kind=? AND work_id=?",
                (actor, kind, oid),
            )
        return receipt

    def dialogue(self, actor, kind, oid):
        info = self.ledger.origin_info(actor, kind, oid)
        owner = info["owner"]
        origin = info["origin"]
        saved = info["saved"]
        if saved is not None:
            return saved
        if origin.get("kind") == "session" and origin.get("session_id"):
            try:
                item = self.sessions.store.get(owner, origin["session_id"])
            except Missing:
                raise Missing("原办理会话已删除，且没有归档对话记录") from None
            return {
                "title": str(item.get("title") or "来源对话"),
                "items": self.sessions._sanitize_dialogue(item),
                "archived": False,
            }
        raise Missing("该工单暂无可查阅的来源对话")

    def search_ledger(self, actor, **kwargs):
        result = self.ledger.search(actor, **kwargs)
        session_ids = {
            row["origin_session_id"]
            for row in result["items"]
            if row.get("origin_session_id") and row.get("owner") == actor
        }
        alive: set[str] = set()
        bound_map: dict[tuple[str, str], str] = {}
        with self.sessions.store.tx(False) as db:
            if session_ids:
                placeholders = ",".join("?" for _ in session_ids)
                rows = db.execute(
                    f"SELECT id FROM chat_session WHERE actor=? AND id IN ({placeholders})",
                    [actor, *session_ids],
                ).fetchall()
                alive = {r[0] for r in rows}
            owned_ids = [row["order_id"] for row in result["items"] if row.get("owner") == actor]
            if owned_ids:
                placeholders = ",".join("?" for _ in owned_ids)
                b_rows = db.execute(
                    f"SELECT work_kind, work_id, id FROM chat_session "
                    f"WHERE actor=? AND work_id IN ({placeholders}) ORDER BY updated_at DESC",
                    [actor, *owned_ids],
                ).fetchall()
                for wk, wid, sid in b_rows:
                    bound_map.setdefault((str(wk or ""), str(wid or "")), str(sid))
        for row in result["items"]:
            sid = row.get("origin_session_id")
            if sid and sid in alive:
                row["origin_session_alive"] = True
            else:
                bound_sid = bound_map.get((row["kind"], row["order_id"]))
                if bound_sid:
                    row["origin_session_id"] = bound_sid
                    row["origin_session_alive"] = True
                elif sid:
                    row["origin_session_alive"] = False
        return result

    def related_cases(self, actor: str, kind: str, order_id: str, intent: str = "", limit: int = 3) -> list[dict]:
        picked: list[dict] = []
        seen: set[str] = {str(order_id)}
        queries = [intent.strip(), ""] if (intent or "").strip() else [""]
        for q in queries:
            if len(picked) >= limit:
                break
            try:
                res = self.ledger.search(actor, scope="enterprise", kind=kind, q=q, limit=limit + 3)
            except Exception:
                continue
            for item in res.get("items") or []:
                oid = str(item.get("order_id") or "")
                if not oid or oid in seen:
                    continue
                seen.add(oid)
                picked.append(
                    {
                        "kind": item.get("kind") or kind,
                        "order_id": oid,
                        "title": item.get("title") or kind,
                        "intent": item.get("intent") or "",
                        "owner": item.get("owner") or "",
                        "updated": item.get("updated") or "",
                        "matches": item.get("matches") or [],
                    }
                )
                if len(picked) >= limit:
                    break
        return picked

    def refresh(self, actor, kind, oid):
        view = self.work.advance_captures(actor, kind, oid)
        self.app.skills.store.set_order_completed(kind, oid, view["goal_met"])
        return view

    def distill(self, actor, kind, oid):
        view = self.work.read(actor, kind, oid)
        if not view["goal_met"]:
            raise Conflict("请先亮齐本单")
        events = self.work.history(actor, kind, oid, limit=200)
        with self.work.store(kind).tx(False) as db:
            events += [
                {"action": "rejected", "reason": r[0]}
                for r in db.execute(
                    "SELECT reason FROM work_rejection WHERE work_id=? ORDER BY at DESC LIMIT 80", (oid,)
                )
            ]
        return draft_from_order(view, events, model=self.sessions._model(actor))

    def check_credential_slot(self, actor, slot: str, env: str = "test") -> dict:
        from pulla.work.connector_slots import slot_key

        self.app.access.require_connector_admin(actor)
        name = str(slot or "").strip()
        existing = self.app.secrets.get_json(slot_key(env, name)) or {}
        return {
            "slot": name,
            "environment": env,
            "configured": bool(existing),
            "keys": sorted(existing.keys()),
        }

    def request_credential_card(
        self,
        actor,
        sid,
        *,
        slot: str,
        environment: str = "test",
        keys: list[str] | None = None,
        title: str = "",
        description: str = "",
        force: bool = False,
    ) -> dict:
        status = self.check_credential_slot(actor, slot, environment)
        wanted_keys = [str(k).strip() for k in (keys or ["token"]) if str(k).strip()]
        if not wanted_keys:
            wanted_keys = ["token"]
        missing_keys = [k for k in wanted_keys if k not in status["keys"]]
        if status["configured"] and not missing_keys and not force:
            return {
                **status,
                "card_sent": False,
                "message": f"凭证槽「{slot}」（{environment}）已配置所需字段：{', '.join(status['keys'])}。",
            }
        card = {
            "id": str(uuid4()),
            "type": "credential_slot",
            "slot": status["slot"],
            "environment": environment,
            "keys": wanted_keys,
            "configured_keys": status["keys"],
            "title": (title or f"录入{'测试' if environment == 'test' else '生产'}环境安全凭证：{status['slot']}").strip(),
            "description": (
                description
                or "密钥将直接加密写入本机安全凭证库，不会进入对话记录或发给模型。"
            ).strip(),
            "session_id": sid,
        }
        self.sessions.store.set_work_card(actor, sid, card)
        return {
            **status,
            "card_sent": True,
            "requested_keys": wanted_keys,
            "message": f"已在对话界面弹出安全凭证录入卡（{environment}/{status['slot']}），请等待管理员填写保存后再试跑。",
        }

    def card(self, actor, sid, name, args):
        if name == "ProposeTemplateDesign":
            self.templates.require_designer(actor)
            title = str(args.get("title") or "新建工单模板").strip()[:60] or "新建工单模板"
            brief = str(args.get("brief") or "").strip()[:1000]
            domain = str(args.get("domain") or "general").strip()[:40] or "general"
            card = {
                "id": str(uuid4()),
                "type": "template_design",
                "title": title,
                "brief": brief,
                "domain": domain,
                "domain_label": {"general": "通用", "support": "工单支持", "ops": "运维", "finance": "财务", "hr": "人事",
                                 "ecommerce": "电商", "marketing": "营销", "data": "数据", "customer": "客户"}.get(domain, domain),
                "session_id": sid,
            }
            self.sessions.store.set_work_card(actor, sid, card)
            return {
                "shown": True,
                "card": card,
                "message": "已在对话中展示「前往工单模板设计台」直达卡，请提示设计者直接点击卡片进入设计台（当前需求与已上传材料会自动带入）。",
            }
        if name == "OpenWork":
            return self.preview(
                actor,
                sid,
                args["kind"],
                args.get("intent"),
                args.get("scope") or {},
                continues=args.get("continues"),
                continues_kind=args.get("continues_kind"),
            )
        if name == "ListWorkTemplates":
            return {"templates": self.templates.catalogue(actor)}
        if name == "SearchWorkLedger":
            q = str(args.get("query", "") or "").strip()
            res = self.ledger.search(
                actor, q=q, kind=args.get("kind"), domain=args.get("domain")
            )
            if q:
                try:
                    sess = self.sessions.store.get(actor, sid)
                    if sess.get("work_kind") and sess.get("work_id"):
                        self.work.record_reference(
                            actor,
                            sess["work_kind"],
                            sess["work_id"],
                            "ledger_search",
                            q[:60],
                            f"命中 {len(res.get('items') or [])} 条",
                        )
                except Exception:
                    pass
            if not res.get("items"):
                res["guidance"] = (
                    "台账暂无匹配的已归档案例。可仅保留 1~2 个核心业务词重试一次，或直接基于当前已提供的业务材料办理。"
                )
            return res
        if name == "ReadArchivedWork":
            kind, oid = args["kind"], args["order_id"]
            rev = args.get("revision")
            share = self.ledger.archived(actor, kind, oid, revision=rev)
            try:
                sess = self.sessions.store.get(actor, sid)
                if sess.get("work_kind") and sess.get("work_id"):
                    self.work.record_reference(
                        actor,
                        sess["work_kind"],
                        sess["work_id"],
                        "archived_work",
                        f"{kind}:{oid}",
                        share.get("intent") or share.get("title") or oid,
                    )
            except Exception:
                pass
            if args.get("step"):
                share["steps"] = [s for s in share["steps"] if s["id"] == args["step"]]
            if sha := args.get("copy_sha256"):
                body = self.ledger.artifact(actor, kind, oid, sha, revision=rev)
                workspace = self.sessions.workspace(actor, sid)
                file = next(
                    (f["filename"] for s in share["steps"] for f in s["files"] if f["sha256"] == sha), sha
                )
                share["imported"] = workspace.write("imports/" + sha[:12] + "-" + Path(file).name, body)
            return share
        raise ValueError("未知工单工具")


def work_routes(board):
    app, work = board.app, board.work

    async def catalogue(request):
        actor = app._actor(request)
        items = board.templates.catalogue(actor)
        groups = {}
        for item in items:
            groups.setdefault(item["domain"], []).append(item["kind"])
        return JSONResponse({"templates": items, "groups": groups})

    async def continuation(request):
        actor = app._actor(request)
        body = await request.json()
        sid = body["session_id"]
        board.sessions.store.get(actor, sid)
        parent = work._lookup_brief(actor, body["order_id"], kind=body["kind"], allow_enterprise=True,
                                    is_admin=app.access.is_admin(actor))
        if not parent:
            raise Missing("找不到要承接的原工单或无权查看")
        app.access.require_template_use(actor, parent["kind"])
        work.pack(parent["kind"])
        card = {"type": "opening", "kind": parent["kind"], "scope": {}, "continues": parent,
                "intent": f"承接「{parent.get('subject') or parent['intent']}」继续办理"}
        board.sessions.store.set_work_card(actor, sid, card)
        return JSONResponse(card)

    async def opening(request):
        actor = app._actor(request)
        body = await request.json()
        sid = body.get("session_id")
        if request.url.path.endswith("/options"):
            board.sessions.store.get(actor, sid)
            app.access.require_template_use(actor, body.get("kind"))
            pack = work.pack(body.get("kind"))
            scope = {f["name"]: f["default"] for f in pack.opening_fields if "default" in f}
            scope.update(body.get("scope") or {})
            info = work.preview_opening(pack.kind, "", scope)
            goal = scope.get("goal") or info["route_type"]
            steps, _, _ = pack.path(dict(scope, goal=goal))
            return JSONResponse({**info, "goal": goal, "steps": steps,
                "expected_files": {slot.id: list(slot.expected_files) for slot in pack.slots}})
        if request.url.path.endswith("/preview"):
            return JSONResponse(
                board.preview(
                    actor,
                    sid,
                    body.get("kind"),
                    body.get("intent"),
                    body.get("scope"),
                    continues=body.get("continues"),
                    continues_kind=body.get("continues_kind"),
                )
            )
        if request.url.path.endswith("/cancel"):
            if "revision" in body:
                card = app.sessions.store.get(actor, sid).get("work_card") or {}
                if card.get("type") != "skip" or card.get("revision") != body["revision"]:
                    raise Conflict("跳过提议已过期")
            app.sessions.store.set_work_card(actor, sid, None)
            return JSONResponse({"ok": True})
        return JSONResponse(await run_in_threadpool(board.open, actor, sid, body.get("card_id")))

    async def order(request):
        actor = app._actor(request)
        args = request.path_params
        kind, oid = args["kind"], args["order_id"]
        step = args.get("step")
        op = args.get("op") or request.url.path.rsplit("/", 1)[-1]
        rev_param = request.query_params.get("revision")
        rev = int(rev_param) if rev_param not in (None, "") else None
        if "sha" in args and request.url.path.endswith("/text"):
            offset = int(request.query_params.get("offset", 0))
            limit = int(request.query_params.get("limit", 32000))
            try:
                page = work.read_artifact_text(actor, kind, oid, args["sha"], offset=offset, limit=limit, revision=rev)
            except Missing:
                page = board.ledger.artifact_text(actor, kind, oid, args["sha"], offset=offset, limit=limit, revision=rev)
            return JSONResponse(page)
        if "sha" in args:
            try:
                data = work.get_artifact(actor, kind, oid, args["sha"])
            except Missing:
                data = board.ledger.artifact(actor, kind, oid, args["sha"], revision=rev)
            return Response(
                data,
                media_type="application/octet-stream",
                headers={"Content-Disposition": "attachment", "Cache-Control": "private, no-store"},
            )
        if op == "export":
            try:
                share = work.read(actor, kind, oid, revision=rev)
                events = work.history(actor, kind, oid, limit=100)
            except Missing:
                share = board.ledger.archived(actor, kind, oid, revision=rev, allow_in_progress=True)
                events = board.ledger.history(actor, kind, oid, limit=100)
            return PlainTextResponse(
                markdown(share, events=events),
                media_type="text/markdown; charset=utf-8",
            )
        if op == "dialogue":
            return JSONResponse(board.dialogue(actor, kind, oid))
        if op == "history":
            return JSONResponse(
                {
                    "events": work.history(
                        actor,
                        kind,
                        oid,
                        before=request.query_params.get("before"),
                        step=request.query_params.get("step"),
                        limit=min(100, max(1, int(request.query_params.get("limit", 50)))),
                    )
                }
            )
        if request.method == "DELETE":
            return JSONResponse(await run_in_threadpool(board.delete_order, actor, kind, oid))
        if request.method == "PATCH":
            body = await request.json()
            return JSONResponse(await run_in_threadpool(work.rename, actor, kind, oid, body.get("subject")))
        if request.method == "GET":
            view = work.read(actor, kind, oid, revision=rev)
            if not view.get("historical"):
                view["related_cases"] = board.related_cases(actor, kind, oid, view.get("intent") or "", limit=3)
            return JSONResponse(view)
        if op == "artifacts":
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > MAX_ARTIFACT:
                    raise ValueError("文件超过归档上限")
            return JSONResponse(work.put_artifact(actor, kind, oid, bytes(data)))
        raw_body = await request.body()
        body = json.loads(raw_body) if raw_body and raw_body.strip() else {}
        if op == "confirm":
            work.confirm(actor, kind, oid, body.get("step") or body.get("stage"), body.get("revision"))
        elif op == "deliver":
            deliver_data = dict(body.get("data") or {})
            deliver_data.setdefault("source", "user")
            deliver_data.setdefault("submitted_by", actor)
            work.put(actor, kind, oid, step, data=deliver_data, files=body.get("files"))
        elif op == "skip":
            work.skip(actor, kind, oid, step, body.get("reason"), body.get("revision"))
        elif op == "redo":
            redone = work.redo(actor, kind, oid, step, body.get("reason"))
            board.app.skills.store.set_order_completed(kind, oid, bool(redone.get("goal_met")))
            return JSONResponse(redone)
        elif op in {"close", "restore"}:
            method = {"close": work.close_step, "restore": work.restore_step}[op]
            method(actor, kind, oid, step, body.get("reason"))
        elif op == "capture":
            await run_in_threadpool(work.capture, actor, kind, oid, step, body.get("proposal"))
        elif op == "prepare":
            return JSONResponse(
                await run_in_threadpool(work.prepare_action, actor, kind, oid, step, body.get("proposal"))
            )
        elif op == "submit":
            if isinstance(body.get("proposal"), dict):
                prepared = await run_in_threadpool(
                    work.prepare_action, actor, kind, oid, step, body["proposal"], editing_token=body.get("token") or ""
                )
                token = prepared["token"]
            else:
                token = body.get("token")
            await run_in_threadpool(
                work.submit_action, actor, kind, oid, step, token=token, user_confirmed=True
            )
        elif op == "reconcile":
            await run_in_threadpool(work.reconcile, actor, kind, oid, step, request_id=body.get("request") or body.get("request_id"))
        elif op == "resolve-pending":
            await run_in_threadpool(
                work.resolve_pending,
                actor,
                kind,
                oid,
                step,
                outcome=body.get("outcome") or "",
                note=body.get("note") or "",
                request_id=body.get("request") or body.get("request_id"),
            )
        elif op == "distill-skill":
            return JSONResponse(await run_in_threadpool(board.distill, actor, kind, oid))
        elif op != "capture":
            raise Missing("未知工单操作")
        return JSONResponse(await run_in_threadpool(board.refresh, actor, kind, oid))

    async def ledger(request):
        actor = app._actor(request)
        args = request.query_params
        if request.path_params:
            kind, oid = request.path_params["kind"], request.path_params["order_id"]
            path = request.url.path
            rev_param = args.get("revision")
            rev = int(rev_param) if rev_param not in (None, "") else None
            if path.endswith("/history"):
                return JSONResponse(
                    {
                        "events": board.ledger.history(
                            actor,
                            kind,
                            oid,
                            before=args.get("before"),
                            limit=min(100, max(1, int(args.get("limit", 50)))),
                        )
                    }
                )
            if path.endswith("/dialogue"):
                return JSONResponse(board.dialogue(actor, kind, oid))
            if "sha" in request.path_params and path.endswith("/text"):
                return JSONResponse(
                    board.ledger.artifact_text(
                        actor,
                        kind,
                        oid,
                        request.path_params["sha"],
                        offset=int(args.get("offset", 0)),
                        limit=int(args.get("limit", 32000)),
                        revision=rev,
                    )
                )
            allow_ip = args.get("include_in_progress") in {"1", "true", "yes"}
            share = board.ledger.archived(actor, kind, oid, revision=rev, allow_in_progress=allow_ip)
            if args.get("format") == "md":
                events = board.ledger.history(actor, kind, oid, limit=100)
                return PlainTextResponse(
                    markdown(share, events=events),
                    media_type="text/markdown; charset=utf-8",
                )
            return JSONResponse(share)
        return JSONResponse(
            await run_in_threadpool(
                board.search_ledger, actor,
                **{
                    k: args[k]
                    for k in ("q", "kind", "domain", "scope", "status", "tag", "offset", "limit")
                    if k in args
                },
            )
        )

    root = "/api/work/{kind}/{order_id}"
    routes = [
        Route("/api/work/templates", app._catch(catalogue)),
    ]
    routes.append(Route("/api/work/open/continue", app._catch(continuation), methods=["POST"]))
    for path in ("open/options", "open/preview", "open/cancel", "open"):
        routes.append(Route("/api/work/" + path, app._catch(opening), methods=["POST"]))
    routes.append(Route(root, app._catch(order), methods=["GET", "PATCH", "DELETE"]))
    for suffix in ("/history", "/dialogue", "/export", "/artifacts/{sha}/text", "/artifacts/{sha}"):
        routes.append(Route(root + suffix, app._catch(order)))
    for suffix in (
        "/confirm",
        "/artifacts",
        "/distill-skill",
        "/steps/{step}/{op}",
        "/actions/{step}/{op}",
    ):
        routes.append(Route(root + suffix, app._catch(order), methods=["POST"]))
    return routes + [
        Route("/api/ledger", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/share", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/history", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/dialogue", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/artifacts/{sha}/text", app._catch(ledger)),
    ]
