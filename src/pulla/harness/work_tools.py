"""Tool schemas shared by native, Docker and built-in model loops."""

from pulla.harness.runtime import InProcessTool
from pulla.templates.board import operate

DISCOVERY = {
    "ListWorkTemplates": ("按业务关键词、标签、领域或 kind 查可用模板，每页20条", {"query": "string", "offset": "integer"}),
    "ListAvailableActions": ("查询当前工单可操作步骤及本对话的开办清单，目标变化或遇到阻塞时先调用", {}),
    "ProposeWorkAction": ("仅提议，必须等本人点击。只需当前成果时用 finish + after_step；给已有查看权限的同事发送本人归档链接用 handoff + recipient 账号、kind 和 order_id。",
                          {"action": "string", "reason": "string", "after_step": "string", "recipient": "string",
                           "kind": "string", "order_id": "string", "revision": "integer"}),
    "OpenWork": (
        "每笔新业务独立排队开单，补充旧草稿必须带该笔最新 card_id。用返回的 queue 核对有效草稿和已开单编号，未确认开单不能称已提交。kind 必须填 ListWorkTemplates 返回的 kind 标识（不是中文标题）；route 与 goal 均为可选标识 ID，留空即默认完整路线，切勿填自然语言。信息不全也可随时调用，根据 missing_fields 追问，ready 后请本人确认开单。",
        {
            "card_id": "string",
            "workspace_files": {"type": "array", "description": "本笔关联的本会话文件相对路径，须有明确对应依据，不会自动归档"},
            "kind": {"type": "string", "description": "模板标识 kind（来自 ListWorkTemplates 的 kind 字段，如 general，不是中文标题）"},
            "intent": {"type": "string", "description": "本次办理的中文业务意图描述"},
            "scope": {"type": "object", "description": "开单表单字段对象（按模板 opening_fields 的 name 填写）"},
            "route": {"type": "string", "description": "可选，路线 ID（留空默认第一条路线）"},
            "goal": {"type": "string", "description": "可选，终点路线 ID 或可停靠步骤 ID（留空默认走完整路线；切勿填自然语言）"},
            "continues": {"type": "string", "description": "仅用于另开关联新单。续办进行中的原单请用 SearchWorkLedger(scope=mine)"},
            "continues_kind": "string",
            "allow_new_from_active": {"type": "boolean", "description": "仅当用户明确要求基于本人进行中的原单另开一张新单时传 true（默认 false）"},
        },
    ),
    "SearchWorkLedger": (
        "找未交、在办、续办原单必须传 scope=mine 查本人在办摘要和直达链接。scope=enterprise（默认）只查可见的归档。",
        {"query": "string", "domain": "string", "kind": "string", "scope": "string", "offset": "integer"},
    ),
    "ImportArchivedFiles": (
        "把明确选定的多张归档原件复制到本会话 imports/。每批最多20张、合计64 MiB，按返回路径读取，逐张核对未导入项。无需猜测哈希。",
        {"orders": {"type": "array", "minItems": 1, "maxItems": 20,
                    "items": {"type": "object", "required": ["kind", "order_id"],
                              "properties": {"kind": {"type": "string"}, "order_id": {"type": "string"},
                                             "revision": {"type": "integer"}, "step": {"type": "string"}}}}},
    ),
    "ReadArchivedWork": (
        "用 SearchWorkLedger 同一条结果的 kind 和 order_id 读取一张归档。需要原件时传 copy_files=true，可选 revision 或 step。多张请用 ImportArchivedFiles",
        {
            "kind": "string",
            "order_id": "string",
            "step": "string",
            "revision": "integer",
            "copy_files": {"type": "boolean", "description": "传 true 时单次调用直接将该归档有效线上（或指定 step）的留档原件复制到本会话 imports/，并返回 imported_files"},
            "copy_sha256": "string",
        },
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
        '原子级一次性声明或更新整块工单模板草稿（首次设计或整体重构首选）。board 含 title,kind,domain,trigger_hint,opening_fields,slots(每个步骤含id,label,description,kind,optional,stoppable,expected_files(delivery/capture/action 必填；sub_order 不填。接收任意原始材料时填 ["any_file"]，不要硬编 ["materials"]；需限定格式或文件名时每项必交、项内用 | 任选其一，如["*.xlsx|*.csv","说明.md"]，不使用泛匹配*),handler,skill,sub_kind(已发布子模板),sub_route,sub_scope_map(子字段到本单字段或intent的映射)),routes(每条含id,label,steps,confirm),goals',
        {"board": "object"},
    ),
    "UpsertLamp": (
        '在选定路线新增或局部微调单个步骤。lamp 含 id,label,description,kind,optional,stoppable,expected_files(delivery/capture/action 必填；sub_order 不填。接收任意原始材料时填 ["any_file"]，不要硬编 ["materials"]；需限定格式或文件名时每项必交、项内用 | 任选其一，如["*.xlsx|*.csv","说明.md"]，不使用泛匹配*),handler,skill,sub_kind,sub_route,sub_scope_map',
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
        "选用企业连接器或封印库能力，可绑定到指定 step，并用 input_bindings 按参数名映射来源，例如 {\"参数名\":{\"from\":\"scope\",\"key\":\"开单字段名\"}}",
        {"library_name": "string", "as_name": "string", "step": "string", "input_bindings": "object"},
    ),
}

