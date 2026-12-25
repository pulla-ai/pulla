"""Local issue investigation, report and receipt handlers."""

from pathlib import Path

from pulla.packs.issue_triage.backend import MemoryTicket, TicketBackend
from pulla.work.declaration import load_pack_file
from pulla.work.errors import Conflict
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import ActionResult, BusinessPack, content

DECLARATION_PATH = Path(__file__).with_name("issue_triage.pack.json")


def _ticket_key(scope):
    return scope.get("ticket_id")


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
        request = next((e["request_id"] for e in reversed(doc["slots"]["writeback"].get("executions", []))
                        if e.get("request_id")), None)
        if not request:
            return {"key": key, "ticket": self.backend.snapshot(key)}
        found = self.backend.read_back(key, request)
        if found is None:
            raise Conflict("读回未收到响应，请稍后核对原请求")
        return found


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
        comment = str(proposal.get("comment") or "")
        change: dict = {
            "comment": comment,
            "simulate_pending": proposal.get("simulate_pending") is True,
            "final_writeback": bool(proposal.get("final_writeback")),
            "report_revision": doc["revision"],
        }
        for field in ("status", "assignee"):
            if field in proposal:
                change[field] = proposal[field]
        if isinstance(proposal.get("fields"), dict) and proposal["fields"]:
            change["fields"] = proposal["fields"]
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
            "target_identifier": key,
            "change": change,
            "base": snapshot,
            "summary": change["comment"] or change.get("status") or "更新字段",
        }

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult:
        result = self.backend.write(prepared["key"], prepared["change"], request)
        return ActionResult("pending", request) if result is None else ActionResult("received", request, result)

    def reconcile(self, doc: dict, request: str) -> ActionResult:
        found = self.backend.read_back(_ticket_key(doc["scope"]), request)
        return ActionResult("pending", request) if found is None else ActionResult("received", request, found)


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
