"""Map the work-order surface to tools a Claude Agent SDK host can register.

This module does not import `claude_agent_sdk` at the top level. A host that
has the optional extra installed can take `TOOL_SPECS` and wrap each one with
the SDK's tool decorator. Tests and the engine stay free of that dependency.
"""

from __future__ import annotations

from pulla.tabular import table_options
from pulla.execution import ToolFailure
from pulla.executor.attention import focus
from pulla.executor.protocol import Delivery, Rejection
from pulla.executor.surface import EngineSurface
from pulla.work.errors import Conflict, Missing
from pulla.work.view import agent_receipts

# Tools an executor may call. Core write/verify tools are on the work order, not here.
TOOL_SPECS = {
    "OpenSubOrder": "从当前 sub_order 步骤派生或进入专属子工单；缺开单字段时用 scope 补齐。子单完工自动点亮父单。",
    "SwitchWorkOrder": "仅在当前工单的派生工单树内切换焦点，切单后按返回的 active_order_id 交付；切单不隔离聊天历史。",
    "WorkTemplate": "查看本模板的路线、步骤顺序与每步必交原件。",
    "OpenWork": "申请开一张工单，须本人在开单卡确认终点后才正式开出。",
    "ReadWork": "读取当前工单进度、缺项与可执行动作；传 revision 可读历史只读快照。压缩后先调此工具。",
    "PutWorkSlot": "用 receipt_ids 原样采纳本步回执，也可用 workspace_files 交文件。已有回执时改交其他内容会提醒，确需修改再传 confirm_modified_receipt=true 和 modification_note。修改已交原件先 ReadWork 核对并传 revision。submitted_receipt 仅证收件。可标 provisional=true + provisional_note；data.summary 写给业务同事看的 1 句业务结论（≤60–80 字，严禁堆入 UUID/rcpt_*/SHA-256/调试字段）。",
    "SkipWorkStep": "提议跳过当前步骤（填 step、reason），须本人确认；非可选步骤必须写明理由，且任何模式下均须本人显式确认。",
    "PrepareWorkAction": "按 proposal_schema 生成外部写入预览，多能力用 handler。按当前授权返回预览或原始 receipt。亲自核实内容再采纳。冻结时只能只读对账。",
    "RefreshWorkSnapshot": "只读复查已完成的 capture 步骤（不替换原件、不改预览），多能力节点可传 handler 指定。",
    "CaptureWorkSlot": "读取本步外部数据。单次查询用 handler，独立来源用 reads 并行。按 read_results 核对哪些来源有回执，阅读原文后判断业务含义。用 receipt_ids 采纳所选原件。",
    "CompleteWorkStep": "传本步有效原始回执的 receipt_ids 一次采纳并结步。已经采纳并保持开放的步骤可省略 receipt_ids。summary 为写给业务同事一眼看懂的 1 句业务结论（≤60–80 字，不写 UUID/rcpt_*/SHA-256/调试字段）。补充文件可与原件一并交付。同名替换、沿用历史回执均需明确确认。",
    "ConfirmWorkEvidence": "请本人在右侧确认卡认可当前待确认内容。",
    "RedoWorkStep": "要求某一步重做。回执未知时先对账；下游已有真实外部写入时不能回退上游。",
    "CloseWorkStep": "仅向本人提议从指定 step 起移出后续步骤，须本人点击确认。",
    "RestoreWorkStep": "把已移出的步骤接回办理线。",
    "ReconcileWorkEffect": "按 request_id 只读核对外部写入，同一步多笔请求时指定编号，绝不重发。",
    "PutWorkArtifact": "归档原始文件并返回 SHA-256（会话内文件优先直接传 PutWorkSlot.workspace_files）。",
    "ReadWorkFile": "按 sha256 或 step+filename 分页读取工单原件（支持 offset、limit、revision）。",
    "RestoreWorkFile": "将本单留档原件复制到会话工作区 imports/ 目录（按 sha256）。",
    "ReadWorkHistory": "分页读取本单历次修订与外部执行回执。",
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
                    for k in ("kind", "provenance", "is_fallback", "confirmation_mode", "verification", "last_unapplied_action",
                              "receipt_modified", "modification_note", "original_receipt_ids", "receipt_ids", "summary",
                              "stale_receipt_adopted", "stale_receipt_ids", "stale_receipt_note")
                    if row.get(k)
                }
            )
        elif row.get("kind") == "sub_order":
            item.update(kind="sub_order", outcome=(row.get("sub_order") or {}).get("outcome"))
        item["filenames"] = [f["filename"] for f in row.get("files", []) if f.get("filename")]
        if row["state"] == "grey" and row.get("expected_files"):
            item["expected_files"] = row["expected_files"]
        return item

    return agent_receipts({**view, **{key: [compact(row) for row in view[key]]
                      for key in ("steps", "closed_steps", "not_reached_steps") if key in view}})


