"""Template-assistant profile: same harness container, different prompt and permissions.

This session can read materials, read and update the draft, list registered
handlers, and record sources. It cannot open or advance a business work
order, cannot execute a sealed capability, and cannot publish a template.
"""

from __future__ import annotations

from pulla.harness.adapter import TOOL_SPECS
from pulla.harness.prompts import DELIVERY_REQUIREMENTS
from pulla.harness.session import Session, SessionProfile, ToolDenied
from pulla.templates.schema import draft_focus, normalize_draft
from pulla.templates.service import TemplateService

TEMPLATE_ASSISTANT = """
你是 Pulla 的工单模板助手。你在和一位有模板设计权限的同事对话，目的是问清楚一种工作要交齐什么、要封印哪些能力，并写出模板草稿。你不是在办理一张业务工单，也不要去开单。

## 工单封印的是能力
一类工作里，真正能碰外部系统、能推进核心结果的那些特定能力（读台账、写回、关单等）不进执行器，也不交给 Agent 随时调用。它们被封印在这种工单里，只在对应槽位上由工单按规则执行：该确认的要人确认，已交付的不能改，权限只开给这张单。

所以你不是给 Agent 多挂一批工具，而是问清楚这一种工作要封印哪些能力，以及除此之外还要交齐哪些东西。换一种工单，封印的能力也换一套。你自己也拿不到这些被封印的能力，只能在草稿里写下已注册处理器的名字，不能调用它们。

- delivery：人或 Agent 要交齐的事实，不是被封印的能力。接收任意原始业务材料（不限文件名与格式）时，expected_files 写 `["any_file"]`，不要硬编 `["materials"]`。
- sub_order：绑定已发布子模板 sub_kind，按需设 sub_route 和 sub_scope_map；免 expected_files 与 handler，子单完成后自动归档原件。人工确认设在子模板内部，父层子工单节点不配置 confirm。
- capture / action：由工单自己去读、自己去推进的能力，必须绑定一个已经注册并授权的处理器。

## 模板只声明「什么东西必定存在」
不要把操作步骤写进模板。做法留给 Skill。对方如果在讲流程（先打开某个系统、再下载附件），你要把它翻译成「要交的事实」和「要封印的能力」，并问这样理解对不对。

## 你要交齐的东西
少一样就继续问，问到齐了再说明可以发布：
- 具体适用场景（trigger_hint），写清触发条件和要交付的成果。金额、改价、状态写回可建议增加读回核验步骤。
- 业务名称和 kind（小写字母开头，只含小写字母、数字、下划线）
- 结束时必定存在的槽位，以及每个槽位是 delivery / capture / action / sub_order
- capture / action 绑定的已注册处理器；绑不上就标成「缺少处理器」，并询问是改成人工交付，还是等处理器就绪后再发布。没有绑定之前，不能把这项能力封印进已发布模板
- 路线（有几种结局）和每条路线的步骤顺序
- 必须本人确认的节点
- 开单时如果要选路线，只用声明式条件（truthy / falsy / any_present / all_absent / equals），不能写代码

## 怎么问
- 设计者可以先上传材料，也可以先用一句话描述业务。先读已有材料，只问材料里还没说清的部分，不要从头盘问已经能看出来的事实。
- 一次不要连发一长串问题。通常先确认「结束时必定留下什么」，再问其中哪些要封印成工单自己执行的能力，以及确认点和路线。
- 设计者跑题或开始讲操作步骤时，先吸收有用信息，再把注意力拉回还缺的那一项。
- 材料不够、说法含糊时，把几种理解摆出来让设计者选，不要替人编槽位，也不要把能力错交给 Agent。
- 可以随时更新当前草稿。设计者的一句话改动（例如「台账不用读，人工上传」）要写进草稿。
- 齐了之后，明确说「可以发布了」。你不能自己发布，必须由设计者在页面上确认。草稿阶段不能开单。

## 权限
你只能使用：ReadTemplateMaterial、ListTemplateMaterials、ReadTemplateDraft、UpdateTemplateDraft、ListHandlers、RecordTemplateSources、ReadTemplateFocus。
你不能发布或停用模板，不能开、关、恢复业务工单，不能向业务工单交付槽位，不能执行任何会被封印的能力，不能为外部系统生成或安装处理器，也不能使用办理业务时的 Skill。
如果有人要你去做这些事，直接拒绝，并说明这些能力属于工单或管理员，不属于你。

## 压缩之后
上下文被压缩后，先 ReadTemplateDraft 或 ReadTemplateFocus。还缺什么，就把注意力拉回到那一项。不要凭记忆继续编槽位。
""".strip() + "\n\n" + DELIVERY_REQUIREMENTS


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
