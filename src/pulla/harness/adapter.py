"""Map the work-order surface to tools a Claude Agent SDK host can register.

This module does not import `claude_agent_sdk` at the top level. A host that
has the optional extra installed can take `TOOL_SPECS` and wrap each one with
the SDK's tool decorator. Tests and the engine stay free of that dependency.
"""

from __future__ import annotations

from pulla.executor.attention import focus
from pulla.executor.protocol import Delivery, Rejection
from pulla.executor.surface import EngineSurface
from pulla.work.errors import Conflict, Missing

# Tools an executor may call. Core write/verify tools are on the work order, not here.
TOOL_SPECS = {
    "OpenSubOrder": "从当前 sub_order 步骤派生或进入专属子工单；缺开单字段时用 scope 补齐。完成子单后自动返回父工单。",
    "SwitchWorkOrder": "在当前工单的同一棵派生工单树内显式切换焦点，kind 与 order_id 指定目标；不可切换到无关工单。返回 active_order_id 后再交付，切单不会隔离聊天历史。",
    "WorkTemplate": "看这个模块的办理线：每条线有哪些步骤、按什么顺序、每一步要交什么。",
    "OpenWork": "申请开一张工单。由本人在开单卡上确认终点后才真正开出。",
    "ReadWork": "读这张工单现在办到哪一步、还缺什么、下一步可以做什么。可传 revision 读取只读历史快照。上下文压缩后应先读它。",
    "PutWorkSlot": "把文件交到当前待办节点，满足其必交文件声明。可以主动声明 provisional=true 并写 provisional_note 待补说明。data 仅可选填一句 summary，正文与明细必须写在文件里。外部接口不可用或需自行解决/替代时也可直接提交文件推进。",
    "SkipWorkStep": "提议跳过当前可选步骤，填写 step 和 reason，由本人确认。",
    "PrepareWorkAction": "按当前节点的 proposal_schema 提供参数，生成变更预览。按当前会话授权返回待确认预览或外部执行回执，回执未知时只读对账。",
    "RefreshWorkSnapshot": "只读复查已完成的系统读取步骤，step 为原 capture 步骤 ID。用于提出登记建议或交接前核实现状，不替换原件、不改预览。",
    "CaptureWorkSlot": "调用当前节点绑定的外部接口读取数据并归档；如外部接口不可用或超时，可将其作为提示由你自行解决或改用 PutWorkSlot 提交文件。",
    "ConfirmWorkEvidence": "请本人在确认卡上认可当前待确认的内容。",
    "RedoWorkStep": "要求某一步重新办理。回执未知时先对账，下游已有真实写入时不能回退上游。",
    "CloseWorkStep": "对话中仅向本人提议移出这一步及以后步骤，须本人确认。step 是第一个不再办理的步骤。",
    "RestoreWorkStep": "把被移出的步骤接回线上。",
    "ReconcileWorkEffect": "一个对外动作发出后没有回执时，只读查远端实际状态，不会重发。",
    "PutWorkArtifact": "归档原始文件并返回 SHA-256，再用 PutWorkSlot 引用。",
    "ReadWorkFile": "按 sha256 或 step 和 filename 分页读取工单原件，可传 offset、limit、revision。",
    "RestoreWorkFile": "把当前工单中某份留档原件复制到本会话工作区 imports/ 目录（按 sha256，可选 filename、revision）。",
    "ReadWorkHistory": "分页读这张单的历次修改和对外执行回执。",
}


