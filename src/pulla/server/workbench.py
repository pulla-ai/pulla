"""Session-scoped work cards and authenticated workbench endpoints."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from pathlib import Path
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from pulla.tabular import table_options
from pulla.persist import postgres_enabled
from pulla.work.outcome import skill_completion
from pulla.work.errors import Conflict, Missing
from pulla.work.ledger import Ledger, markdown
from pulla.server import work_actions, work_imports
from pulla.work.store import MAX_ARTIFACT, WEBHOOK_MAX_BODY_BYTES, read_source
from pulla.work.view import agent_page, ledger_brief, needs_prior_materials, read_sources, template_brief
from pulla.skills.distill import draft_from_order


class ActiveOrderConflict(Conflict):
    """Opening a separate order needs explicit intent."""


def _allows_related_order(card, kind, oid, parent_kind):
    parent = card.get("continues") or {}
    return bool(oid and card.get("type") == "opening" and card.get("kind") == kind
                and card.get("allow_new_from_active") is True and parent.get("order_id") == oid
                and parent_kind in (None, parent.get("kind")))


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
        recipient = self.handoff_recipient(actor, kind, oid, share, str(body.get("recipient") or "").strip())
        sent = self.sessions.store.send_handoff(actor, recipient, kind, oid, share["revision"])
        return {"sent": sent, "revision": share["revision"]}

    def handoff_recipient(self, actor, kind, oid, share, recipient):
        if share["owner"] != actor:
            raise Conflict("仅工单本人可以发起归档交接")
        if not recipient or recipient == actor:
            raise ValueError("请填写其他同事的账号")
        # A notification only links to a revision already visible to its recipient.
        if not self.app.accounts.exists(recipient):
            raise Missing("同事账号不存在或无权查看该归档")
        try:
            self.ledger.archived(recipient, kind, oid, revision=share["revision"])
        except Missing:
            raise Missing("同事账号不存在或无权查看该归档") from None
        return recipient

    @staticmethod
    def _inbox(db, actor, sid, *, lock=True):
        row = db.execute("SELECT * FROM chat_session WHERE actor=? AND id=?" +
                         (" FOR UPDATE" if lock and postgres_enabled() else ""), (actor, sid)).fetchone()
        if not row:
            raise Missing("没有这个会话")
        card = json.loads(row["work_card"] or "{}")
        queue = json.loads(row["work_queue"] or "[]")
        if not queue and card.get("type") == "opening" and card.get("id"):
            queue.append(card)
        return row, card, queue

    def _save_inbox(self, db, actor, sid, queue, card):
        self.sessions.store.save_card(db, actor, sid, card, queue=queue)

    def _queue_stages(self, actor, queue):
        bindings = [(c.get("kind"), c.get("order_id")) for c in queue if c.get("order_id")]
        return self.work.queue_stages(actor, bindings) if actor and bindings else {}

    def queue_summary(self, queue, *, actor=None, stages=None):
        if stages is None:
            stages = self._queue_stages(actor, queue)
        items = []
        for c in queue:
            entry = {
                k: c[k]
                for k in ("id", "kind", "title", "intent", "ready", "order_id", "missing_fields", "workspace_files")
                if k in c
            }
            if c.get("order_id"):
                key = (c.get("kind"), c.get("order_id"))
                entry["stage"] = stages.get(key, "unknown")
            else:
                entry["stage"] = "queued" if c.get("ready") else "incomplete"
            items.append(entry)
        return items

    def preview(self, actor, sid, kind, intent, scope, *, continues=None, continues_kind=None,
                allow_partial=False, merge_partial=True, turn_id=None, intended_kind=None, expected_card_id=None,
                workspace_files=None, allow_new_from_active=False):
        store = self.sessions.store
        store.require_session(actor, sid)
        values = self._scope(scope)
        with store.tx(False) as db:
            row, current, queue = self._inbox(db, actor, sid, lock=False)
            if intended_kind and not row["work_id"] and row["intended_template_kind"] != intended_kind:
                raise Conflict("本次开单已结束或模板已切换")
            chosen = kind or intended_kind or current.get("kind") or row["intended_template_kind"]
            if intended_kind and intended_kind != chosen:
                raise Conflict("请更新用户已选定的模板")
            if expected_card_id == "" and current.get("type") == "opening" and current.get("id"):
                raise Conflict("开单信息已更新，请核对最新内容")
            # A field-only reply to the sole incomplete form is unambiguous.
            # New business intents never borrow the previous row's fields.
            if (expected_card_id is None and len(queue) == 1 and current.get("type") == "opening"
                    and current.get("kind") == chosen and not current.get("ready")
                    and ((not kind and not intent) or (not current.get("session_id") and not current.get("intent")))):
                expected_card_id = current["id"]
            if (not current.get("id") and current.get("type") == "opening"
                    and current.get("kind") == chosen and not expected_card_id):
                parent = current.get("continues") or {}
                if not continues:
                    continues, continues_kind = parent.get("order_id"), parent.get("kind")
                if _allows_related_order(current, chosen, continues, continues_kind):
                    allow_new_from_active = True
            if expected_card_id:
                prior = next((c for c in queue if c["id"] == expected_card_id and not c.get("order_id")), None)
                if not prior or prior["kind"] != chosen:
                    raise Conflict("开单信息已更新，请核对最新内容")
                parent = prior.get("continues") or {}
                if not continues:
                    continues, continues_kind = parent.get("order_id"), parent.get("kind")
                if _allows_related_order(prior, chosen, continues, continues_kind):
                    allow_new_from_active = True
                if allow_partial and merge_partial:
                    intent = str(intent or "").strip() or prior.get("intent")
                    previous = dict(prior.get("draft_scope", prior.get("scope") or {}))
                    if "route" in values and values["route"] != previous.get("route"):
                        previous.pop("goal", None)
                    requested = values
                    values = {**previous, **requested}
                    if "route" not in requested and previous.get("route") and requested:
                        if previous["route"] not in {r.id for r in self.work.pack(chosen).routes_for(values)}:
                            values.pop("route", None)
                            if "goal" not in requested:
                                values.pop("goal", None)
        card = self.opening_details(actor, chosen, intent, values, continues=continues,
                                    continues_kind=continues_kind, allow_partial=allow_partial,
                                    allow_new_from_active=allow_new_from_active)
        if expected_card_id:
            # A new confirmation ID invalidates old clicks, not the user's unsent draft.
            card["draft_id"] = prior.get("draft_id", prior["id"])
            if workspace_files is None:
                workspace_files = prior.get("workspace_files")
        if workspace_files is not None:
            if not isinstance(workspace_files, list) or not all(isinstance(f, str) for f in workspace_files):
                raise ValueError("关联材料请用本会话的文件路径列表")
            workspace = self.sessions.workspace(actor, sid)
            paths = []
            for rel in dict.fromkeys(workspace_files):
                path = workspace.resolve(rel)
                if workspace.in_shared(path) or not path.is_file() or Path(rel).is_absolute() or ".." in Path(rel).parts:
                    raise ValueError(f"请核对本笔材料，需使用本会话内已有的文件相对路径：{rel}")
                paths.append(path.relative_to(workspace.root).as_posix())
            card["workspace_files"] = paths
        card["session_id"] = sid
        prior_stages = self._queue_stages(actor, queue)
        with store.tx() as db:
            latest, current, queue = self._inbox(db, actor, sid)
            if (latest["work_id"] != row["work_id"] or
                    (intended_kind and latest["intended_template_kind"] != intended_kind) or
                    (expected_card_id and prior not in queue) or
                    (expected_card_id == "" and current.get("type") == "opening" and current.get("id"))):
                raise Conflict("开单信息已更新，请核对最新内容")
            if turn_id and not db.execute("SELECT 1 FROM chat_turn WHERE id=? AND actor=? AND session_id=? AND status='running'",
                                          (turn_id, actor, sid)).fetchone():
                raise Conflict("本轮对话已结束")
            if expected_card_id:
                queue[queue.index(prior)] = card
            else:
                queue.append(card)
            # Keep the first pending form visible while the assistant prepares the rest.
            shown = next((c for c in queue if c["id"] == current.get("id") and not c.get("order_id")), card)
            self._save_inbox(db, actor, sid, queue, shown)
            summary = self.queue_summary(queue, stages=prior_stages)
            if turn_id:
                store.record_event(db, turn_id, "work_card", {"card": shown, "queue": summary})
        if turn_id:
            store.notify_events(turn_id)
        return {**card, "queue": summary, "selected_card_id": shown["id"]}

    def suggestion_status(self, actor, session):
        return work_actions.suggestion_status(self, actor, session)

    def select_opening(self, actor, sid, card_id, *, cancel=False):
        with self.sessions.store.tx() as db:
            _, current, queue = self._inbox(db, actor, sid)
            target = next((c for c in queue if c["id"] == card_id), None)
            if not target:
                raise Conflict("开单卡已改变，请刷新")
            if not cancel:
                self._check_idle(db, sid)
            if target.get("order_id"):
                if cancel:
                    raise Conflict("工单已开办")
                self.work.read(actor, target["kind"], target["order_id"])
                db.execute("UPDATE chat_session SET sdk_session_id=NULL,work_kind=?,work_id=?,last_open_card=? WHERE id=? AND actor=?",
                           (target["kind"], target["order_id"], card_id, sid, actor))
                target = None
            elif cancel:
                index = queue.index(target)
                queue.pop(index)
                target = (current if current.get("id") != card_id else
                          next((c for c in queue[index:] + queue[:index] if not c.get("order_id")), None))
            self._save_inbox(db, actor, sid, queue, target)
        return {"ok": True, "queue": self.queue_summary(queue, actor=actor)}

    @staticmethod
    def _check_idle(db, sid):
        if db.execute("SELECT 1 FROM chat_turn WHERE session_id=? AND status='running'", (sid,)).fetchone():
            raise Conflict("助手仍在处理当前任务，请等待结束后再切换工单")

    @staticmethod
    def _scope(raw):
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("开单字段必须是对象")
        values = {k: v.strip() if isinstance(v, str) else v for k, v in (raw or {}).items()}
        return {k: v for k, v in values.items() if v is not None and v != ""}

    def opening_details(self, actor, kind, intent, scope, *, continues=None, continues_kind=None,
                        allow_partial=False, allow_new_from_active=False):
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
            if parent.get("owner") == actor and parent.get("status") != "goal_met" and not allow_new_from_active:
                step_label = "待办理"
                try:
                    view = self.work.read(actor, parent["kind"], parent["order_id"])
                    frozen_step = (view.get("frozen") or {}).get("step")
                    active_step = next(
                        (s for s in view.get("steps") or [] if s.get("id") == frozen_step or s.get("state") == "todo"),
                        None,
                    )
                    if active_step and active_step.get("label"):
                        step_label = str(active_step["label"])
                except Exception:
                    pass
                subject = parent.get("subject") or parent.get("intent") or parent["order_id"]
                raise ActiveOrderConflict(
                    f"原单「{subject}」仍在办理中，当前步骤为「{step_label}」。请点击「回到原单」继续办理。"
                )
        card = self.opening_card(pack, intent, scope, allow_partial=allow_partial, parent=parent)
        if allow_new_from_active and parent:
            card["allow_new_from_active"] = True
        return card

    def query_source(self, actor, kind, step, *, scope=None, handler=None, proposal=None):
        """Read through a published binding without creating an order or an inbox card."""
        self.app.access.require_template_use(actor, kind)
        pack = self.work.pack(kind)
        opening = self.opening_card(pack, "只读查询", scope, allow_partial=False)
        if not opening["steps"] or opening["steps"][0] != step:
            raise Conflict("只能直接查询所选路线的首步读取能力，后续步骤请按模板办理")
        name, reader = pack.resolve_capture(step, handler)
        if reader is None or needs_prior_materials(reader):
            raise Conflict("此步骤没有可独立查询的读取能力")
        doc = {"owner": actor, "kind": kind, "scope": opening["scope"], "slots": {}, "receipts": {}}
        if proposal and not hasattr(reader, "resolve_inputs"):
            raise Conflict("此读取能力只接受 scope 参数")
        return {**read_source(pack, doc, step, reader, proposal), "kind": kind, "template_version": pack.version,
                "route": opening["scope"]["route"], "step": step, "handler": name}

    def opening_card(self, pack, intent, scope, *, allow_partial=True, parent=None):
        intent = str(intent or "").strip()
        draft_scope = self._scope(scope)
        scope = {f["name"]: f["default"] for f in pack.opening_fields if "default" in f}
        scope.update(draft_scope)
        for field in pack.opening_fields:
            name = field["name"]
            value = scope.get(name)
            if field.get("type") in ("switch", "bool", "boolean") and isinstance(value, str):
                if value.strip().lower() in ("true", "false"):
                    scope[name] = value.strip().lower() == "true"
                    if name in draft_scope:
                        draft_scope[name] = scope[name]
        missing = [] if intent else [{"name": "intent", "label": "本单意图"}]
        missing.extend({"name": f["name"], "label": f.get("label") or f["name"]} for f in pack.opening_fields
                       if f.get("required") and scope.get(f["name"]) in (None, ""))
        if missing and not allow_partial:
            raise ValueError("请填写" + "、".join(f["label"] for f in missing))
        preview = self.work.preview_pack(pack, intent, scope)
        route = preview["route_type"]
        goal = scope.get("goal") or route
        steps = []
        confirm, actions = set(), set()
        if route in preview["routes"]:
            scope.update(route=route, goal=goal)
            steps, confirm, actions = pack.path(scope)
        elif allow_partial:
            preview["route_type"] = goal = None
            missing.append({"name": "route", "label": "适用路线", "options": list(preview["routes"])})
        elif not draft_scope.get("route") and preview["routes"]:
            raise Conflict("请选择办理路线 scope.route（可选：" + "、".join(preview["routes"]) + "）")
        else:
            raise Conflict("当前条件没有适用路线")
        from pulla.templates.forge import readiness_summary
        from pulla.work.sealed_runner import SealedHandler
        issues = []
        for step in steps:
            handlers = pack.capture_handlers(step) | pack.action_handlers(step)
            for name, handler in handlers.items():
                if not isinstance(handler, SealedHandler) or handler.environment != "prod":
                    continue
                try:
                    handler.check_environment()
                except ValueError as exc:
                    reference = handler.spec.get("connector_tool") or name
                    code = "prod_address" if "地址" in str(exc) else "prod_credential"
                    issues.append({"handler": name, "system": reference.split(".")[0], "code": code, "reference": reference})
        card_id = str(uuid4())
        return {**preview, "runtime_readiness": readiness_summary(issues), "id": card_id, "card_id": card_id, "type": "opening", "scope": scope,
                "draft_scope": draft_scope, "ready": not missing, "missing_fields": missing, "goal": goal,
                "steps": steps, "expected_files": {s.id: list(s.expected_files) for s in pack.slots},
                "optional_steps": [sid for sid in steps if pack.slot(sid).optional],
                "confirm_steps": sorted(confirm), "action_steps": sorted(actions),
                "note": "card_id 用于确认开单草稿，并非正式工单号。正式发起后才会生成 order_id。",
                **({"continues": parent} if parent else {})}

    def open(self, actor, sid, card_id, *, relay=None, model_note="", skip_idle_check=False):
        self.sessions.store.require_session(actor, sid)
        if not card_id:
            raise ValueError("缺少开单卡标识")
        with self.sessions.store.tx() as db:
            item, _, queue = self._inbox(db, actor, sid)
            card = next((c for c in queue if c["id"] == card_id), None)
            created = False
            if card and card.get("order_id"):
                kind, oid = card["kind"], card["order_id"]
            elif item["last_open_card"] == card_id and item["work_id"]:
                kind, oid = item["work_kind"], item["work_id"]
            else:
                if not card or card.get("type") != "opening":
                    raise Conflict("开单卡已改变，请重新预览")
                if not skip_idle_check:
                    self._check_idle(db, sid)
                kind = card["kind"]
                if self.work.pack(kind).version != card["version"]:
                    raise Conflict("模板已更新，请重新预览")
                self.app.access.require_template_use(actor, kind)
                if card.get("ready") is False:
                    raise ValueError("开单信息尚未填齐")
                checked = self.opening_details(
                    actor,
                    kind,
                    card.get("intent"),
                    card.get("scope"),
                    continues=(card.get("continues") or {}).get("order_id") if isinstance(card.get("continues"), dict) else None,
                    continues_kind=(card.get("continues") or {}).get("kind") if isinstance(card.get("continues"), dict) else None,
                    allow_new_from_active=bool(card.get("allow_new_from_active")),
                )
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
                created = True
                queue[queue.index(card)] = {**{k: card[k] for k in ("id", "intent", "title", "kind")},
                                            "order_id": oid, "workspace_files": card.get("workspace_files") or []}
                self._save_inbox(db, actor, sid, queue, None)
                db.execute(
                    "UPDATE chat_session SET sdk_session_id=NULL,work_kind=?,work_id=?,work_card=NULL,last_open_card=?,builder_id=NULL,intended_template_kind='' "
                    "WHERE actor=? AND id=?",
                    (kind, oid, card_id, actor, sid),
                )
        result = self.refresh(actor, kind, oid)
        if created and not result.get("goal_met") and relay:
            result["relay_id"] = self.sessions.store.prepare_relay(
                actor, sid, result, "open", relay, model_note=model_note
            )
        return result

    def delete_order(self, actor, kind, oid):
        receipt = self.work.delete(actor, kind, oid)
        with self.sessions.store.tx() as db:
            rows = db.execute("SELECT id FROM chat_session WHERE actor=? AND work_queue LIKE ?",
                              (actor, "%" + oid + "%")).fetchall()
            for row in rows:
                sid = row["id"]
                _, current, queue = self._inbox(db, actor, sid)
                keep = [c for c in queue if (c.get("kind"), c.get("order_id")) != (kind, oid)]
                if len(keep) != len(queue):
                    self._save_inbox(db, actor, sid, keep, current or next((c for c in keep if not c.get("order_id")), None))
            db.execute("DELETE FROM work_relay WHERE actor=? AND kind=? AND order_id=?", (actor, kind, oid))
            db.execute(
                "UPDATE chat_session SET sdk_session_id=NULL, work_id=NULL, work_kind=NULL, last_open_card=NULL "
                "WHERE actor=? AND work_kind=? AND work_id=?",
                (actor, kind, oid),
            )
        return receipt

    def dialogue(self, actor, kind, oid, *, process=False, ledger=None):
        info = (ledger or self.ledger).origin_info(actor, kind, oid)
        owner, origin, saved = info["owner"], info["origin"], info["saved"]
        if origin.get("kind") == "session" and origin.get("session_id"):
            try:
                item = self.sessions.store.get(owner, origin["session_id"])
            except Missing:
                if saved is None:
                    raise Missing("原办理会话已删除，且没有归档对话记录") from None
            else:
                saved = {
                    "title": str(item.get("title") or "来源对话"),
                    "items": self.sessions._sanitize_dialogue(item, order_id=oid if process else None),
                    "archived": False,
                }
        if saved is None:
            raise Missing("该工单暂无可查阅的来源对话")
        if process:
            return {**saved, "items": [m for m in saved["items"] if not m.get("work_id") or m["work_id"] == oid]}
        if saved["archived"]:
            saved["items"] = [{k: v for k, v in m.items() if k != "work_id"}
                              for m in saved["items"] if m.get("role") != "tool"]
        return saved

    def _followups(self, actor, kind, oid, ledger):
        info = ledger.origin_info(actor, kind, oid)
        cutoff, origin = info["archived_at"], info["origin"]
        if not cutoff or origin.get("kind") != "session":
            return []
        # A delete can fail after taking a snapshot. Prefer the live dialogue until deletion completes.
        with self.sessions.store.tx(False) as db:
            rows = [dict(r) for r in db.execute(
                """SELECT m.seq,m.role,m.created_at,json_extract(body,'$.work_id') AS work_id,
                          COALESCE(NULLIF(json_extract(body,'$.text'),''),json_extract(body,'$.content')) AS text
                   FROM chat_message m WHERE m.session_id=(SELECT id FROM chat_session WHERE actor=? AND id=?)
                   AND m.created_at>? AND m.role IN ('user','assistant')
                   AND COALESCE(json_extract(body,'$.source'),'') <> 'work_relay'
                   AND COALESCE(json_extract(body,'$.work_relay_id'),'') = ''
                   ORDER BY m.seq""", (info["owner"], origin.get("session_id"), cutoff))]
        if not rows and info["saved"] is not None:
            rows = info["saved"]["items"]
        updates = []
        for msg in rows:
            if msg.get("relay") or msg.get("work_id") != oid or msg["role"] not in {"user", "assistant"} or (msg.get("created_at") or "") <= cutoff:
                continue
            # The agent can finish its delivery reply after the tool has archived the files.
            if not updates and msg["role"] != "user":
                continue
            if text := str(msg.get("text") or "").strip():
                updates.append({**msg, "text": text})
        return updates

    def with_updates(self, actor, view, *, ledger=None):
        if view.get("goal_met") and not view.get("historical"):
            items = self._followups(actor, view["kind"], view["order_id"], ledger or self.ledger)
            if items:
                view["post_archive_updates"] = {"message_count": len(items), "latest_at": items[-1]["created_at"],
                                                "view": "updates"}
        return view

    def process_page(self, actor, kind, oid, *, offset=0, limit=20, step=None, ledger=None, updates=False):
        from pulla.work.process import process_page

        ledger = ledger or self.ledger
        share = ledger.archived(actor, kind, oid)
        if updates:
            rows = self._followups(actor, kind, oid, ledger)
            return process_page({**share, "steps": [], "closed_steps": []}, {"items": rows, "archived": True},
                                [], offset=int(offset), limit=int(limit)) | {"view": "updates", "dialogue": "followup"}
        try:
            dialogue = self.dialogue(actor, kind, oid, process=True, ledger=ledger)
        except Missing:
            dialogue = None
        events = ledger.history(actor, kind, oid, before=share["revision"] + 1, limit=share["revision"] + 1)
        return process_page(share, dialogue, events, offset=int(offset), limit=int(limit), step=step)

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

    def require_session_work_tree(self, actor, sid, kind, order_id):
        session = self.sessions.store.work_context(actor, sid)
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
        view = self.work.read(actor, kind, oid)
        self.app.skills.store.set_order_completed(kind, oid, skill_completion(view))
        if view["goal_met"] and view.get("parent_chain"):
            target = None
            for node in reversed(view["parent_chain"]):
                parent = self.work.read(actor, node["kind"], node["order_id"])
                if not any(s["id"] == node["step"] and s["state"] == "done" for s in parent["steps"]):
                    break
                target = {**node, "next": parent["next"]}
                self.app.skills.store.set_order_completed(node["kind"], node["order_id"], skill_completion(parent))
                if not parent["goal_met"]:
                    break
            if target:
                view["parent_lit"] = target
                sessions = [self.sessions.store.work_context(actor, session_id)] if session_id else []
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
        self.sessions.store.credential_card(actor, sid, add=card)
        return {
            **status,
            "card_sent": True,
            "requested_keys": wanted_keys,
            "message": f"已在对话界面弹出安全凭证录入卡（{environment}/{status['slot']}），请等待管理员填写保存后再试跑。",
        }

    def card(self, actor, sid, name, args, *, turn_id=None, intended_kind=None, auto_open=None):
        if name == "ListAvailableActions":
            return work_actions.available(self, actor, sid)
        if name == "ProposeWorkAction":
            return work_actions.propose(self, actor, sid, args, auto_execute=auto_open)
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
            try:
                card = self.preview(actor, sid, args.get("kind"), args.get("intent"), scope, continues=args.get("continues"),
                                    continues_kind=args.get("continues_kind"), allow_partial=True, turn_id=turn_id,
                                    intended_kind=intended_kind, expected_card_id=args.get("card_id"),
                                    workspace_files=args.get("workspace_files"),
                                    allow_new_from_active=args.get("allow_new_from_active") is True)
            except ActiveOrderConflict as exc:
                raise Conflict(f"{exc}仅当用户明确要求另开关联单时，才传 allow_new_from_active=true。") from None
            labels = "、".join(f["label"] for f in card["missing_fields"])
            if auto_open and card.get("ready"):
                with auto_open() as authorized:
                    can_auto = bool(authorized)
                if can_auto:
                    opened = self.open(actor, sid, card["id"], skip_idle_check=True)
                    if turn_id:
                        with self.sessions.store.tx() as db:
                            self.sessions.store.record_event(db, turn_id, "work", {"work": opened})
                        self.sessions.store.notify_events(turn_id)
                    return {
                        **opened,
                        "auto_opened": True,
                        "hint": "全自动模式已开单并绑定到本会话。",
                    }
            count = sum(not c.get("order_id") for c in card["queue"])
            return {**card, "hint": f"当前共 {count} 张待开办草稿。"
                    + (f"本笔还缺少{labels}，补充时传本笔 card_id。" if labels else
                       "本笔待本人确认开单，尚未交付。不同笔请分别从清单选择。")}
        if name == "QueryWorkSource":
            return self.query_source(actor, **args)
        if name == "ListWorkTemplates":
            kind = args.get("kind")
            offset = max(0, int(args.get("offset", 0)))
            limit = min(50, max(1, int(args.get("limit", 20))))
            page = self.templates.catalogue_page(actor, query=str(args.get("query") or ""), kind=kind,
                                                 offset=offset, limit=limit)
            agent_page(page, args, offset, limit)
            if not page["detail"]:
                page["templates"] = [template_brief(item) for item in page["templates"]]
                return page
            for item in page["templates"]:
                # The catalogue's display route is not a recommendation for this turn.
                item.pop("lamps", None)
                item.pop("default_route_label", None)
                preview = self.work.template_preview(actor, item["kind"])
                item.update(routes=preview["routes"], descriptions=preview["descriptions"],
                            read_sources=read_sources(self.work.pack(item["kind"])))
            return page
        if name == "SearchWorkLedger":
            q = str(args.get("query", "") or "").strip()
            offset = max(0, int(args.get("offset", 0)))
            mine = args.get("scope") == "mine"
            limit = min(100, max(1, int(args.get("limit", 15 if mine else 30))))
            if mine:
                result = self.search_ledger(actor, scope="mine", q=q, kind=args.get("kind"), domain=args.get("domain"),
                                            status="active", limit=limit, offset=offset)
                summaries = []
                for row in result["items"]:
                    entry = {k: row[k] for k in ("kind", "order_id", "title", "subject", "status", "revision", "next")}
                    for key in ("result_summary", "external_attempt_count", "external_adopted_count",
                                "external_receipt_count", "external_unadopted_count", "updated_at"):
                        if key in row:
                            entry[key] = row[key]
                    lamp = next((s for s in row["lamps"] if s["state"] in {"todo", "pending"}), {})
                    entry["step"] = lamp.get("label")
                    entry["waiting_confirm"] = lamp.get("waiting_confirm", False)
                    entry["url"] = (f"/chat/{row['origin_session_id']}?workOrder={row['order_id']}&workKind={row['kind']}"
                                    if row.get("origin_session_alive") else
                                    f"/ledger?tab=mine&kind={row['kind']}&order={row['order_id']}&in_progress=1")
                    summaries.append(entry)
                published = turn_id and self.sessions.store.publish_work_links(actor, sid, turn_id, summaries)
                if not summaries:
                    guidance = "本页没有匹配的本人在办工单，请核对关键词或页码。"
                elif published:
                    guidance = "已显示站内「回到原单」按钮，请说明业务标题和当前缺项，由用户点击继续。"
                else:
                    guidance = "请说明业务标题和当前缺项，引导用户从本人在办清单继续。"
                if args.get("detail"):
                    summaries = [{**row, **entry} for row, entry in zip(result["items"], summaries)]
                agent_page(result, args, offset, limit, auto_expand=False)
                return {**result, "items": summaries, "scope": "mine",
                        "guidance": guidance + "不要自行拼接网址，续办原单请勿调用 ReadArchivedWork 或 OpenWork。"}
            res = self.ledger.search(
                actor, q=q, kind=args.get("kind"), domain=args.get("domain"), status=args.get("status", ""),
                offset=offset, limit=limit,
            )
            agent_page(res, args, offset, limit)
            if not res["detail"]:
                res["items"] = [ledger_brief(row) for row in res["items"]]
            if q:
                try:
                    sess = self.sessions.store.work_context(actor, sid)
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
                res["guidance"] = "本页没有匹配的成果流。"
            return res
        if name == "ReadArchivedWork":
            return work_imports.read_one(self, actor, sid, args)
        if name == "ImportArchivedFiles":
            return work_imports.import_batch(self, actor, sid, args.get("orders"), turn_id)
        if name == "RequestCredentialSlot":
            slot = str(args.get("slot") or args.get("slot_id") or "").strip()
            if not slot:
                raise ValueError("请指定凭证槽 slot")
            env = str(args.get("environment") or "test")
            if env not in ("test", "prod"):
                env = "test"
            keys = [str(k).strip() for k in (args.get("keys") or ["token"]) if str(k).strip()] or ["token"]
            return self.request_credential_card(
                actor, sid, slot=slot, environment=env, keys=keys,
                title=str(args.get("title") or ""), description=str(args.get("description") or ""),
                force=args.get("force") is True,
            )
        if name == "CheckCredentialSlot":
            slot = str(args.get("slot") or args.get("slot_id") or "").strip()
            if not slot:
                raise ValueError("请指定凭证槽 slot")
            env = str(args.get("environment") or "test")
            return self.check_credential_slot(actor, slot, env if env in ("test", "prod") else "test")
        raise ValueError("未知工单工具")


def work_routes(board):
    app, work = board.app, board.work

    async def relay_response(actor, sid, result):
        # A recorded operation survives navigation, disconnect and assistant failure.
        if result.get("relay_id"):
            try:
                started = await run_in_threadpool(app.sessions.start_relay, actor, sid, result["relay_id"])
                result["relay_turn_id"] = started["turn_id"]
            except Exception:
                logging.getLogger(__name__).exception("Continuation pending for order %s", result["order_id"])
                result["relay_pending"] = True
        return JSONResponse(result)

    async def catalogue(request):
        actor = app._actor(request)
        query = request.query_params
        recent = await run_in_threadpool(app.sessions.store.recent_work_kinds, actor) if query.get("recent") == "1" else ()
        page = await run_in_threadpool(
            board.templates.catalogue_page, actor, kind=query.get("kind"), query=query.get("q", ""), preferred=recent,
            offset=max(0, int(query.get("offset", 0))), summary=query.get("summary") == "1",
            limit=min(100, max(1, int(query["limit"]))) if "limit" in query else None,
        )
        groups = {}
        for item in page["templates"]:
            groups.setdefault(item["domain"], []).append(item["kind"])
        return JSONResponse({**page, "groups": groups})

    async def template_preview(request):
        return JSONResponse(work.template_preview(app._actor(request), request.path_params["kind"]))

    async def continuation(request):
        actor = app._actor(request)
        body = await request.json()
        sid = body["session_id"]
        board.sessions.store.require_session(actor, sid)
        parent = work._lookup_brief(actor, body["order_id"], kind=body["kind"], allow_enterprise=True,
                                    is_admin=app.access.is_admin(actor))
        if not parent:
            raise Missing("找不到要承接的原工单或无权查看")
        app.access.require_template_use(actor, parent["kind"])
        work.pack(parent["kind"])
        # The continuation screen is an unsubmitted prefill, not a numbered
        # draft. It only joins the queue on the first explicit preview.
        card = {"type": "opening", "kind": parent["kind"], "scope": {}, "continues": parent,
                "allow_new_from_active": True,
                "intent": f"承接「{parent.get('subject') or parent['intent']}」继续办理"}
        board.sessions.store.set_work_card(actor, sid, card)
        return JSONResponse(card)

    async def opening(request):
        actor = app._actor(request)
        body = await request.json()
        sid = body.get("session_id")
        if request.url.path.endswith("/options"):
            allowed = body.get("allow_new_from_active") is True
            if sid:
                current = board.sessions.store.work_context(actor, sid).get("work_card") or {}
                allowed = allowed or _allows_related_order(
                    current, body.get("kind"), body.get("continues"), body.get("continues_kind"))
            return JSONResponse(board.opening_details(actor, body.get("kind"), body.get("intent"), body.get("scope"),
                allow_partial=True, continues=body.get("continues"), continues_kind=body.get("continues_kind"),
                allow_new_from_active=allowed))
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
                    allow_new_from_active=body.get("allow_new_from_active") is True,
                )
            )
        if request.url.path.endswith("/select"):
            return JSONResponse(board.select_opening(actor, sid, body.get("card_id")))
        if request.url.path.endswith("/cancel"):
            card = app.sessions.store.work_context(actor, sid).get("work_card") or {}
            if card.get("type") == "credential_slot":
                app.sessions.store.credential_card(actor, sid, dismiss=body.get("card_id") or card["id"])
                return JSONResponse({"ok": True})
            if "revision" not in body and (body.get("card_id") or (card.get("type") == "opening" and card.get("id"))):
                return JSONResponse(board.select_opening(actor, sid, body.get("card_id") or card["id"], cancel=True))
            if "revision" in body:
                card = app.sessions.store.work_context(actor, sid).get("work_card") or {}
                if card.get("type") != "skip" or card.get("revision") != body["revision"]:
                    raise Conflict("跳过提议已过期")
            app.sessions.store.set_work_card(actor, sid, None, cancel_opening=True)
            return JSONResponse({"ok": True})
        result = await run_in_threadpool(
            board.open, actor, sid, body.get("card_id"),
            relay=body.get("relay"), model_note=body.get("model_note", ""),
        )
        return await relay_response(actor, sid, result)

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
            table = table_options(request.query_params)
            try:
                page = await run_in_threadpool(work.read_artifact_text, actor, kind, oid, args["sha"], offset=offset, limit=limit, revision=rev, **table)
            except Missing:
                page = await run_in_threadpool(board.ledger.artifact_text, actor, kind, oid, args["sha"], offset=offset, limit=limit, revision=rev, **table)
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
            return JSONResponse(await run_in_threadpool(work.rename, actor, kind, oid, body.get("subject"),
                                                        revision=body.get("revision")))
        if request.method == "GET":
            view = await run_in_threadpool(work.read, actor, kind, oid, revision=rev)
            return JSONResponse(await run_in_threadpool(board.with_updates, actor, view))
        if op == "artifacts":
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > MAX_ARTIFACT:
                    raise ValueError("文件超过归档上限")
            return JSONResponse(await run_in_threadpool(work.put_artifact, actor, kind, oid, bytes(data)))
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
        accepted = {}
        if op == "confirm":
            await run_in_threadpool(work.confirm, actor, kind, oid, body.get("step") or body.get("stage"), body.get("revision"))
        elif op == "deliver":
            deliver_data = dict(body.get("data") or {})
            deliver_data.setdefault("source", "user")
            deliver_data.setdefault("submitted_by", actor)
            accepted = await run_in_threadpool(
                work.put, actor, kind, oid, step, data=deliver_data, files=body.get("files"),
                revision=body.get("revision"), create_only=body.get("revision") is None,
                confirm_stale_receipt=body.get("confirm_stale_receipt") is True, stale_receipt_note=body.get("stale_receipt_note", ""),
                receipt_ids=body.get("receipt_ids"), confirm_modified_receipt=body.get("confirm_modified_receipt") is True,
                modification_note=body.get("modification_note", ""), keep_open=body.get("keep_open") is True,
            )
        elif op == "skip":
            await run_in_threadpool(
                work.skip,
                actor,
                kind,
                oid,
                step,
                body.get("reason"),
                body.get("revision"),
                allow_required=body.get("allow_required") is True,
            )
        elif op == "redo":
            redone = await run_in_threadpool(work.redo, actor, kind, oid, step, body.get("reason"), revision=body.get("revision"))
            await run_in_threadpool(board.app.skills.store.set_order_completed, kind, oid, skill_completion(redone))
            if body.get("relay"):
                redone["relay_id"] = app.sessions.store.prepare_relay(
                    actor, body.get("session_id"), redone, op, body["relay"],
                    model_note=body.get("model_note", ""),
                )
            return await relay_response(actor, body.get("session_id"), redone)
        elif op in {"close", "restore"}:
            method = {"close": work.close_step, "restore": work.restore_step}[op]
            await run_in_threadpool(method, actor, kind, oid, step, body.get("reason"), revision=body.get("revision"))
        elif op == "capture":
            accepted = await run_in_threadpool(
                work.capture, actor, kind, oid, step, body.get("proposal"), reads=body.get("reads"),
                revision=body.get("revision"), handler_name=body.get("handler"),
                keep_open=body.get("keep_open"),
            )
        elif op == "prepare":
            return JSONResponse(
                await run_in_threadpool(
                    work.prepare_action, actor, kind, oid, step, body.get("proposal"),
                    revision=body.get("revision"), handler_name=body.get("handler"),
                    keep_open=body.get("keep_open"), allow_repeat=bool(body.get("allow_repeat")),
                )
            )
        elif op == "submit":
            if isinstance(body.get("proposal"), dict):
                prepared = await run_in_threadpool(
                    work.prepare_action, actor, kind, oid, step, body["proposal"],
                    editing_token=body.get("token") or "", revision=body.get("revision"),
                    handler_name=body.get("handler"), keep_open=body.get("keep_open"),
                    allow_repeat=bool(body.get("allow_repeat")),
                )
                token = prepared["token"]
            else:
                token = body.get("token")
            submitted = await run_in_threadpool(
                work.submit_action, actor, kind, oid, step, token=token, user_confirmed=True,
                keep_open=body.get("keep_open"), auto_step=bool(body.get("auto_step")),
                session_id=body.get("session_id"),
            )
            accepted = submitted
            if not submitted.get("receipt"):
                body.pop("relay", None)
        elif op == "revoke_auto":
            await run_in_threadpool(work.revoke_step_auto, actor, kind, oid, step)
        elif op == "complete":
            await run_in_threadpool(
                work.complete_step, actor, kind, oid, step,
                summary=body.get("summary"), revision=body.get("revision"), receipt_ids=body.get("receipt_ids"),
                confirm_stale_receipt=body.get("confirm_stale_receipt") is True, stale_receipt_note=body.get("stale_receipt_note", ""),
                files=body.get("files"), confirm_modified_receipt=body.get("confirm_modified_receipt") is True,
                modification_note=body.get("modification_note", ""),
            )
        elif op == "reconcile":
            accepted = await run_in_threadpool(work.reconcile, actor, kind, oid, step, request_id=body.get("request") or body.get("request_id"))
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
                revision=body.get("revision"),
            )
        elif op == "distill-skill":
            return JSONResponse(await run_in_threadpool(board.distill, actor, kind, oid))
        elif op != "capture":
            raise Missing("未知工单操作")
        # Recording a reply leaves the current step and focus unchanged.
        if op == "capture":
            result = await run_in_threadpool(work.read, actor, kind, oid)
        else:
            result = await run_in_threadpool(board.refresh, actor, kind, oid, session_id=body.get("session_id"))
        result.update({k: accepted[k] for k in ("receipt", "read_results", "submission_status", "submitted_receipt") if k in accepted})
        model_notes = []
        if body.get("model_note"):
            model_notes.append(str(body["model_note"]).strip())
        if result.get("receipt") and body.get("relay"):
            model_notes.append("receipt_id=" + result["receipt"]["receipt_id"])
        if result.get("read_results") and body.get("relay"):
            refs = [r["handler"] + " → " + r.get("receipt_id", "未取得回执") for r in result["read_results"]]
            model_notes.append("本次查询 " + "、".join(refs))
        if not result.get("goal_met") and body.get("relay"):
            result["relay_id"] = app.sessions.store.prepare_relay(
                actor, body.get("session_id"), result, op, body["relay"],
                model_note="\n".join(n for n in model_notes if n),
            )
        return await relay_response(actor, body.get("session_id"), result)

    async def focus_work(request):
        body = await request.json()
        return JSONResponse(await run_in_threadpool(board.focus_session_order, app._actor(request),
            request.path_params["session_id"], body["kind"], body["order_id"]))

    async def suggestion(request):
        return JSONResponse(await run_in_threadpool(work_actions.resolve, board, app._actor(request),
                                                    request.path_params["session_id"], await request.json()))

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
                if args.get("view") in {"process", "updates"}:
                    return JSONResponse(board.process_page(actor, kind, oid, updates=args["view"] == "updates", offset=args.get("offset", 0),
                                                           limit=args.get("limit", 20), step=args.get("step")))
                return JSONResponse(board.dialogue(actor, kind, oid))
            if "sha" in request.path_params and path.endswith("/text"):
                return JSONResponse(
                    await run_in_threadpool(
                        board.ledger.artifact_text, actor,
                        kind,
                        oid,
                        request.path_params["sha"],
                        offset=int(args.get("offset", 0)),
                        limit=int(args.get("limit", 32000)),
                        revision=rev,
                        **table_options(args),
                    )
                )
            allow_ip = args.get("include_in_progress") in {"1", "true", "yes"}
            share = await run_in_threadpool(board.ledger.archived, actor, kind, oid, revision=rev, allow_in_progress=allow_ip)
            if args.get("format") == "md":
                events = board.ledger.history(actor, kind, oid, limit=100)
                return PlainTextResponse(
                    markdown(share, events=events),
                    media_type="text/markdown; charset=utf-8",
                )
            return JSONResponse(await run_in_threadpool(board.with_updates, actor, share))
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

    async def webhook_work_receipt(request):
        dispatch_id = str(request.path_params.get("dispatch_id") or "").strip()
        auth = str(request.headers.get("authorization") or "").strip()
        token = ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token:
            token = str(request.query_params.get("token") or "").strip()
        if not token:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        found = await run_in_threadpool(work.find_async_dispatch, dispatch_id)
        provided_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expected_hash = str(found[1].get("callback_token_hash") or "") if found else ""
        if not found or not expected_hash or not hmac.compare_digest(provided_hash, expected_hash) or found[1].get("closed_at"):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        kind, row = found
        cl = str(request.headers.get("content-length") or "").strip()
        if cl.isdecimal() and int(cl) > WEBHOOK_MAX_BODY_BYTES:
            return JSONResponse({"error": "payload too large"}, status_code=413)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > WEBHOOK_MAX_BODY_BYTES:
                return JSONResponse({"error": "payload too large"}, status_code=413)
        content_type = str(request.headers.get("content-type") or "application/json")
        now_dt = app.clock() if callable(getattr(app, "clock", None)) else None
        outcome = await run_in_threadpool(
            lambda: work.ingest_async_webhook(
                dispatch_id,
                bytes(raw),
                content_type,
                kind=kind,
                row=row,
                now_dt=now_dt,
            )
        )
        if not outcome.get("active"):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if outcome.get("recorded"):
            try:
                await run_in_threadpool(app._deliver_receipt, outcome)
            except Exception:
                logging.getLogger("pulla.work.async").exception(
                    "async receipt webhook delivery failed dispatch_id=%s", dispatch_id
                )
            return JSONResponse({"ok": True, "recorded": True})
        return JSONResponse({"ok": True, "recorded": False})

    root = "/api/work/{kind}/{order_id}"
    routes = [
        Route("/api/webhooks/work/{dispatch_id}", webhook_work_receipt, methods=["POST"]),
        Route("/api/work/templates", app._catch(catalogue)),
        Route("/api/work/templates/{kind}/preview", app._catch(template_preview)),
        Route("/api/sessions/{session_id}/work-suggestion", app._catch(suggestion), methods=["POST"]),
        Route("/api/sessions/{session_id}/focus-work", app._catch(focus_work), methods=["POST"]),
        Route(root + "/steps/{step}/attachable-sub-orders", app._catch(order)),
    ]
    routes.append(Route("/api/work/open/continue", app._catch(continuation), methods=["POST"]))
    for path in ("open/options", "open/preview", "open/draft", "open/cancel", "open/select", "open"):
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
