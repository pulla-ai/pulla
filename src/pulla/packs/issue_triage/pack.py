"""Local issue investigation, report and receipt handlers."""

from pathlib import Path

from pulla.packs.issue_triage.backend import MemoryTicket, TicketBackend
from pulla.work.declaration import load_pack_file
from pulla.work.errors import Conflict
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import ActionResult, BusinessPack, content

DECLARATION_PATH = Path(__file__).with_name("issue_triage.pack.json")


_OMITTED_SENTINELS = {
    "",
    "unchanged",
    "keep",
    "no_change",
    "no-change",
    "none",
    "null",
    "n/a",
    "保持不变",
    "不变",
    "无需修改",
    "不修改",
}


def _is_omitted(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _OMITTED_SENTINELS
    return False


def _ticket_key(scope):
    return scope.get("ticket_id")


def _receipt_status(result, key, request):
    """An ambiguous response cannot establish success or authorize another write."""
    if result.get("request") != request or result.get("key", key) != key:
        return "pending"
    ticket = result.get("ticket")
    if ticket is not None and (not isinstance(ticket, dict) or ticket.get("key") != key):
        return "pending"
    # A final receipt can settle a request without providing the ticket itself.
    status = result.get("status")
    return status if status in ("done", "failed") else "pending"


def normalize(doc, key, data, files, read, artifact):
    value = dict(data)
    for digest in value.get("references", []):
        read(digest)
    for name in ("document", "before", "after"):
        if digest := value.get(name):
            read(digest)
    if value.get("external_completion") and key != "report":
        raise ValueError("外部完成补登请放 report.external_completion，注明已在别处完成的说明")
    if external := value.get("external_completion"):
        if not isinstance(external, str) or not external.strip():
            raise ValueError("external_completion 需要已在别处完成的说明")
    value.setdefault("source", "agent")
    value["manifest"] = artifact({"data": data, "files": files})
    return value


class TicketCapture:
    def __init__(self, backend: TicketBackend, field: str):
        self.backend = backend
        self.field = field

    def capture(self, doc: dict) -> dict:
        key = _ticket_key(doc["scope"])
        if not key:
            raise Conflict("本单没有原单编号")
        if self.field == "snapshot":
            return {"ticket": self.backend.snapshot(key), "key": key}
        # verified: read back the last write and verify intended changes actually landed.
        written = content(doc, "writeback") or {}
        request = written.get("request")
        if not request or doc["slots"]["writeback"].get("provenance") == "self_reported":
            return {"key": key, "verified": False, "ticket": self.backend.snapshot(key),
                    "summary": "仅读取单据快照，未核验写回请求"}
        found = self.backend.read_back(key, request)
        if not found or _receipt_status(found, key, request) != "done":
            raise Conflict("未读到与本单及原请求匹配的成功回执，请核对外部状态")
        if not found.get("ticket"):
            raise Conflict("已收到成功回执，但未读到对应单据，无法核验写回内容")
        ticket = found["ticket"]
        intended = written.get("intended_change") or {}
        if isinstance(intended, dict):
            if intended.get("comment"):
                comments = [str(c.get("body") or "") for c in (ticket.get("comments") or []) if isinstance(c, dict)]
                if str(intended["comment"]) not in comments:
                    raise Conflict("外部单据读回未见预期写回评论，请核对外部状态")
            if "status" in intended and ticket.get("status") != intended["status"]:
                raise Conflict(f"外部单据状态读回不符：期望 {intended['status']}，实际 {ticket.get('status')}")
            if "assignee" in intended and ticket.get("assignee") != intended["assignee"]:
                raise Conflict(f"外部单据负责人读回不符：期望 {intended['assignee']}，实际 {ticket.get('assignee')}")
            for name, value in (intended.get("fields") or {}).items():
                if name not in ticket or ticket[name] != value:
                    raise Conflict("外部单据字段读回不符，请核对外部状态")
        return {"key": key, "verified": True, "verified_request": request, "ticket": ticket}


class TicketWrite:
    def __init__(self, backend: TicketBackend):
        self.backend = backend

    def action_identity(self, doc, prepared):
        change = {k: v for k, v in prepared["change"].items()
                  if k not in {"report_revision", "simulate_pending", "final_writeback"}}
        return {"target": prepared["key"], "change": change}

    def prepare(self, doc: dict, proposal: dict) -> dict:
        key = _ticket_key(doc["scope"])
        if not key:
            raise Conflict("本单没有原单编号")
        proposal = dict(proposal or {})
        report = content(doc, "report") or {}
        raw_comment = proposal.get("comment")
        comment = (
            ""
            if _is_omitted(raw_comment)
            else str(raw_comment).strip()
        ) or str(report.get("reply") or report.get("summary") or "").strip()
        change: dict = {
            "comment": comment,
            "simulate_pending": proposal.get("simulate_pending") is True,
            "final_writeback": bool(proposal.get("final_writeback")),
            "report_revision": doc["revision"],
        }
        if "status" in proposal and not _is_omitted(proposal.get("status")):
            change["status"] = str(proposal["status"]).strip()
        if "assignee" in proposal and not _is_omitted(proposal.get("assignee")):
            change["assignee"] = str(proposal["assignee"]).strip()
        raw_fields = proposal.get("fields")
        if isinstance(raw_fields, dict):
            clean_fields = {k: v for k, v in raw_fields.items() if not _is_omitted(v)}
            if clean_fields:
                change["fields"] = clean_fields
        if (
            not change["comment"]
            and not change.get("status")
            and not change.get("fields")
            and "assignee" not in change
        ):
            raise Conflict("先准备本轮写回：评论、字段或状态至少有一项")
        snapshot = content(doc, "snapshot") or {}
        return {
            "key": key,
            "change": change,
            "base": snapshot,
            "summary": change["comment"] or change.get("status") or "更新字段",
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        result = self.backend.write(prepared["key"], prepared["change"], request)
        status = _receipt_status(result, prepared["key"], request)
        data = dict(result)
        data["intended_change"] = {
            k: v
            for k, v in (prepared.get("change") or {}).items()
            if k in {"comment", "status", "assignee", "fields"} and v not in (None, "", {})
        }
        return ActionResult(status=status, request=request, data=data)

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        key = _ticket_key(doc["scope"])
        found = self.backend.read_back(key, request)
        if found is None:
            return ActionResult(status="absent", request=request)
        return ActionResult(status=_receipt_status(found, key, request), request=request, data=found)


def issue_triage_handlers(backend: TicketBackend | None = None) -> HandlerRegistry:
    backend = backend or MemoryTicket()
    registry = HandlerRegistry()
    registry.register_capture(
        "issue_triage.read_ticket",
        TicketCapture(backend, "snapshot"),
        description="从原单读回标题、描述、评论、状态和负责人。由工单引擎执行。",
    )
    registry.register_capture(
        "issue_triage.verify_writeback",
        TicketCapture(backend, "verified"),
        description="写回后从原单读回，确认已经生效。由工单引擎执行。",
    )
    registry.register_action(
        "issue_triage.write_ticket",
        TicketWrite(backend),
        description="把评论、字段和状态写到原单。由工单在本人确认后执行。",
    )
    registry.register_hook("issue_triage.normalize", normalize)
    return registry


def issue_triage_pack(backend: TicketBackend | None = None) -> BusinessPack:
    return load_pack_file(DECLARATION_PATH, handlers=issue_triage_handlers(backend))


issue_triage_pack_from_declaration = issue_triage_pack