CONNECTOR_TOOLS = {
    "ListEnterpriseConnectors": ("查找正式系统、凭证字段状态、公共模块摘要和已试跑能力", {"query": "string", "slug": "string"}),
    "UpsertEnterpriseConnector": ("建立或更新正式系统。仅声明凭证字段名，公共登录或签名函数放 common_source", {
        "slug": "string", "name": "string", "description": "string", "base_url_test": "string", "base_url_prod": "string",
        "allowed_hosts": "array", "credential_fields": "array", "personal_credential_fields": "array",
        "allow_insecure_http": "boolean", "skip_tls_verify": "boolean", "common_source": "string"}),
    "RegisterConnectorMcpSource": ("登记并同步连接器专用 MCP 源。鉴权用 auth_schema 的 key/header 映射和 connector_slug 选择系统", {
        "name": "string", "title": "string", "transport": "string", "url": "string", "command": "string", "args": "array",
        "headers": "object", "auth_schema": "array", "allow_insecure_http": "boolean", "skip_tls_verify": "boolean",
        "connector_slug": "string"}),
    "SaveConnectorCapability": ("保存正式能力。kind 为 capture/action。HTTP 用 endpoint，MCP 用 service + capture/execute，Python 用 source", {
        "connector_slug": "string", "name": "string", "title": "string", "description": "string", "kind": "string",
        "driver": "string", "default_output_file": "string", "param_schema": "array", "spec": "object", "timeout_seconds": "integer"}),
    "TestConnectorCapability": ("使用测试凭证和样例参数真实运行。查看脱敏请求、回执及脚本日志", {
        "connector_slug": "string", "name": "string", "parameters": "object"}),
    "BindConnectorCapability": ("把已试跑能力绑定到当前模板步骤，需提供刚读取的草稿版本。input_bindings 按参数名映射，from 取 scope、proposal、slot_files 或 const", {
        "connector_slug": "string", "capability_name": "string", "step": "string", "input_bindings": "object", "draft_no": "integer"}),
}

CREDENTIAL_TOOLS = {
    "CheckCredentialSlot": (
        "只读检查指定环境(test|prod)的命名凭证槽是否已配置及已有字段名（绝不返回明文）",
        {"connector_slug": "string", "slot": "string", "environment": "string"},
    ),
    "RequestCredentialSlot": (
        "向管理员弹出安全的加密凭证录入卡（密钥直写加密库，不经过对话与模型）",
        {"connector_slug": "string", "slot": "string", "environment": "string", "keys": "array", "title": "string", "description": "string", "force": "boolean"},
    ),
}