def agent_work_view(view):
    """Keep actionable steps and recent receipts detailed; originals remain in the order."""
    if "steps" not in view:
        return view
    completed = [s["id"] for s in view["steps"] if s["state"] == "done"]
    recent = set(completed[-2:])
    frozen = (view.get("frozen") or {}).get("step")

    def compact(row):
        if "filenames" in row or row["id"] in recent or row["id"] == frozen or row["state"] == "todo" or row.get("waiting_confirm"):
            return row
        from pulla.work.view import evidence_metadata
        item = {k: row[k] for k in ("id", "label", "state")}
        if row.get("kind") == "delivery" and (row.get("evidence") or {}).get("provisional") is True:
            item["provisional_note"] = str(row["evidence"].get("provisional_note") or "")
        if row.get("later_status"):
            item["later_status"] = row["later_status"]
        if row.get("kind") in {"action", "capture"}:
            item.update(evidence_metadata(row))
            item.update(
                {
                    k: row[k]
                    for k in ("kind", "provenance", "is_fallback", "confirmation_mode", "verification", "last_unapplied_action")
                    if row.get(k)
                }
            )
        elif row.get("kind") == "sub_order":
            item.update(kind="sub_order", outcome=(row.get("sub_order") or {}).get("outcome"))
        item["filenames"] = [f["filename"] for f in row.get("files", []) if f.get("filename")]
        if row["state"] == "grey" and row.get("expected_files"):
            item["expected_files"] = row["expected_files"]
        return item

    return {**view, **{key: [compact(row) for row in view[key]]
                      for key in ("steps", "closed_steps", "not_reached_steps") if key in view}}


