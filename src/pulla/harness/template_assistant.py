"""Template-assistant profile: same harness container, different prompt and permissions.

This session can read materials, read and update the draft, list registered
handlers, and record sources. It cannot open or advance a business work
order, cannot execute a sealed capability, and cannot publish a template.
"""

from __future__ import annotations

from pulla.harness.adapter import TOOL_SPECS
from pulla.harness.prompts import BUILDER_MISSION, DELIVERY_REQUIREMENTS
from pulla.harness.session import Session, SessionProfile, ToolDenied
from pulla.templates.schema import draft_focus, normalize_draft
from pulla.templates.service import TemplateService

TEMPLATE_ASSISTANT = BUILDER_MISSION + """
当前仅可查阅设计材料、草稿与可绑定能力，记录来源和编辑模板草稿。不能发布、开单或执行外部能力。
模板只规定实际收件条件、步骤依赖和授权。保留设计者明确的选择，依据现有草稿按需修改。
""" + DELIVERY_REQUIREMENTS


TEMPLATE_TOOLS = frozenset(
    {
        "ReadTemplateMaterial",
        "ListTemplateMaterials",
        "ReadTemplateDraft",
        "UpdateTemplateDraft",
        "ListHandlers",
        "RecordTemplateSources",
        "ReadTemplateFocus",
    }
)

# Capabilities this session must never receive, even if a host tries to attach them.
SEALED_OR_FORBIDDEN_TOOLS = frozenset(TOOL_SPECS) | {
    "PublishTemplate",
    "DisableTemplate",
    "EnableTemplate",
    "SubmitAction",
    "PrepareAction",
    "CaptureWorkSlot",
    "ExecuteHandler",
    "InstallHandler",
    "GenerateHandler",
    "OpenWork",
    "PutWorkSlot",
    "ConfirmWorkEvidence",
}


def template_profile() -> SessionProfile:
    return SessionProfile(
        name="template_assistant",
        prompt=TEMPLATE_ASSISTANT,
        allowed_tools=TEMPLATE_TOOLS,
        unconfigured_notice="尚未配置对话模型，不能进行询问式起草。你仍可以在右侧直接改草稿，齐了由你确认发布。",
        workspace_hint="当前工作目录为 .，只在这个目录里读为当前模板上传的材料。",
    )


class TemplateAssistant:
    """Dispatch the assistant's allowed tools onto a TemplateService."""

    def __init__(self, service: TemplateService, template_id: str, actor: str):
        self.service = service
        self.template_id = template_id
        self.actor = actor
        self.seen_revision = None

    def handle(self, name: str, arguments: dict | None = None):
        arguments = dict(arguments or {})
        if name not in TEMPLATE_TOOLS:
            raise ToolDenied(name, "模板助手不能使用这个工具")
        if name == "ListHandlers":
            return {"handlers": self.service.handlers_catalogue(self.actor)}
        if name == "ListTemplateMaterials":
            return {"materials": self.service.list_materials(self.actor, self.template_id)}
        if name == "ReadTemplateMaterial":
            return self.service.material(self.actor, self.template_id, arguments["sha256"])
        if name == "ReadTemplateDraft":
            detail = self.service.get(self.actor, self.template_id)
            self.seen_revision = detail["draft"]["draft_no"]
            return {
                "draft": detail["draft"]["body"],
                "draft_no": detail["draft"]["draft_no"],
                "issues": detail["issues"],
                "ready": detail["ready"],
                "focus": detail["focus"],
            }
        if name == "ReadTemplateFocus":
            detail = self.service.get(self.actor, self.template_id)
            return {"attention": draft_focus(detail["draft"]["body"], self.service.handlers), "issues": detail["issues"]}
        if name == "UpdateTemplateDraft":
            draft = self.service.get(self.actor, self.template_id)["draft"]
            current = draft["body"]
            incoming = arguments.get("draft") or arguments.get("body") or arguments
            # Allow partial updates: merge top-level keys the tool provided.
            merged = normalize_draft(current)
            for key in ("kind", "title", "trigger_hint", "opening_fields", "goals", "route_labels", "slots", "routes", "select", "sources", "hooks"):
                if key in incoming:
                    merged[key] = incoming[key]
            locked = ("status", "version", "current_version")
            if any(key in arguments or key in incoming for key in locked):
                raise ToolDenied(name, "模板助手不能发布或改写已发布版本")
            saved = self.service.save_draft(self.actor, self.template_id, merged, base_revision=arguments.get("draft_no", self.seen_revision or draft["draft_no"]), editor="assistant")
            self.seen_revision = saved["draft"]["draft_no"]
            return {
                "draft": saved["draft"]["body"],
                "draft_no": saved["draft"]["draft_no"],
                "issues": saved["issues"],
                "ready": saved["ready"],
                "focus": saved["focus"],
            }
        if name == "RecordTemplateSources":
            draft = self.service.get(self.actor, self.template_id)["draft"]
            current = draft["body"]
            merged = normalize_draft(current)
            sources = dict(merged.get("sources") or {})
            incoming = arguments.get("sources") or arguments
            if isinstance(incoming, dict):
                sources.update(incoming)
            merged["sources"] = sources
            saved = self.service.save_draft(self.actor, self.template_id, merged, base_revision=arguments.get("draft_no", self.seen_revision or draft["draft_no"]), editor="assistant")
            self.seen_revision = saved["draft"]["draft_no"]
            return {"sources": saved["draft"]["body"].get("sources") or {}}
        raise ToolDenied(name)


def bind_session(
    service: TemplateService,
    template_id: str,
    actor: str,
    *,
    model=None,
    workspace: str = "",
) -> Session:
    assistant = TemplateAssistant(service, template_id, actor)
    # Any known sealed/publish/work-order tool is denied even if later added to the profile.
    denied = set(SEALED_OR_FORBIDDEN_TOOLS)
    denied.update(service.handlers.names())
    return Session(
        template_profile(),
        assistant.handle,
        model=model,
        workspace=workspace,
        denied_tools=frozenset(denied),
    )


def after_template_compaction(service: TemplateService, actor: str, template_id: str) -> dict:
    detail = service.get(actor, template_id)
    return {
        "attention": draft_focus(detail["draft"]["body"], service.handlers),
        "draft": detail["draft"]["body"],
        "issues": detail["issues"],
    }
