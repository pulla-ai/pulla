"""Schemas shared by discovery and dispatch. Non-business keys are rejected at the boundary."""

from dataclasses import dataclass

from pulla.tabular import TABLE_FIELDS
from pulla.work.view import READS_FIELD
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


def desc(schema, text):
    return {**schema, "description": text}


ORDER = {
    "order_id": desc(S, "工单 ID（来自 pulla_search_orders / pulla_search_archive / pulla_open_order）。"),
    "kind": desc(S, "可选：模板标识 kind（不是中文标题）；省略时自动按 order_id 在可见范围内定位。"),
}
STEP = {
    **ORDER,
    "step": desc(S, "目标步骤 ID（来自工单 steps[].id，不是步骤中文名）。"),
}
FILE = obj(
    {
        "filename": desc(S, "交付文件名（不含路径，需匹配步骤 expected_files）。"),
        "content_text": desc(S, "UTF-8 文本文件内容；与 content_base64 二选一。"),
        "content_base64": desc(S, "二进制文件 Base64 内容（单文件上限 64 MiB）；与 content_text 二选一。"),
    },
    ["filename"],
)
OPEN = {
    "kind": desc(S, "必填：模板标识 kind（来自 pulla_list_templates，不是中文标题）。"),
    "intent": desc(S, "必填：本次办理的业务意图。"),
    "scope": desc(O, "可选：按模板 opening_fields[].name 填写的开单字段对象（可含 route / goal，多条路线无指定规则时需选 route）。"),
    "continues": desc(S, "可选：承接的已归档前序工单 order_id。"),
    "continues_kind": desc(S, "可选：前序归档工单的模板标识 kind。"),
    "request_id": desc(S, "可选：幂等开单请求号；网络重试务必沿用同一值。"),
}
OC, AC, TC, AD = "order-card", "confirm-action", "template-card", "admin-card"
TOOLS = {
    t.name: t
    for t in [
        Tool("whoami", "查看接入账号、管理权限、可见模板数量和已启用技能目录首页。", obj({})),
        Tool(
            "list_templates",
            "按短关键词 query 分页查可用模板。传 kind 查看 opening_fields、路线、可直接查询的 read_sources、各项必交文件。",
            obj({
                "query": desc(S, "可选：业务短关键词、标签、领域或 kind。"),
                "kind": desc(S, "可选：指定模板标识以获取完整开单字段、路线与必交原件要求。"),
                "offset": desc(I, "可选：分页偏移，默认 0。"),
                "limit": desc(I, "可选：每页条数（1–50），默认 20。"),
                "detail": desc(B, "可选：是否展开完整字段与步骤详情。"),
            }),
        ),
        Tool(
            "list_skills",
            "列出当前账号技能池（「我的能力」）中已启用的技能（沉淀企业管控口径、核验要点与个人做法），支持按关键词检索。",
            obj(
                {
                    "query": desc(S, "可选：技能名、标题或说明关键词。"),
                    "source": desc(enum("enterprise", "personal"), "可选：仅看企业技能或个人技能。"),
                    "offset": desc(I, "可选：分页偏移，默认 0。"),
                    "limit": desc(I, "可选：每页条数（1–50），默认 20。"),
                }
            ),
        ),
        Tool(
            "read_skill",
            "读取账号技能正文及版本。传 order_id 也可读取该成果流关联的方法，传 file 读取配套文件。方法不代表已交件或已授权。",
            obj({
                "name": desc(S, "必填：技能 name 或可见目录内唯一的完整标题。"),
                "file": desc(S, "可选：配套文本参考文件相对路径。"),
                "order_id": desc(S, "可选：关联的当前工单 ID，用于读取绑定方法并记录引用来源。"),
                "kind": desc(S, "可选：关联工单的模板标识 kind。"),
            }, ["name"]),
        ),
        Tool(
            "open_order",
            "经用户同意发起新成果流，查看或续办在办记录可用 pulla_search_orders。",
            obj(OPEN, ["kind", "intent"]),
            OC,
        ),
        Tool(
            "get_order",
            "读取工单。compact=true 返回进度、待办、跳过理由和原件引用。external_write_count 为已采纳外部写入回执数（含协议错误回执）。结合 external_error_count 与 outcome.flags 核对协议异常，业务结果看原文与 result_summary。filename 单独读取原件（content_text 或 content_base64），同名需 sha256。带 offset=0 预览 text / rows，按 next_offset 和 next_column 继续，保留 sheet。历史快照传 revision。",
            obj({
                **ORDER,
                "filename": desc(S, "可选：读取留档或尚未采纳的回执原件。"),
                "step": desc(S, "可选：限定原件所在的步骤 ID。"),
                "offset": desc(I, "与 filename 一起使用，首段传 0，之后沿用 file.next_offset 读取 file.text。"),
                **TABLE_FIELDS,
                "sha256": desc(S, "可选：同名文件多份时用于精确指定原件。"),
                "revision": desc(I, "可选：指定历史修订号（只读快照）。"),
                "compact": desc(B, "可选：true 只返回重点步骤与当前待办。"),
            }, ["order_id"]),
            OC,
        ),
        Tool("open_sub_order", "在当前 sub_order 节点派生或进入专属子单，scope 补填子模板开单字段；子单完工后按 parent_lit 回到父单。",
             obj({
                 **STEP,
                 "intent": desc(S, "可选：子工单业务意图。"),
                 "scope": desc(O, "可选：补填子模板 opening_fields。"),
             }, ["order_id", "step"]), OC),
        Tool("attach_sub_order", "将本人可见的同模板已归档子单挂载为不可变原件快照；原单后续变化不改写此快照，也不反锁原办理人。",
             obj({
                 **STEP,
                 "child_order_id": desc(S, "必填：已归档子单的 order_id。"),
                 "child_kind": desc(S, "可选：子单模板标识 kind，默认与节点声明一致。"),
             }, ["order_id", "step", "child_order_id"]), OC),
        Tool(
            "submit_step",
            "独立只读查询用 reads 并行，单次查询传 proposal，传 files 交付文件，传 receipt_ids 采纳核对过的回执。回包含义由你判断。已采纳并保持开放的步骤传 step、order_id 和 revision 即可结步。带最新 revision，冲突先复核。submitted_receipt 仅证明收件。",
            obj(
                {
                    **STEP,
                    "revision": desc(I, "当前核对的工单修订号；修改已交原件必填。"),
                    "compact": desc(B, "长单默认只返回本次收件、进度与当前待办；false 展开全部步骤。"),
                    "files": desc({"type": "array", "items": FILE}, "每项 expected_files 各需一份独立原件，同项内 | 表示任选。每份用 content_text 或 content_base64。"),
                    "summary": desc(S, "可选：适合接手同事阅读的结果摘要，包括影响判断的依据和缺口。"),
                    "proposal": desc(O, "调用本步读取能力时传入参数，无参数传 {}。多份来源按 proposal_schema 选对应的字段名.receipt_id。"),
                    "reads": READS_FIELD,
                    "handler": desc(S, "本步的读取能力名，多项可选时必填。"),
                    "receipt_ids": desc({"type": "array", "items": S}, "选择本步骤的有效原始回执。"),
                    "keep_open": desc(B, "采纳后保持本步骤开放。"),
                    "confirm_modified_receipt": desc(B, "确认已了解交付文件与原始回执不同。"),
                    "modification_note": desc(S, "修改回执的原因。"),
                    "confirm_stale_receipt": desc(B, "已核对上游变更或同一查询的新回执，确认沿用历史回执。"),
                    "stale_receipt_note": desc(S, "沿用历史回执的原因。"),
                },
                ["order_id", "step"],
            ),
            OC,
        ),
        Tool(
            "prepare_action",
            "按 proposal_schema 准备写入，默认只生成预览。本人已授权本步批量执行时，传 execute_if_authorized=true 才会直接写入。返回回执需另行核对采纳。",
            obj({
                **STEP,
                "handler": desc(S, "本步的写入能力名。"),
                "keep_open": desc(B, "需要在同一步多次办理时传 true，可在确认卡上选择本步批量授权。"),
                "execute_if_authorized": desc(B, "仅继续本人已授权的本步批量写入时传 true。无有效授权只生成预览。"),
                "proposal": desc(O, "必填：业务提案参数（自动绑定参数无需传入；全部已绑定时传 {}）。"),
                "revision": desc(I, "可选：当前核对的工单修订号。"),
            }, ["order_id", "step", "proposal"]),
            AC,
        ),
        Tool(
            "reconcile_action",
            "按原请求号只读对账，可核对冻结请求或追查当前步骤已收到的写入回执。不会重发写入，核对新原文后再决定是否采纳。",
            obj({
                **STEP,
                "request_id": desc(S, "原写入的 request_id，多笔写入时需指定。省略时优先核对当前冻结请求。"),
            }, ["order_id", "step"]),
            AC,
        ),
        Tool(
            "search_orders",
            "默认查本人在办单。scope=enterprise 按权限检索企业台账，支持业务号、状态、板块和标签。同事在办单仅有摘要，归档后可查原件。",
            obj({
                "scope": desc(enum("mine", "enterprise"), "默认 mine。"),
                "status": desc(enum("active", "in_progress", "pending", "goal_met", "all"), "默认 active（全部在办），可选办理中、待回执、已归档或全部。"),
                "domain": desc(S, "业务板块。"),
                "tag": desc(S, "模板标签。"),
                "q": desc(S, "可选：业务短关键词。"),
                "kind": desc(S, "可选：限定模板标识 kind。"),
                "offset": desc(I, "可选：分页偏移，默认 0。"),
                "limit": desc(I, "可选：台账每页 1–100 条，默认 30。"),
                "detail": desc(B, "列表是否展开完整结论与结果字段，单条命中默认展开。"),
            }),
            OC,
        ),
        Tool(
            "query_source",
            "按需查询已发布模板选定路线的首步读取能力，返回原文和取证时间，不开单、不归档。多路线传 scope.route，多来源指定 handler。",
            obj({"kind": desc(S, "已发布模板标识"), "step": desc(S, "所选路线的首步标识"),
                 "scope": desc(O, "模板的开单字段与路线"), "handler": desc(S, "read_sources 中的读取能力名"),
                 "proposal": desc(O, "read_sources 声明的可填写参数")}, ["kind", "step"]),
        ),
        Tool(
            "refresh_snapshot",
            "用本人已完成的系统读取步骤只读复查当前原始响应。仅限可重放的读取，不改归档、修订和预览。",
            obj({**ORDER, "step": desc(S, "已完成的读取步骤标识。"),
                 "handler": desc(S, "多能力步骤可指定要复查的读取能力。"),
                 "receipt_id": desc(S, "多份查询回执时指定复查哪份已采纳原件。")}, ["order_id", "step"]),
        ),
        Tool(
            "search_archive",
            "检索可见归档。result_summary_step 标明结论来源步骤，external_error_count 标明已采纳写入回执中的协议异常数。传 order_id 读详情，附 filename 读原件。业务结果须核对原文。",
            obj({
                **ORDER,
                "q": desc(S, "可选：业务短关键词。"),
                "view": desc(enum("detail", "process", "updates"), "指定 order_id 后默认读详情。updates 只看归档后本单新增对话。process 按时间查可见对话、操作摘要、修订与原件引用，用 next_offset 翻页。"),
                "step": desc(S, "可选：按步骤 ID 限定原件或过程记录。"),
                "filename": desc(S, "可选：读取详情时一并获取该文件名原件。"),
                "sha256": desc(S, "可选：同名文件多份时指定原件摘要。"),
                "limit": desc(I, "可选：台账每页 1–100 条，默认 30。"),
                "detail": desc(B, "列表是否展开完整结论与结果字段，单条命中默认展开。"),
                "offset": desc(I, "可选：分页偏移，默认 0。"),
            }),
            OC,
        ),
        Tool(
            "draft_skill",
            "将已脱敏的管控口径、核验要点与避坑方法保存为个人技能（严禁含密钥、单号、人名或令牌），可选提交企业技能池审核。",
            obj(
                {
                    "name": desc(S, "必填：技能标识（小写字母开头，含小写字母、数字、连字符或下划线）。"),
                    "body": desc(S, "必填：SKILL.md 正文（纯说明文档，不含可执行脚本）。"),
                    "title": desc(S, "可选：中文显示名。"),
                    "description": desc(S, "可选：一句话说明适用场景。"),
                    "submit": desc(B, "可选：true 同时提交企业审核。"),
                    "note": desc(S, "可选：提交审核说明。"),
                },
                ["name", "body"],
            ),
        ),
        Tool(
            "template_draft",
            "按客观事实坍缩点创建、修订或保存模板草稿。按交付物设计，禁编排过程式 Workflow。issues 阻止发布，warnings 提醒核对文件要求等。",
            obj(
                {
                    "op": desc(enum("create", "revise", "save", "upsert_step", "remove_step", "reorder"), "create 新建、revise 基于版本修订、save 保存完整草稿、upsert_step 增补一个步骤、remove_step 移除、reorder 调整路线。"),
                    "template_id": desc(S, "除 create 外必填，模板 ID。"),
                    "title": desc(S, "create 时可选：模板中文标题。"),
                    "draft": desc(O, "save 时必填：完整模板草稿对象（含 kind、title、slots、routes、goals 等）。"),
                    "draft_no": desc(I, "修改时必填，当前草稿修订号。"),
                    "lamp": desc(O, "upsert_step 传 id 及变更字段，如 label、description、expected_files。"),
                    "step": desc(S, "remove_step 要移除的步骤 ID。"),
                    "confirm": desc(B, "upsert_step 可设置人工确认。"),
                    "route": desc(S, "指定步骤所属路线，reorder 必填。"),
                    "steps": desc({"type": "array", "items": S}, "reorder 传本路线的完整步骤 ID 顺序。"),
                    "from_version": desc(I, "revise 时可选：基于哪个已发布版本号起草。"),
                },
                ["op"],
            ),
            TC,
            "template_admin",
        ),
        Tool(
            "template_insights",
            "列出可见模板，或查看草稿、相对当前发布版本的 draft_diff 及某已发布版本的真实重做、跳过统计。",
            obj({
                "template_id": desc(S, "可选：省略时列出全部模板；传入时返回该模板详情与摩擦统计。"),
                "version": desc(I, "可选：查看指定已发布版本的统计。"),
                "trial_handler": desc(S, "指定模板及处理器名，仅读本人最近一次试跑记录，需连接器管理权限。"),
            }),
            TC,
            "template_admin",
        ),
        Tool(
            "connector_manage",
            "管理企业连接器、专用 MCP 源、只读探针、保存及绑定能力。用 get 核对 driver、target 和试跑时间。探针和试跑返回原文，业务含义由你判断。凭据只在系统加密表单录入。",
            obj(
                {
                    "op": desc(enum("list", "get", "create_connector", "update_connector", "register_mcp_source",
                                    "inspect_mcp_source", "probe", "save", "batch_save", "bind", "last_trial"), "默认 list。last_trial 指定系统和 capability_name，仅读本人最近的试跑参数和可见原文。"),
                    "query": desc(S, "按系统或能力查找。"),
                    "limit": desc(I, "目录页长度，默认 40。"),
                    "offset": desc(I, "目录起点，默认 0。"),
                    "connector_id": desc(S, "可选：连接器 ID。"),
                    "connector_slug": desc(S, "可选：连接器标识 slug。"),
                    "connector": desc(O, "创建或更新时传入 slug, name, description, base_url_test/prod, allowed_hosts, credential_fields, personal_credential_fields, common_source 等。凭证仅声明字段名，例如 [\"token\"]，在网页录入值。更新可传 expected_updated_at 校验版本。"),
                    "source": desc(O, "可用 http/sse/stdio，示例 {\"name\":\"erp\",\"title\":\"ERP\",\"transport\":\"http\",\"url\":\"https://erp.example/mcp\",\"auth_schema\":[{\"key\":\"token\",\"header\":\"Authorization\",\"prefix\":\"Bearer \"}],\"connector_slug\":\"erp\"}。stdio 传 command/args。sync=false 只保存配置。inspect_mcp_source 传 name，可选 query、tool_name、readonly_only、offset、limit。"),
                    "probe": desc(O, "probe 时填写测试环境请求。mode=http 用 endpoint、method、params 等，mcp 用 service、tool、arguments，python 用 source、payload。"),
                    "capability": desc(O, "save 传 name, title, description, kind(capture|action), driver, default_output_file, param_schema, spec 等。示例 param_schema=[{\"name\":\"order_id\",\"type\":\"string\",\"label\":\"业务单号\"}]，http_declarative 用 spec={\"endpoint\":\"lookup\",\"method\":\"GET\"}，mcp_sealed 用 spec={\"service\":\"erp\",\"capture\":\"lookup\"}。更新可传 expected_updated_at 校验版本。同一系统另存传 clone_from、新 name 和要覆盖的 spec 字段，原能力不变，副本待试跑。"),
                    "capabilities": desc({"type": "array", "items": O}, "batch_save 的能力列表，最多 30 项。"),
                    "test_readonly": desc(B, "批量保存时试跑无必填参数的读取能力。"),
                    "template_id": desc(S, "bind 目标模板 ID，需同时具备模板和连接器管理权限。"),
                    "draft_no": desc(I, "bind 目标草稿修订号。"),
                    "step": desc(S, "bind 目标步骤 ID。"),
                    "capability_name": desc(S, "bind 已试跑的能力名。"),
                    "input_bindings": desc(O, "bind 参数来源映射，支持 scope、proposal、slot_files、slot_data 和 const。"),
                    "replace": desc(B, "bind 时替换已有能力，默认追加。"),
                }
            ),
            AD,
            "connector_admin",
        ),
        Tool(
            "skill_review_queue",
            "查看待审核的企业技能投稿队列，或传 submission_id 查看单条投稿与当前企业版差异。",
            obj({"submission_id": desc(S, "可选：指定投稿 ID 查看内容差异与 preview_digest。")}),
            AD,
            "skill_admin",
        ),
        Tool(
            "app_confirm_action",
            "仅供交互卡调用：本人核对预览后确认外部写入、修改预览参数或登记人工核实结论。",
            obj(
                {
                    **STEP,
                    "revision": desc(I, "必填：当前工单修订号。"),
                    "op": desc(enum("confirm", "edit", "resolve"), "必填：confirm 执行、edit 修改预览、resolve 登记人工核实。"),
                    "preview_digest": desc(S, "confirm/edit 必填：预览令牌。"),
                    "auto_step": desc(B, "本人在确认卡上明确授权后，执行本次并允许本步骤后续批量写入。"),
                    "proposal": desc(O, "edit 时传入新提案参数。"),
                    "request_id": desc(S, "resolve 时必填：待核实的原请求号。"),
                    "outcome": desc(enum("confirmed_done", "confirmed_not_applied"), "resolve 时必填：人工核实结论。"),
                    "note": desc(S, "resolve 时必填：外部核实依据说明。"),
                },
                ["order_id", "step", "revision", "op"],
            ),
            AC,
        ),
        Tool(
            "app_order_control",
            "仅供交互卡调用：本人确认交付、结步、撤销本步授权、重做、跳过、截断或恢复步骤、改标题、承接开新单。",
            obj(
                {
                    **STEP,
                    "revision": desc(I, "必填：当前工单修订号。"),
                    "op": desc(
                        enum("confirm", "complete", "revoke_auto", "redo", "skip", "close", "restore", "rename", "continue"),
                        "必填：工单控制操作。",
                    ),
                    "reason": desc(S, "redo/skip/close 说明原因。"),
                    "allow_required": desc(B, "skip 时可选：true 表示本人显式确认跳过非可选的必经步骤（必须同时提供非空 reason）。"),
                    "subject": desc(S, "rename 新的成果标题。"),
                    "target_kind": desc(S, "continue 目标模板标识 kind。"),
                    "intent": desc(S, "continue 新单意图。"),
                    "scope": desc(O, "continue 新单开单字段。"),
                    "request_id": desc(S, "continue 幂等请求号。"),
                },
                ["order_id", "revision", "op"],
            ),
            OC,
        ),
        Tool(
            "app_publish_template",
            "仅供交互卡调用：本人在线预演或确认发布已核对的模板草稿修订。",
            obj(
                {
                    "template_id": desc(S, "必填：模板 ID。"),
                    "draft_no": desc(I, "必填：核对过的草稿修订号。"),
                    "op": desc(enum("rehearse", "publish"), "必填：rehearse 预演、publish 正式发布。"),
                    "route": desc(S, "rehearse 可选路线 ID。"),
                    "trial": desc(O, "预演操作参数，支持 handler、complete 采纳 receipt_ids、simulate_supplements 模拟补件。"),
                },
                ["template_id", "draft_no", "op"],
            ),
            TC,
            "template_admin",
        ),
        Tool(
            "app_admin_action",
            "仅供交互卡调用：本人试跑测试连接器能力，或审核通过/驳回企业技能投稿。",
            obj(
                {
                    "op": desc(enum("test", "approve", "reject"), "必填：test 试跑、approve 通过、reject 驳回。"),
                    "connector_id": desc(S, "test 时必填：连接器 ID。"),
                    "name": desc(S, "test 时必填：能力名称。"),
                    "parameters": desc(O, "test 时传入样例参数。"),
                    "submission_id": desc(S, "approve/reject 时必填：投稿 ID。"),
                    "preview_digest": desc(S, "必填：当前配置/投稿摘要，防过期误操作。"),
                    "note": desc(S, "可选：审核备注。"),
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
                raise ValueError(f"包含未声明的参数：{name}")
            validate(v, schema["properties"][name], name)
    if "items" in schema:
        for v in value:
            validate(v, schema["items"], field)