REQUIRED_TOOL_ARGS = {
    "OpenWork": ["kind", "intent"],
    "ProposeWorkAction": ["action"],
    "ReadArchivedWork": ["kind", "order_id"],
    "ImportArchivedFiles": ["orders"],
    "ProposeTemplateDesign": ["title"],
    "ReadBoardMaterial": ["sha256"],
    "ApplyLampBoard": ["board"],
    "UpsertLamp": ["lamp"],
    "ReorderLamps": ["route", "steps"],
    "RemoveLamp": ["step"],
    "UpdateBoardMeta": ["meta"],
    "ForgeSealedHandler": ["name", "spec"],
    "TestSealedHandler": ["name"],
    "DraftStarterSkill": ["name", "body"],
    "SaveToSealedLibrary": ["handler", "library_name"],
    "AdoptSealedLibraryTool": ["library_name"],
    "UpsertEnterpriseConnector": ["slug"],
    "RegisterConnectorMcpSource": ["name", "transport"],
    "SaveConnectorCapability": ["connector_slug", "name", "kind", "driver", "default_output_file", "spec"],
    "TestConnectorCapability": ["connector_slug", "name"],
    "BindConnectorCapability": ["connector_slug", "capability_name", "step", "draft_no"],
}

DRAFT_MUTATING_TOOLS = frozenset({
    "ApplyLampBoard",
    "UpsertLamp",
    "ReorderLamps",
    "RemoveLamp",
    "UpdateBoardMeta",
    "ForgeSealedHandler",
    "DraftStarterSkill",
    "AdoptSealedLibraryTool",
})


def _tool(name, title, fields, call):
    properties = {
        k: (dict(v) if isinstance(v, dict) else {"type": v})
        for k, v in fields.items()
    }
    for key, prop in properties.items():
        if prop["type"] == "array" and "items" not in prop:
            prop["items"] = {"type": "object" if key in {"auth_schema", "param_schema"} else "string"}
    schema = {"type": "object", "properties": properties}
    if name in REQUIRED_TOOL_ARGS:
        schema["required"] = REQUIRED_TOOL_ARGS[name]
    return InProcessTool(name, title, schema, call, auto_allow=True)


def discovery_tools(board, actor, sid, *, turn_id=None, intended_kind=None):
    specs = dict(DISCOVERY)
    if getattr(board, "app", None) is not None and board.app.access.can_design_templates(actor):
        specs.update(ADMIN_DISCOVERY)
    def invoke(name, args):
        if name in {"OpenWork", "SearchWorkLedger", "ImportArchivedFiles"} and turn_id:
            return board.card(actor, sid, name, args, turn_id=turn_id, intended_kind=intended_kind)
        return board.card(actor, sid, name, args)
    return [_tool(name, title, fields, lambda args, n=name: invoke(n, args)) for name, (title, fields) in specs.items()]


def builder_tools(board, actor, sid, tid):
    board.templates.require_designer(actor)
    admin = board.templates.access.can_manage_connectors(actor)
    tools = [
        _tool(
            name,
            title,
            (dict(fields, draft_no={"type": "integer", "description": "可选：刚读取的草稿修订号，防止覆盖他人并发修改"})
             if name in DRAFT_MUTATING_TOOLS else fields),
            lambda args, n=name: operate(board.templates, actor, tid, n, args, editor="assistant"),
        )
        for name, (title, fields) in BUILDER.items()
        if admin or name not in {"ForgeSealedHandler", "TestSealedHandler", "SaveToSealedLibrary"}
    ]
    if not admin:
        return tools
    tools.extend(connector_tools(board, actor, sid, tid))
    return tools