class HarnessAdapter:
    """Dispatch executor tool calls onto a WorkService, with attention pull-back."""

    def __init__(self, surface: EngineSurface, *, default_kind: str = "issue_triage", authorize_dispatch=None):
        self.authorize_dispatch = authorize_dispatch
        self.surface = surface
        self.default_kind = default_kind

    def _kind(self, arguments: dict) -> str:
        return arguments.get("kind") or self.default_kind

    def handle(self, actor: str, name: str, arguments: dict | None = None, *, user_confirmed=False):
        try:
            result = self._handle(actor, name, arguments, user_confirmed=user_confirmed)
        except ValueError as exc:
            if name not in {"CompleteWorkStep", "PutWorkSlot"}:
                raise
            detail = getattr(exc, "detail", {})
            return ToolFailure({"rejected": True, "code": detail.get("reason", "conflict"),
                                "message": str(exc), **detail})
        if result.get("rejected") and result.get("view"):
            return ToolFailure({**result, "view": agent_work_view(result["view"])})
        return agent_work_view(result) if "order_id" in result else result

    @staticmethod
    def step_delivery(args):
        """Use the same file validation and confirmation for both delivery tools."""
        return "PutWorkSlot", {**args, "slot": args["step"], "data": {"summary": args.get("summary")}, "keep_open": False}

    def _handle(self, actor, name, arguments, *, user_confirmed):
        arguments = dict(arguments or {})
        if name == "CompleteWorkStep" and (arguments.get("files") or arguments.get("uploads")):
            name, arguments = self.step_delivery(arguments)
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
                    confirm_stale_receipt=arguments.get("confirm_stale_receipt") is True,
                    stale_receipt_note=arguments.get("stale_receipt_note", ""),
                    receipt_ids=arguments.get("receipt_ids"), keep_open=arguments.get("keep_open") is True,
                    confirm_modified_receipt=arguments.get("confirm_modified_receipt") is True,
                    modification_note=arguments.get("modification_note", ""),
                    uploads=arguments.get("uploads") or {},
                    kind=kind,
                    revision=arguments.get("revision"),
                ),
            )
            if isinstance(result, Rejection):
                return {
                    "rejected": True,
                    "reason": result.reason, "code": result.reason,
                    "message": result.message,
                    "missing": result.missing,
                    "attention": result.attention,
                    "view": result.view,
                }
            return result | {"attention": focus(result), "rejected": False}
        if name == "RefreshWorkSnapshot":
            service.access.require_template_use(actor, kind)
            return service.store(kind).refresh_snapshot(actor, order_id, arguments.get("step"), handler_name=arguments.get("handler"))
        if name == "CaptureWorkSlot":
            return service.capture(
                actor,
                kind,
                order_id,
                arguments["step"],
                arguments.get("proposal"),
                reads=arguments.get("reads"), revision=arguments.get("revision"),
                handler_name=arguments.get("handler"),
                keep_open=arguments.get("keep_open"),
            )
        if name == "PrepareWorkAction":
            return service.prepare_action(
                actor,
                kind,
                order_id,
                arguments["step"],
                arguments.get("proposal"),
                revision=arguments.get("revision"),
                handler_name=arguments.get("handler"),
                keep_open=arguments.get("keep_open"),
                allow_repeat=bool(arguments.get("allow_repeat")),
            )
        if name == "CompleteWorkStep":
            return service.complete_step(
                actor,
                kind,
                order_id,
                arguments["step"],
                authorize_dispatch=self.authorize_dispatch, summary=arguments.get("summary"), receipt_ids=arguments.get("receipt_ids"),
                confirm_stale_receipt=arguments.get("confirm_stale_receipt") is True,
                stale_receipt_note=arguments.get("stale_receipt_note", ""),
                revision=arguments.get("revision"),
            )
        if name == "SkipWorkStep":
            view = service.read(actor, kind, order_id)
            skip_action = (view.get("actions") or {}).get("SkipWorkStep")
            if not skip_action or skip_action.get("step") != arguments["step"]:
                raise Conflict("只能提议跳过当前待办步骤")
            required_step = not bool(skip_action.get("optional"))
            clean_reason = str(arguments.get("reason") or "").strip()
            if required_step and not clean_reason:
                raise Conflict("跳过必经步骤必须填写明确的跳过理由")
            return {
                "type": "skip",
                "step": arguments["step"],
                "reason": clean_reason or "本次无需补充",
                "required_step": required_step,
                "revision": view["revision"],
                "order_id": order_id,
                "kind": kind,
            }
        if name == "ConfirmWorkEvidence" and not user_confirmed:
            return {"type": "confirm", "stage": arguments["stage"], "order_id": order_id, "notice": "请本人在步骤卡片核对"}
        if name == "ConfirmWorkEvidence":
            result = self.surface.confirm(
                actor, order_id, arguments["stage"], arguments["revision"], kind=kind
            )
            if isinstance(result, Rejection):
                return {
                    "rejected": True,
                    "reason": result.reason, "code": result.reason,
                    "message": result.message,
                    "missing": result.missing,
                    "attention": result.attention,
                    "view": result.view,
                }
            return result
        if name == "RedoWorkStep":
            return service.redo(actor, kind, order_id, arguments["step"], arguments.get("reason"), revision=arguments.get("revision"))
        if name == "CloseWorkStep":
            return service.close_step(actor, kind, order_id, arguments["step"], arguments.get("reason"), revision=arguments.get("revision"))
        if name == "RestoreWorkStep":
            return service.restore_step(actor, kind, order_id, arguments["step"], arguments.get("reason"), revision=arguments.get("revision"))
        if name == "ReconcileWorkEffect":
            return service.reconcile(actor, kind, order_id, arguments["stage"],
                                     request_id=arguments.get("request_id") or arguments.get("request"))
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
                limit=arguments.get("limit", 16000), **table_options(arguments),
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
