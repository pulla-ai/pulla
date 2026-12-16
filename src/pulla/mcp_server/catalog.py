"""Schemas shared by discovery and dispatch. Non-business keys are rejected at the boundary."""

from dataclasses import dataclass

from pulla.mcp_server.ui import uri

S = {"type": "string"}
O = {"type": "object"}
I = {"type": "integer"}
B = {"type": "boolean"}


def obj(props, required=()):
    return {
        "type": "object",
        "properties": props,
        "required": list(required),
        "additionalProperties": False,
    }


def enum(*values):
    return {"type": "string", "enum": list(values)}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    card: str = ""
    role: str = ""

    def public(self):
        result = {
            "name": "pulla_" + self.name,
            "description": self.description,
            "inputSchema": self.schema,
        }
        if self.card:
            ui = {"resourceUri": uri(self.card)}
            if self.name.startswith("app_"):
                ui["visibility"] = ["app"]
            result["_meta"] = {"ui": ui}
        return result


ORDER = {"order_id": S, "kind": S}
STEP = {**ORDER, "step": S}
FILE = obj({"filename": S, "content_text": S, "content_base64": S}, ["filename"])
OPEN = {
    "kind": S,
    "intent": S,
    "scope": O,
    "continues": S,
    "continues_kind": S,
    "request_id": S,
}
OC, AC, TC, AD = "order-card", "confirm-action", "template-card", "admin-card"
TOOLS = {
    t.name: t
    for t in [
        Tool("whoami", "检查接入身份、管理权限与可见模板数。", obj({})),
        Tool(
            "list_templates",
            "按关键词 query 查可用模板，offset/limit 翻页。大目录默认给摘要；传 kind 查指定模板的完整开单字段、路线和各步必交文件。",
            obj({"query": S, "kind": S, "offset": I, "limit": I, "detail": B}),
        ),
        Tool(
            "list_skills",
            "列出当前账号技能池（「我的能力」）中已启用的技能（含本账号已采纳的企业方法与个人技能），支持按关键词 query 检索。",
            obj(
                {
                    "query": S,
                    "source": enum("enterprise", "personal"),
                    "offset": I,
                    "limit": I,
                }
            ),
        ),
        Tool(
            "read_skill",
            "按名称读取当前账号技能池中指定技能的正文（保留来源与版本号），可选传 file 读取配套参考文件。",
            obj({"name": S, "file": S, "order_id": S, "kind": S}, ["name"]),
        ),
        Tool(
            "open_order",
            "正式留档、同事交接或外部写入意图匹配已发布模板时，简短说明拟用模板，征得同意后开单。scope 填开单字段，可承接已归档工单。重试请沿用 request_id。",
            obj(OPEN, ["kind", "intent"]),
            OC,
        ),
        Tool(
            "get_order",
            "读取完整工单；compact=true 只看重点。revision 可查阅指定修订的只读快照。",
            obj({**ORDER, "filename": S, "sha256": S, "revision": I, "compact": B}, ["order_id"]),
            OC,
        ),
        Tool("open_sub_order", "在当前子工单节点派生或复用专属子单，scope 补填子模板开单字段；完工自动点亮父单。",
             obj({**STEP, "intent": S, "scope": O}, ["order_id", "step"]), OC),
        Tool("attach_sub_order", "将本人可见的同模板已归档子单作为不可变原件快照挂载到节点；原单后续变化不改写此快照。",
             obj({**STEP, "child_order_id": S, "child_kind": S}, ["order_id", "step", "child_order_id"]), OC),
        Tool(
            "submit_step",
            "提交原件时带上最新工单 revision；省略仅可初交空步骤，修改前先 get_order 核对。每项提供文本或 Base64（最多 64 MiB）；读取步骤传 proposal。",
            obj(
                {
                    **STEP,
                    "revision": I,
                    "compact": {"type": "boolean", "description": "长单默认只返回本次收件、进度与当前待办。false 展开全部步骤。"},
                    "files": {"type": "array", "items": FILE},
                    "summary": S,
                    "proposal": O,
                },
                ["order_id", "step"],
            ),
            OC,
        ),
        Tool(
            "prepare_action",
            "填写业务参数，生成外部写入预览，供本人核对并确认。",
            obj({**STEP, "proposal": O, "revision": I}, ["order_id", "step", "proposal"]),
            AC,
        ),
        Tool(
            "reconcile_action",
            "对回执未知的请求进行只读对账。",
            obj({**STEP, "request_id": S}, ["order_id", "step"]),
            AC,
        ),
        Tool(
            "search_orders",
            "按关键词 q 或模板 kind 检索本人在办单（含待确认及待回执），返回进度和原单链接；不会切换会话或开单。已归档的用 pulla_search_archive。",
            obj({"q": S, "kind": S, "offset": I, "limit": I}),
            OC,
        ),
        Tool(
            "search_archive",
            "检索可见归档单，或传入 order_id 读取详情，附 filename 读取原件。",
            obj({**ORDER, "q": S, "filename": S, "sha256": S, "limit": I, "offset": I}),
            OC,
        ),
        Tool(
            "draft_skill",
            "将已脱敏的工作方法保存为个人技能，可选择提交企业审核。",
            obj(
                {
                    "name": S,
                    "body": S,
                    "title": S,
                    "description": S,
                    "submit": B,
                    "note": S,
                },
                ["name", "body"],
            ),
        ),
        Tool(
            "template_draft",
            "按客观事实坍缩点设计步骤、必交真实文件和本人确认的写入。避免过程式 Workflow，需求不明确时先提问对齐。创建、基于已发布版本起草，或整体更新模板草稿。save 需要 template_id、draft_no、draft。",
            obj(
                {
                    "op": enum("create", "revise", "save"),
                    "template_id": S,
                    "title": S,
                    "draft": O,
                    "draft_no": I,
                    "from_version": I,
                },
                ["op"],
            ),
            TC,
            "template_admin",
        ),
        Tool(
            "template_insights",
            "列出模板，或读取草稿与指定版本的重做、跳过情况。",
            obj({"template_id": S, "version": I}),
            role="template_admin",
        ),
        Tool(
            "connector_manage",
            "建改企业系统、登记专用 MCP 源，或按 ID / slug 保存能力。source 可指定 connector_slug 和 auth_schema。管理员在系统加密表单填写凭证。",
            obj(
                {"op": enum("list", "get", "create_connector", "update_connector", "register_mcp_source", "save"),
                 "connector_id": S, "connector_slug": S, "connector": O, "source": O, "capability": O}
            ),
            AD,
            "connector_admin",
        ),
        Tool(
            "skill_review_queue",
            "查看待审核投稿或指定投稿的内容差异。",
            obj({"submission_id": S}),
            AD,
            "skill_admin",
        ),
        Tool(
            "app_confirm_action",
            "本人核对预览后确认执行、修改预览或登记人工核实结论。",
            obj(
                {
                    **STEP,
                    "revision": I,
                    "op": enum("confirm", "edit", "resolve"),
                    "preview_digest": S,
                    "proposal": O,
                    "request_id": S,
                    "outcome": enum("confirmed_done", "confirmed_not_applied"),
                    "note": S,
                },
                ["order_id", "step", "revision", "op"],
            ),
            AC,
        ),
        Tool(
            "app_order_control",
            "本人确认交付、重做、跳过、截断收尾、修改成果标题或承接新单。",
            obj(
                {
                    **STEP,
                    "revision": I,
                    "op": enum(
                        "confirm", "redo", "skip", "close", "rename", "continue"
                    ),
                    "reason": S,
                    "subject": S,
                    "target_kind": S,
                    "intent": S,
                    "scope": O,
                    "request_id": S,
                },
                ["order_id", "revision", "op"],
            ),
            OC,
        ),
        Tool(
            "app_publish_template",
            "本人在线预演或确认发布核对过的模板修订。",
            obj(
                {
                    "template_id": S,
                    "draft_no": I,
                    "op": enum("rehearse", "publish"),
                    "route": S,
                    "trial": O,
                },
                ["template_id", "draft_no", "op"],
            ),
            TC,
            "template_admin",
        ),
        Tool(
            "app_admin_action",
            "本人试跑测试连接器或审核技能投稿。",
            obj(
                {
                    "op": enum("test", "approve", "reject"),
                    "connector_id": S,
                    "name": S,
                    "parameters": O,
                    "submission_id": S,
                    "preview_digest": S,
                    "note": S,
                },
                ["op", "preview_digest"],
            ),
            AD,
            "admin",
        ),
    ]
}


def validate(value, schema, field="参数"):
    types = {
        "object": dict,
        "array": list,
        "boolean": bool,
        "integer": int,
        "string": str,
    }
    if type(value) is not types[schema["type"]]:
        raise ValueError(f"{field}的类型不正确")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{field}的选项无效")
    if "properties" in schema:
        for name in schema["required"]:
            if name not in value:
                raise ValueError(f"请填写 {name}")
        for name, v in value.items():
            if name not in schema["properties"]:
                raise ValueError("包含未声明的参数")
            validate(v, schema["properties"][name], name)
    if "items" in schema:
        for v in value:
            validate(v, schema["items"], field)