def connector_tools(board, actor, sid, tid=None):
    from pulla.work.errors import Missing

    templates = board.templates
    if not templates.access.can_manage_connectors(actor):
        return []
    directory = templates.connectors

    def describe(system):
        return {k: system[k] for k in ("id", "slug", "name", "description", "allowed_hosts", "base_url_test", "base_url_prod",
                                        "allow_insecure_http", "skip_tls_verify", "credential_fields", "personal_credential_fields",
                                        "credentials")} | {
            "personal_credentials": directory._status(system, actor=actor),
            "common_source": {"lines": len(system["common_source"].splitlines())},
            "capabilities": [directory.public_tool(c) for c in system["capabilities"]]}

    def call(name, args):
        templates.access.require_connector_admin(actor)
        if tid:
            templates.require_designer(actor)
        session = board.sessions.store.get(actor, sid)
        if (session.get("builder_id") != tid if tid else session.get("source") != "connector_studio"):
            raise ValueError("工具仅适用于当前接入或模板设计会话")
        fields = (CONNECTOR_TOOLS | CREDENTIAL_TOOLS)[name][1]
        if set(args) - fields.keys():
            raise ValueError("参数包含未声明字段，请通过安全表单录入凭证")
        missing = set(REQUIRED_TOOL_ARGS.get(name, [])) - args.keys()
        if missing:
            raise ValueError("缺少参数：" + ", ".join(sorted(missing)))
        slug = args.get("connector_slug") or args.get("slug")
        cid = None
        if slug:
            try:
                cid = directory.resolve(slug=slug)
            except Missing:
                if name != "UpsertEnterpriseConnector":
                    raise
        if name == "ListEnterpriseConnectors":
            if cid:
                return describe(directory.get(cid))
            rows = directory.design_catalogue()["connectors"]
            query = str(args.get("query", "")).casefold()
            return {"connectors": [describe(directory.get(s["id"])) for s in rows if query in (s["name"] + s["slug"]).casefold()]}
        if name == "RegisterConnectorMcpSource":
            return board.app.mcp.register_connector_source(actor, args, directory=directory)
        if name in CREDENTIAL_TOOLS:
            system = directory.get(cid) if cid else {}
            slot = system.get("credential_slot") or args.get("slot", "")
            env = args.get("environment") or "test"
            if name == "CheckCredentialSlot":
                result = board.check_credential_slot(actor, slot, env)
                if system:
                    result["configured"] = system["credentials"][env]["configured"]
                return result
            keys = system.get("credential_fields") if system else args.get("keys")
            if system and not keys:
                raise ValueError("请先在系统中声明共享凭证字段；个人凭证由本人在我的设置中填写")
            return board.request_credential_card(actor, sid, slot=slot, environment=env, keys=keys, title=args.get("title", ""),
                                                 description=args.get("description", ""), force=args.get("force") is True)
        if name == "UpsertEnterpriseConnector":
            system = directory.save_system(actor, args, cid)
            cid = system["id"]
            result = describe(system)
        elif not cid:
            raise ValueError("请指定 connector_slug")
        elif name == "SaveConnectorCapability":
            body = dict(args)
            if "timeout_seconds" in args:
                body["spec"] = {**args.get("spec", {}), "timeout_seconds": args["timeout_seconds"]}
            result = directory.public_tool(directory.save_cap(actor, cid, body))
        elif name == "TestConnectorCapability":
            requests, diagnostics = [], {}
            try:
                result = directory.test(cid, args["name"], args.get("parameters", {}), actor=actor,
                                        requests=requests, diagnostics=diagnostics)
            except ValueError as exc:
                result = {"ok": False, "error": str(exc), "request_preview": requests, **diagnostics}
        else:
            system = directory.get(cid)
            tool = next((t for t in system["capabilities"] if t["name"] == slug + "." + args["capability_name"].removeprefix(slug + ".")), None)
            if not tool or not tool["verified_at"]:
                raise ValueError("请先成功试跑目标能力")
            return operate(templates, actor, tid, "BindConnectorCapability", {**args, "library_name": tool["name"]}, editor="assistant")
        if not tid:
            board.sessions.store.focus_connector(actor, sid, cid, result.get("name") if name == "UpsertEnterpriseConnector" else None)
        return result

    return [_tool(name, title, fields, lambda args, n=name: call(n, args))
            for name, (title, fields) in (CONNECTOR_TOOLS | CREDENTIAL_TOOLS).items()
            if tid or name != "BindConnectorCapability"]