class HarnessAdapter:
    """Dispatch executor tool calls onto a WorkService, with attention pull-back."""

    def __init__(self, surface: EngineSurface, *, default_kind: str = "issue_triage"):
        self.surface = surface
        self.default_kind = default_kind

    def _kind(self, arguments: dict) -> str:
        return arguments.get("kind") or self.default_kind

    def handle(self, actor: str, name: str, arguments: dict | None = None, *, user_confirmed=False):
        result = self._handle(actor, name, arguments, user_confirmed=user_confirmed)
        if result.get("rejected") and result.get("view"):
            return {**result, "view": agent_work_view(result["view"])}
        return agent_work_view(result) if "order_id" in result else result

    def _handle(self, actor, name, arguments, *, user_confirmed):
        arguments = dict(arguments or {})
        service = self.surface.service
        kind = self._kind(arguments)
        if name == "OpenWork" or (name == "WorkTemplate" and not arguments.get("order_id")):
            service.access.require_template_use(actor, kind)
        if name == "WorkTemplate":
            if arguments.get("order_id"):
                order = service.read(actor,kind,arguments["order_id"])
                return service.registry.get(kind,version=order.get("template_version")).template()
            return service.template(kind)
        if name == "OpenWork":
            scope = dict(arguments.get("scope") or {})
            if "goal" in arguments and "goal" not in scope:
                scope["goal"] = arguments["goal"]
            if not user_confirmed:
                card = service.preview_opening(kind, arguments.get("intent") or "", scope)
                raise _OpeningPreview(card)
            return service.open(
                actor,
                kind,
                arguments["intent"],
                scope,
                approved_goal=arguments.get("approved_goal") or scope.get("goal"),
                request_id=arguments.get("request_id"),
                origin=arguments.get("origin"),
            )
        order_id = arguments.get("order_id")
        if name in {"OpenSubOrder", "SwitchWorkOrder"}:
            if name == "OpenSubOrder":
                view = service.spawn_sub_order(actor, kind, order_id, arguments["step"],
                    intent=arguments.get("intent"), scope=arguments.get("scope"))["child"]
            else:
                view = service.read(actor, kind, order_id)
            return {"active_order_id": view["order_id"], "active_subject": view["subject"],
                    "active_step_ids": [s["id"] for s in view["steps"] if s["state"] == "todo"],
                    **view, "attention": focus(view)}
        if name == "ReadWork":
            view = self.surface.read(actor, order_id, kind=kind, revision=arguments.get("revision"))
            return view | {"attention": focus(view)}
        if name == "PutWorkSlot":
            result = self.surface.submit(
                actor,
                Delivery(
                    order_id=order_id,
                    slot=arguments["slot"],
                    data={**(arguments.get("data") or {}),
                          **({"provisional": True, "provisional_note": arguments.get("provisional_note")}
                             if arguments.get("provisional") is True else {})},
                    files=arguments.get("files") or [],
                    uploads=arguments.get("uploads") or {},
                    kind=kind,
                ),
            )
            if isinstance(result, Rejection):
                return {
                    "rejected": True,
                    "reason": result.reason,
                    "message": result.message,
                    "missing": result.missing,
                    "attention": result.attention,
                    "view": result.view,
                }
            step_row = next((s for s in (result.get("steps") or ()) if s.get("id") == arguments["slot"]), None)
            receipt_files = [
                {k: f[k] for k in ("filename", "size", "sha256") if k in f}
                for f in ((step_row or {}).get("files") or ())
            ]
            recorded_rev = (step_row or {}).get("recorded_revision") or result.get("revision")
            return result | {
                "attention": focus(result),
                "rejected": False,
                "submitted_receipt": {
                    "step": arguments["slot"],
                    "revision": recorded_rev,
                    "recorded_revision": recorded_rev,
                    "provenance": (step_row or {}).get("provenance") or "self_reported",
                    "files": receipt_files,
                },
            }
        if name == "RefreshWorkSnapshot":
            service.access.require_template_use(actor, kind)
            return service.store(kind).refresh_snapshot(actor, order_id, arguments.get("step"))
        if name == "CaptureWorkSlot":
            return service.capture(actor, kind, order_id, arguments["step"], arguments.get("proposal"))
        if name == "PrepareWorkAction":
            return service.prepare_action(actor, kind, order_id, arguments["step"], arguments.get("proposal"))
        if name == "SkipWorkStep":
            view = service.read(actor, kind, order_id)
            if "SkipWorkStep" not in view["actions"] or view["actions"]["SkipWorkStep"]["step"] != arguments["step"]:
                raise Conflict("只能提议跳过当前可选步骤")
            return {"type": "skip", "step": arguments["step"], "reason": arguments.get("reason") or "本次无需补充",
                    "revision": view["revision"], "order_id": order_id, "kind": kind}
        if name == "ConfirmWorkEvidence" and not user_confirmed:
            return {"type": "confirm", "stage": arguments["stage"], "order_id": order_id, "notice": "请本人在步骤卡片核对"}
        if name == "ConfirmWorkEvidence":
            result = self.surface.confirm(
                actor, order_id, arguments["stage"], arguments["revision"], kind=kind
            )
            if isinstance(result, Rejection):
                return {
                    "rejected": True,
                    "reason": result.reason,
                    "message": result.message,
                    "missing": result.missing,
                    "attention": result.attention,
                    "view": result.view,
                }
            return result
        if name == "RedoWorkStep":
            return service.redo(actor, kind, order_id, arguments["step"], arguments.get("reason"))
        if name == "CloseWorkStep":
            return service.close_step(actor, kind, order_id, arguments["step"], arguments.get("reason"))
        if name == "RestoreWorkStep":
            return service.restore_step(actor, kind, order_id, arguments["step"], arguments.get("reason"))
        if name == "ReconcileWorkEffect":
            return service.reconcile(actor, kind, order_id, arguments["stage"])
        if name == "PutWorkArtifact":
            body = arguments["content"]
            if isinstance(body, str):
                body = body.encode()
            return service.put_artifact(actor, kind, order_id, body)
        if name == "ReadWorkFile":
            sha = arguments.get("sha256")
            if not sha:
                view = service.read(actor, kind, order_id, revision=arguments.get("revision"))
                matches = {f["sha256"] for s in (*view["steps"], *view.get("closed_steps", []), *view.get("not_reached_steps", []))
                           if s["id"] == arguments.get("step") for f in s.get("files", [])
                           if f["filename"] == arguments.get("filename")}
                if len(matches) != 1:
                    raise Missing("请提供文件的 SHA-256，或指定含有该文件的步骤与文件名")
                sha = matches.pop()
            return service.read_artifact_text(
                actor,
                kind,
                order_id,
                sha,
                offset=arguments.get("offset", 0),
                limit=arguments.get("limit", 16000),
                revision=arguments.get("revision"),
            )
        if name == "ReadWorkHistory":
            return {"events": service.history(actor, kind, order_id, before=arguments.get("before"))}
        raise Missing("没有这个办理操作")


class _OpeningPreview(Conflict):
    """Not an error in spirit: the host should show this card and wait for a person."""

    def __init__(self, card):
        self.card = card
        super().__init__("请在会话发起开单卡，由本人确认办理步骤")


def after_compaction(adapter: HarnessAdapter, actor: str, order_id: str, *, kind: str | None = None):
    """Re-inject slot state after the model context was compressed."""
    view = adapter.surface.read(actor, order_id, kind=kind)
    return {"attention": focus(view), "view": agent_work_view(view)}
