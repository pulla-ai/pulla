"""Tool schemas shared by native, Docker and built-in model loops."""

from pulla.harness.runtime import InProcessTool
from pulla.templates.board import operate

DISCOVERY = {
    "ListWorkTemplates": ("查看已发布模板目录", {}),
    "OpenWork": (
        "正式办理时展示开单卡。本人确认后会绑定工单；若承接前序工单可传 continues 与 continues_kind",
        {"kind": "string", "intent": "string", "scope": "object", "continues": "string", "continues_kind": "string"},
    ),
    "SearchWorkLedger": (
        "按关键词和可选域检索当前账号可见的完工交付物，返回命中线索片段",
        {"query": "string", "domain": "string", "kind": "string"},
    ),
    "ReadArchivedWork": (
        "读取已归档事实（可传 revision 看历史修订）；可用 copy_sha256 复制原件至 imports/",
        {"kind": "string", "order_id": "string", "step": "string", "revision": "integer", "copy_sha256": "string"},
    ),
}
ADMIN_DISCOVERY = {
    "ProposeTemplateDesign": (
        "当有模板设计权限的同事在普通对话里表达要新建/设计工单模板、业务制度或核对流程时调用；立即弹出「前往工单模板设计台」直达卡，自动带入当前口述需求与已上传材料进入模板设计台",
        {"title": "string", "brief": "string", "domain": "string"},
    ),
}
BUILDER = {
    "ReadLampBoard": ("读取最新草稿、draft_no、材料地址与体检结果", {}),
    "ReadBoardMaterial": ("按 SHA 读取导入的原始材料", {"sha256": "string"}),
    "ApplyLampBoard": (
        '原子级一次性声明或更新整块工单模板草稿（首次设计或整体重构首选）。board 含 title,kind,domain,trigger_hint,opening_fields,slots(每个步骤含id,label,description,kind,optional,stoppable,expected_files(所有类型节点必填，文件名/后缀列表如["report"]、["*.pdf"]或["report.md"]，不使用泛匹配*),handler,skill),routes(每条含id,label,steps,confirm),goals',
        {"board": "object"},
    ),
    "UpsertLamp": (
        '在选定路线新增或局部微调单个步骤。lamp 含 id,label,description,kind,optional,stoppable,expected_files(所有类型节点必填，文件名/后缀列表如["report"]、["*.pdf"]或["report.md"]，不使用泛匹配*),handler,skill',
        {"lamp": "object", "route": "string", "source": "string", "confirm": "boolean"},
    ),
    "ReorderLamps": ("调整指定路线的步骤顺序", {"route": "string", "steps": "array"}),
    "RemoveLamp": ("移除指定步骤", {"step": "string"}),
    "UpdateBoardMeta": ("配置名称、业务域、路线、开单条件与配套只读工具", {"meta": "object"}),
    "ForgeSealedHandler": (
        "登记或更新步骤的连接器能力。spec 支持 mcp_sealed / http_declarative / python_isolated，声明 kind(capture|action)、parameters、credential_slot；可选 reads_slots(前序步骤ID列表)、input_bindings(参数来源映射 scope/slot_data/slot_files/proposal/const)、sync_receipt(同步写入免写reconcile)。HTTP 支持 method/headers/allowed_hosts/test/prod；Python 支持双参函数 (payload, ctx) 调 ctx.http / ctx.call_mcp / ctx.read_slot_file。",
        {"name": "string", "spec": "object"},
    ),
    "TestSealedHandler": (
        "使用测试凭证槽和样本 scope / proposal / slots / slot_files 实测联调并返回预览与回执",
        {"name": "string", "sample": "object"},
    ),
    "RunTemplateContractCheck": ("检查草稿和封印预演清单", {}),
    "DraftStarterSkill": ("起草当前模板配套的 SKILL.md", {"name": "string", "body": "string"}),
    "ListSealedLibrary": ("查看企业连接器里已沉淀的可复用工具", {"kind": "string"}),
    "SaveToSealedLibrary": (
        "把当前模板中已配置/测通的连接器能力保存到企业连接器，供其他模板复用",
        {"handler": "string", "library_name": "string", "title": "string", "description": "string"},
    ),
    "AdoptSealedLibraryTool": (
        "选用企业连接器或封印库能力，可绑定到指定 step，并用 input_bindings 选择业务入参来源",
        {"library_name": "string", "as_name": "string", "step": "string", "input_bindings": "object"},
    ),
}

CREDENTIAL_TOOLS = {
    "CheckCredentialSlot": (
        "只读检查指定环境(test|prod)的命名凭证槽是否已配置及已有字段名（绝不返回明文）",
        {"slot": "string", "environment": "string"},
    ),
    "RequestCredentialSlot": (
        "向管理员弹出安全的加密凭证录入卡（密钥直写加密库，不经过对话与模型）",
        {"slot": "string", "environment": "string", "keys": "array", "title": "string", "description": "string", "force": "boolean"},
    ),
}


def _tool(name, title, fields, call):
    properties = {k: {"type": v} for k, v in fields.items()}
    for arr_field in ("steps", "keys"):
        if arr_field in properties:
            properties[arr_field]["items"] = {"type": "string"}
    return InProcessTool(name, title, {"type": "object", "properties": properties}, call, auto_allow=True)


def discovery_tools(board, actor, sid):
    specs = dict(DISCOVERY)
    if getattr(board, "app", None) is not None and board.app.access.can_design_templates(actor):
        specs.update(ADMIN_DISCOVERY)
    return [
        _tool(name, title, fields, lambda args, n=name: board.card(actor, sid, n, args))
        for name, (title, fields) in specs.items()
    ]


def builder_tools(board, actor, sid, tid):
    board.templates.require_designer(actor)
    admin = board.templates.access.can_manage_connectors(actor)
    tools = [
        _tool(
            name,
            title,
            dict(fields, draft_no="integer"),
            lambda args, n=name: operate(board.templates, actor, tid, n, args, editor="assistant"),
        )
        for name, (title, fields) in BUILDER.items()
        if admin or name not in {"ForgeSealedHandler", "TestSealedHandler", "SaveToSealedLibrary"}
    ]
    if not admin:
        return tools
    tools.append(
        _tool(
            "CheckCredentialSlot",
            CREDENTIAL_TOOLS["CheckCredentialSlot"][0],
            CREDENTIAL_TOOLS["CheckCredentialSlot"][1],
            lambda args: board.check_credential_slot(
                actor, args.get("slot", ""), args.get("environment") or "test"
            ),
        )
    )
    tools.append(
        _tool(
            "RequestCredentialSlot",
            CREDENTIAL_TOOLS["RequestCredentialSlot"][0],
            CREDENTIAL_TOOLS["RequestCredentialSlot"][1],
            lambda args: board.request_credential_card(
                actor,
                sid,
                slot=args.get("slot", ""),
                environment=args.get("environment") or "test",
                keys=args.get("keys"),
                title=args.get("title") or "",
                description=args.get("description") or "",
                force=bool(args.get("force")),
            ),
        )
    )
    return tools
