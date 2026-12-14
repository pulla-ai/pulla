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

    def handoff(self, actor, kind, oid, body):
        share = self.ledger.archived(actor, kind, oid)
        if share["owner"] != actor:
            raise Conflict("仅工单本人可以发起归档交接")
        if body.get("revision") != share["revision"]:
            raise Conflict("工单已更新，请刷新后核对要交接的修订")
        recipient = str(body.get("recipient") or "").strip()
        if not recipient or recipient == actor:
            raise ValueError("请填写其他同事的账号")
        # A notification only links to a revision already visible to its recipient.
        if not self.app.accounts.exists(recipient):
            raise Missing("同事账号不存在或无权查看该归档")
        try:
            self.ledger.archived(recipient, kind, oid, revision=share["revision"])
        except Missing:
            raise Missing("同事账号不存在或无权查看该归档") from None
        sent = self.sessions.store.send_handoff(actor, recipient, kind, oid, share["revision"])
        return {"sent": sent, "revision": share["revision"]}

    def preview(self, actor, sid, kind, intent, scope, *, continues=None, continues_kind=None,
                allow_partial=False, merge_partial=True, turn_id=None, intended_kind=None, expected_card_id=None):
        store = self.sessions.store
        store.require_session(actor, sid)
        requested = self._scope(scope)
        for _ in range(4):
            with store.tx(False) as db:
                row = db.execute("SELECT work_card,intended_template_kind,work_id FROM chat_session WHERE actor=? AND id=?",
                                 (actor, sid)).fetchone()
            if not row:
                raise Missing("没有这个会话")
            prior = json.loads(row["work_card"] or "{}")
            if intended_kind and (row["work_id"] or row["intended_template_kind"] != intended_kind):
                raise Conflict("本次开单已结束或模板已切换")
            if expected_card_id is not None and (prior.get("id") or "") != expected_card_id:
                raise Conflict("开单信息已更新，请核对最新内容")
            chosen = kind or row["intended_template_kind"] or prior.get("kind")
            if intended_kind and intended_kind != chosen:
                raise Conflict("请更新用户已选定的模板")
            values, purpose = requested, intent
            parent_id, parent_kind = continues, continues_kind
            if prior.get("type") == "opening" and prior.get("kind") == chosen:
                parent = prior.get("continues") or {}
                if not continues:
                    parent_id, parent_kind = parent.get("order_id"), parent.get("kind")
                if allow_partial and merge_partial:
                    purpose = str(intent or "").strip() or prior.get("intent")
                    previous = dict(prior.get("draft_scope", prior.get("scope") or {}))
                    if "route" in requested and requested["route"] != previous.get("route"):
                        previous.pop("goal", None)
                    values = {**previous, **requested}
                    if "route" not in requested and previous.get("route") and requested:
                        applicable = self.work.pack(chosen).routes_for(values)
                        if previous["route"] not in {route.id for route in applicable}:
                            values.pop("route", None)
                            if "goal" not in requested:
                                values.pop("goal", None)
            card = self.opening_details(actor, chosen, purpose, values, continues=parent_id, continues_kind=parent_kind,
                                        allow_partial=allow_partial)
            card["session_id"] = sid
            with store.tx() as db:
                if turn_id and not db.execute("SELECT 1 FROM chat_turn WHERE id=? AND actor=? AND session_id=? AND status='running'",
                                              (turn_id, actor, sid)).fetchone():
                    raise Conflict("本轮对话已结束")
                changed = db.execute("""UPDATE chat_session SET work_card=?, intended_template_kind=? WHERE actor=? AND id=?
                                        AND COALESCE(work_card,'')=? AND intended_template_kind=? AND COALESCE(work_id,'')=?""",
                                     (json.dumps(card, ensure_ascii=False), chosen, actor, sid, row["work_card"] or "",
                                      row["intended_template_kind"], row["work_id"] or "")).rowcount
                if not changed:
                    continue
                if turn_id:
                    store.record_event(db, turn_id, "work_card", {"card": card})
            if turn_id:
                store.notify_events(turn_id)
            return card
        raise Conflict("开单草稿正在更新，请稍后重试")

    @staticmethod
    def _scope(raw):
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("开单字段必须是对象")
        values = {k: v.strip() if isinstance(v, str) else v for k, v in (raw or {}).items()}
        return {k: v for k, v in values.items() if v is not None and v != ""}

    def opening_details(self, actor, kind, intent, scope, *, continues=None, continues_kind=None, allow_partial=False):
        if not kind:
            raise ValueError("请选择工单模板")
        self.app.access.require_template_use(actor, kind)
        pack = self.work.pack(kind)
        parent = None
        if continues:
            parent = self.work._lookup_brief(actor, str(continues).strip(), kind=continues_kind or None,
                                             allow_enterprise=True, is_admin=self.app.access.is_admin(actor))
            if not parent:
                raise Missing("找不到要承接的原工单或无权查看")
        return self.opening_card(pack, intent, scope, allow_partial=allow_partial, parent=parent)

    def opening_card(self, pack, intent, scope, *, allow_partial=True, parent=None):
        intent = str(intent or "").strip()
        draft_scope = self._scope(scope)
        scope = {f["name"]: f["default"] for f in pack.opening_fields if "default" in f}
        scope.update(draft_scope)
        missing = [] if intent else [{"name": "intent", "label": "本单意图"}]
        missing.extend({"name": f["name"], "label": f.get("label") or f["name"]} for f in pack.opening_fields
                       if f.get("required") and scope.get(f["name"]) in (None, ""))
        if missing and not allow_partial:
            raise ValueError("请填写" + "、".join(f["label"] for f in missing))
        preview = self.work.preview_pack(pack, intent, scope)
        route = preview["route_type"]
        goal = scope.get("goal") or route
        steps = []
        if route in preview["routes"]:
            scope.update(route=route, goal=goal)
            steps, _, _ = pack.path(scope)
        elif allow_partial and not draft_scope.get("route"):
            missing.append({"name": "route", "label": "适用路线"})
        else:
            raise Conflict("当前条件没有适用路线")
        card_id = str(uuid4())
        return {**preview, "id": card_id, "card_id": card_id, "type": "opening", "scope": scope,
                "draft_scope": draft_scope, "ready": not missing, "missing_fields": missing, "goal": goal,
                "steps": steps, "expected_files": {s.id: list(s.expected_files) for s in pack.slots},
                "note": "card_id 用于确认开单草稿，并非正式工单号。本人确认后才会生成 order_id。",
                **({"continues": parent} if parent else {})}

    def open(self, actor, sid, card_id):
        self.sessions.store.require_session(actor, sid)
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
                if card.get("ready") is False:
                    raise ValueError("开单信息尚未填齐")
                checked = self.opening_details(actor, kind, card.get("intent"), card.get("scope"))
                if checked["steps"] != card["steps"]:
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
                    "UPDATE chat_session SET work_kind=?,work_id=?,work_card=NULL,last_open_card=?,builder_id=NULL,intended_template_kind='' "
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
        if origin.get("kind") == "session" and origin.get("session_id"):
            try:
                item = self.sessions.store.get(owner, origin["session_id"])
            except Missing:
                if saved is not None:
                    return saved
                raise Missing("原办理会话已删除，且没有归档对话记录") from None
            return {
                "title": str(item.get("title") or "来源对话"),
                "items": self.sessions._sanitize_dialogue(item),
                "archived": False,
            }
        if saved is not None:
            return saved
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
                        "outcome": item.get("outcome"),
                        "matches": item.get("matches") or [],
                    }
                )
                if len(picked) >= limit:
                    break
        return picked

    def require_session_work_tree(self, actor, sid, kind, order_id):
        session = self.sessions.store.get(actor, sid)
        if session.get("work_kind") and session.get("work_id"):
            self.work.require_same_work_tree(actor, session["work_kind"], session["work_id"], kind, order_id)

    def focus_session_order(self, actor, sid, kind, order_id, *, popped=None):
        self.require_session_work_tree(actor, sid, kind, order_id)
        view = self.work.read(actor, kind, order_id)
        self.sessions.store.set_work(actor, sid, order_id, kind)
        if popped:
            view["popped_from_sub_order"] = popped
        turn = self.sessions.store.latest_turn(actor, sid)
        if turn and turn["status"] == "running":
            self.sessions.store.append_event(turn["id"], "work_focus", {"work": view, "kind": kind, "order_id": order_id})
        return view

    def refresh(self, actor, kind, oid, *, session_id=None):
        view = self.work.advance_captures(actor, kind, oid)
        self.app.skills.store.set_order_completed(kind, oid, view["goal_met"])
        if view["goal_met"] and view.get("parent_chain"):
            target = None
            for node in reversed(view["parent_chain"]):
                parent = self.work.read(actor, node["kind"], node["order_id"])
                if not any(s["id"] == node["step"] and s["state"] == "done" for s in parent["steps"]):
                    break
                target = {**node, "next": parent["next"]}
                self.app.skills.store.set_order_completed(node["kind"], node["order_id"], parent["goal_met"])
                if not parent["goal_met"]:
                    break
            if target:
                view["parent_lit"] = target
                sessions = [self.sessions.store.get(actor, session_id)] if session_id else []
                if not session_id:
                    with self.sessions.store.tx(False) as db:
                        sessions = [dict(r) for r in db.execute(
                            "SELECT id,work_kind,work_id FROM chat_session WHERE actor=? AND work_kind=? AND work_id=?",
                            (actor, kind, oid))]
                for session in sessions:
                    if (session.get("work_kind"), session.get("work_id")) != (kind, oid):
                        continue
                    popped = {"kind": kind, "order_id": oid, "subject": view["subject"],
                              "parent_subject": target["subject"], "step_label": target["step_label"]}
                    focused = self.focus_session_order(actor, session["id"], target["kind"], target["order_id"], popped=popped)
                    if session_id:
                        return focused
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

    def card(self, actor, sid, name, args, *, turn_id=None, intended_kind=None):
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
            scope = dict(self._scope(args.get("scope")))
            scope.update(self._scope({k: args[k] for k in ("route", "goal") if args.get(k)}))
            card = self.preview(actor, sid, args.get("kind"), args.get("intent"), scope, continues=args.get("continues"),
                                continues_kind=args.get("continues_kind"), allow_partial=True, turn_id=turn_id,
                                intended_kind=intended_kind)
            labels = "、".join(f["label"] for f in card["missing_fields"])
            return {**card, "hint": f"已回填右侧表单，还缺少{labels}。请用一句话询问后继续更新。" if labels else
                    "右侧开单信息已填齐，请引导用户核对并点击「确认开单」。"}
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
            kind, oid = args.get("kind"), args.get("order_id")
            if not all(isinstance(v, str) and v.strip() for v in (kind, oid)):
                raise ValueError("ReadArchivedWork 必须同时提供 kind（模板标识）和 order_id（工单 ID）。请从 SearchWorkLedger 同一条结果复制。")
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

    async def template_preview(request):
        return JSONResponse(work.template_preview(app._actor(request), request.path_params["kind"]))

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
            if sid:
                board.sessions.store.require_session(actor, sid)
            return JSONResponse(board.opening_details(actor, body.get("kind"), body.get("intent"), body.get("scope"),
                allow_partial=True, continues=body.get("continues"), continues_kind=body.get("continues_kind")))
        if request.url.path.endswith(("/preview", "/draft")):
            return JSONResponse(
                board.preview(
                    actor,
                    sid,
                    body.get("kind"),
                    body.get("intent"),
                    body.get("scope"),
                    continues=body.get("continues"),
                    continues_kind=body.get("continues_kind"), expected_card_id=body.get("expected_card_id"),
                    allow_partial=request.url.path.endswith("/draft"), merge_partial=False,
                )
            )
        if request.url.path.endswith("/cancel"):
            if "revision" in body:
                card = app.sessions.store.get(actor, sid).get("work_card") or {}
                if card.get("type") != "skip" or card.get("revision") != body["revision"]:
                    raise Conflict("跳过提议已过期")
            app.sessions.store.set_work_card(actor, sid, None, cancel_opening=True)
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
        if op == "attachable-sub-orders":
            return JSONResponse(await run_in_threadpool(work.list_attachable_sub_orders, actor, kind, oid, step,
                q=request.query_params.get("q", ""), limit=int(request.query_params.get("limit", 20)),
                offset=int(request.query_params.get("offset", 0))))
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
        if body.get("session_id"):
            board.sessions.store.require_session(actor, body["session_id"])
        if op in {"spawn-sub-order", "attach-sub-order"}:
            sid = body.get("session_id")
            if sid:
                board.sessions.store.require_session(actor, sid)
            if op == "spawn-sub-order":
                if sid:
                    await run_in_threadpool(board.require_session_work_tree, actor, sid, kind, oid)
                result = await run_in_threadpool(work.spawn_sub_order, actor, kind, oid, step,
                    intent=body.get("intent"), scope=body.get("scope"), session_id=sid)
                child = result["child"]
                if sid:
                    board.focus_session_order(actor, sid, child["kind"], child["order_id"])
                    result["focus"] = await run_in_threadpool(board.refresh, actor, child["kind"], child["order_id"], session_id=sid)
                return JSONResponse(result)
            result = await run_in_threadpool(work.attach_sub_order, actor, kind, oid, step, body["child_kind"], body["child_order_id"])
            if sid:
                result = await run_in_threadpool(board.refresh, actor, kind, oid, session_id=sid)
            return JSONResponse(result)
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
        return JSONResponse(await run_in_threadpool(board.refresh, actor, kind, oid, session_id=body.get("session_id")))

    async def focus_work(request):
        body = await request.json()
        return JSONResponse(await run_in_threadpool(board.focus_session_order, app._actor(request),
            request.path_params["session_id"], body["kind"], body["order_id"]))

    async def handoff(request):
        return JSONResponse(await run_in_threadpool(
            board.handoff, app._actor(request), request.path_params["kind"],
            request.path_params["order_id"], await request.json(),
        ))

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
        Route("/api/work/templates/{kind}/preview", app._catch(template_preview)),
        Route("/api/sessions/{session_id}/focus-work", app._catch(focus_work), methods=["POST"]),
        Route(root + "/steps/{step}/attachable-sub-orders", app._catch(order)),
    ]
    routes.append(Route("/api/work/open/continue", app._catch(continuation), methods=["POST"]))
    for path in ("open/options", "open/preview", "open/draft", "open/cancel", "open"):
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
        Route("/api/ledger/{kind}/{order_id}/handoff", app._catch(handoff), methods=["POST"]),
        Route("/api/ledger/{kind}/{order_id}/share", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/history", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/dialogue", app._catch(ledger)),
        Route("/api/ledger/{kind}/{order_id}/artifacts/{sha}/text", app._catch(ledger)),
    ]
