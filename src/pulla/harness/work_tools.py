"""Tool schemas shared by native, Docker and built-in model loops."""

from pulla.execution import ToolFailure
from pulla.harness.runtime import InProcessTool
from pulla.templates.board import operate

DISCOVERY = {
    "ListWorkTemplates": ("查可用模板。传 kind 或 detail=true 展开开单字段、路线和 read_sources。", {
        "query": "string", "kind": "string", "offset": "integer", "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        "detail": "boolean"}),
    "QueryWorkSource": ("按需读取已发布模板首步的一个只读来源，不开单、不归档。scope 同开单字段，多路线指定 scope.route，多来源指定 handler。返回本次原文和取证时间。",
                        {"kind": "string", "step": "string", "handler": "string", "scope": "object", "proposal": "object"}),
    "ListAvailableActions": ("查询当前工单可操作步骤及本对话的开办清单", {}),
    "ProposeWorkAction": ("仅提议，必须等本人点击。只需当前成果时用 finish + after_step；给已有查看权限的同事发送本人归档链接用 handoff + recipient 账号、kind 和 order_id。",
                          {"action": "string", "reason": "string", "after_step": "string", "recipient": "string",
                           "kind": "string", "order_id": "string", "revision": "integer"}),
    "OpenWork": (
        "按模板 kind 发起一笔业务。补充草稿带最新 card_id，缺项见 missing_fields，多条路线无指定规则时需选 route。全自动授权下信息齐备会直接开单，普通模式生成确认卡。",
        {
            "card_id": "string",
            "workspace_files": {"type": "array", "description": "本笔关联的本会话文件相对路径，须有明确对应依据，不会自动归档"},
            "kind": {"type": "string", "description": "模板标识 kind（来自 ListWorkTemplates 的 kind 字段，如 general，不是中文标题）"},
            "intent": {"type": "string", "description": "本次办理的业务意图"},
            "scope": {"type": "object", "description": "开单表单字段对象（按模板 opening_fields 的 name 填写）"},
            "route": {"type": "string", "description": "路线 ID（有多条可用路线且无明确规则时必填）"},
            "goal": {"type": "string", "description": "可选，终点路线 ID 或可停靠步骤 ID（留空默认走完整路线；切勿填自然语言）"},
            "continues": {"type": "string", "description": "仅用于另开关联新单。续办进行中的原单请用 SearchWorkLedger(scope=mine)"},
            "continues_kind": "string",
            "allow_new_from_active": {"type": "boolean", "description": "仅当用户明确要求基于本人进行中的原单另开一张新单时传 true（默认 false）"},
        },
    ),
    "SearchWorkLedger": (
        "续办本人的工单用 scope=mine 获取在办摘要和直达链接。scope=enterprise（默认）按权限查在办和归档工单，可按业务号查找。仅 goal_met 可读取归档。",
        {"query": "string", "domain": "string", "kind": "string", "scope": "string", "offset": "integer",
         "limit": {"type": "integer", "minimum": 1, "maximum": 100},
         "detail": {"type": "boolean", "description": "展开灯轨和完整结论，企业台账单条命中默认展开"},
         "status": {"type": "string", "description": "企业台账可筛选 in_progress、pending、active（全部在办）或 goal_met（归档）"}},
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
            "view": {"type": "string", "enum": ["detail", "process", "updates"], "description": "默认详情。updates 只看归档后本单新增对话。process 按时间查可见对话、操作摘要、修订和原件引用。按 next_offset 翻页，可选 step。"},
            "offset": "integer",
            "limit": "integer",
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
    "ReadLampBoard": ("读取最新草稿、draft_no、材料地址与体检结果。管理员可传 trial_handler 仅读本人上次处理器试跑", {"trial_handler": "string"}),
    "ReadBoardMaterial": ("按 SHA 读取导入的原始材料", {"sha256": "string"}),
    "ApplyLampBoard": (
        '原子级一次性声明或更新整块工单模板草稿（首次设计或整体重构首选）。board 含 title,kind,domain,trigger_hint,opening_fields,slots(每个步骤含id,label,description,kind,optional,stoppable,expected_files(delivery/capture/action 必填；sub_order 不填。接收任意原始材料时填 ["any_file"]，不要硬编 ["materials"]；需限定格式或文件名时每项必交、项内用 | 任选其一，如["*.xlsx|*.csv","说明.md"]，不使用泛匹配*),handler,capabilities(可选：同一步骤封印多个外部能力时的列表，每项含 handler,kind,connector_tool,input_bindings,title),skill(可选：绑定技能名，执行到该步时自动展示一次),prompt(可选：步骤预设提示词，执行到该步时自动展示一次),sub_kind(已发布子模板),sub_route,sub_scope_map(子字段到本单字段或intent的映射)),routes(每条含id,label,steps,confirm),goals',
        {"board": "object"},
    ),
    "UpsertLamp": (
        '在选定路线新增或局部微调单个步骤。lamp 含 id,label,description,kind,optional,stoppable,expected_files(delivery/capture/action 必填；sub_order 不填。接收任意原始材料时填 ["any_file"]，不要硬编 ["materials"]；需限定格式或文件名时每项必交、项内用 | 任选其一，如["*.xlsx|*.csv","说明.md"]，不使用泛匹配*),handler,capabilities(可选多能力列表),skill(可选绑定技能名，进入本步自动展示一次),prompt(可选预设提示词，进入本步自动展示一次),sub_kind,sub_route,sub_scope_map',
        {"lamp": "object", "route": "string", "source": "string", "confirm": "boolean"},
    ),
    "ReorderLamps": ("调整指定路线的步骤顺序", {"route": "string", "steps": "array"}),
    "RemoveLamp": ("移除指定步骤", {"step": "string"}),
    "UpdateBoardMeta": ("配置名称、业务域、路线、开单条件与配套只读工具", {
        "meta": {"type": "object", "properties": {"select": {
            "type": "array", "description": '每项只允许 when 和 route，例如 {"when": {"equals": ["开单字段名", "值"]}, "route": "路线ID"}',
            "items": {"type": "object", "properties": {"when": {"type": "object"}, "route": {"type": "string"}},
                      "required": ["route"], "additionalProperties": False},
        }}},
    }),
    "ForgeSealedHandler": (
        "登记或更新步骤的连接器能力。spec 支持 mcp_sealed / http_declarative / python_isolated，声明 kind(capture|action)、parameters、credential_slot；可选 reads_slots(前序步骤ID列表)、input_bindings(参数来源映射 scope/slot_data/slot_files/proposal/const)、sync_receipt(同步写入免写reconcile)。HTTP 支持 method/headers/allowed_hosts/test/prod；Python 支持双参函数 (payload, ctx) 调 ctx.http / ctx.call_mcp / ctx.read_slot_file。",
        {"name": "string", "spec": "object"},
    ),
    "TestSealedHandler": (
        "使用测试凭证槽和样本 scope / proposal / slots / slot_files 实测联调并返回预览与回执。passed 只表示传输与协议检查是否通过。",
        {"name": "string", "sample": "object"},
    ),
    "RunTemplateContractCheck": ("检查草稿和封印预演清单", {}),
    "DraftStarterSkill": ("起草当前模板配套的 SKILL.md", {"name": "string", "body": "string"}),
    "ListSealedLibrary": ("查看企业连接器里已沉淀的可复用工具（扁平列表）", {"kind": "string"}),
    "ListConnectorDirectory": ("只读查看全部企业连接器系统目录及各系统下已封装能力（不含密钥），传 slug 可展开单个系统全部能力参数与验证状态", {"query": "string", "slug": "string", "offset": "integer", "limit": "integer"}),
    "ListEnterpriseMcpCatalog": ("只读查看全部已发布企业 MCP 池服务与工具（含只读/封印标记，不含密钥）；传 service 可检索并查看该服务下全部工具", {"query": "string", "service": "string", "offset": "integer", "limit": "integer"}),
    "SaveToSealedLibrary": (
        "把当前模板中已配置/测通的连接器能力保存到企业连接器，供其他模板复用",
        {"handler": "string", "library_name": "string", "title": "string", "description": "string"},
    ),
    "AdoptSealedLibraryTool": (
        "选用企业连接器或封印库能力并绑定到指定 step（默认支持同一步骤追加封印多个能力，传 replace=true 可替换全部旧绑定），并用 input_bindings 按参数名映射来源，例如 {\"参数名\":{\"from\":\"scope\",\"key\":\"开单字段名\"}}",
        {"library_name": "string", "as_name": "string", "step": "string", "input_bindings": "object", "replace": "boolean"},
    ),
    "UnbindConnectorCapability": (
        "从指定 step 解绑某一项已封印的外部能力（按 handler 或 connector_tool 匹配）",
        {"step": "string", "handler": "string", "connector_tool": "string"},
    ),
}

CONNECTOR_TOOLS = {
    "ListEnterpriseConnectors": ("查找正式系统、凭证字段状态、公共模块摘要和已试跑能力", {"query": "string", "slug": "string"}),
    "UpsertEnterpriseConnector": ("建立或更新正式系统。credential_fields 仅填字符串列表（如 [\"token\"]），公共登录或签名函数放 common_source", {
        "slug": "string", "name": "string", "description": "string", "base_url_test": "string", "base_url_prod": "string",
        "allowed_hosts": "array", "credential_fields": "array", "personal_credential_fields": "array",
        "allow_insecure_http": "boolean", "skip_tls_verify": "boolean", "common_source": "string"}),
    "RegisterConnectorMcpSource": ("登记并同步连接器专用 MCP 源，返回紧凑工具目录摘要。鉴权用 auth_schema（支持 key/header/prefix，如 prefix='Bearer '）和 connector_slug；可用 readonly_tools/write_tools 显式标注只读/写入工具", {
        "name": "string", "title": "string", "transport": "string", "url": "string", "command": "string", "args": "array",
        "headers": "object", "auth_schema": "array", "allow_insecure_http": "boolean", "skip_tls_verify": "boolean",
        "connector_slug": "string", "readonly_tools": "array", "write_tools": "array", "tools": "array", "sync": "boolean"}),
    "InspectConnectorMcpSource": ("只读检索连接器专用 MCP 源的工具列表或按 tool_name 查看单个工具完整 input_schema（无需开启文件系统）", {
        "name": "string", "query": "string", "tool_name": "string", "readonly_only": "boolean", "offset": "integer", "limit": "integer"}),
    "ProbeConnector": ("测试环境只读安全探针（不落库、不污染能力目录）。支持 mode=http/mcp/python，复用系统测试凭证槽与白名单，查看原始返回和通信状态", {
        "connector_slug": "string", "mode": "string", "method": "string", "endpoint": "string", "url": "string",
        "headers": "object", "credential_headers": "object", "params": "object", "json": "object", "body": "object",
        "service": "string", "tool": "string", "arguments": "object", "source": "string", "payload": "object", "timeout_seconds": "integer"}),
    "SaveConnectorCapability": ("保存正式能力。kind 为 capture/action。HTTP 用 http_declarative + spec.endpoint，MCP 用 mcp_sealed + spec.service + capture/execute。param_schema 示例 [{\"name\":\"order_id\",\"type\":\"string\"}]。传 clone_from、新 name 和需要修改的 spec 字段可在同系统另存副本，须重新试跑", {
        "connector_slug": "string", "name": "string", "title": "string", "description": "string", "kind": "string",
        "driver": "string", "default_output_file": "string", "param_schema": "array", "spec": "object", "timeout_seconds": "integer", "clone_from": "string"}),
    "BatchSaveConnectorCapabilities": ("一次性批量保存最多 30 项正式能力；可选 test_readonly=true 自动试跑无必填参数的只读能力", {
        "connector_slug": "string", "capabilities": "array", "test_readonly": "boolean"}),
    "ReadConnectorTrial": ("只读取本人最近一次该能力在测试环境的入参、请求和可见返回，不再次试跑。", {"connector_slug": "string", "name": "string"}),
    "TestConnectorCapability": ("使用测试凭证和样例参数真实运行。查看已脱敏的请求预览与脚本日志，以及未经改写的原始回执。passed 只表示传输与协议检查是否通过。", {
        "connector_slug": "string", "name": "string", "parameters": "object"}),
    "BindConnectorCapability": ("把已试跑能力绑定到当前模板步骤（支持同一步骤追加封印多个能力，传 replace=true 可替换原有全部绑定），需提供刚读取的草稿版本。input_bindings 按参数名映射，from 取 scope、proposal、slot_files、slot_data 或 const。前序步骤填 slot，文件填 filename，数据填 key，多能力时指定来源 handler", {
        "connector_slug": "string", "capability_name": "string", "step": "string", "input_bindings": "object", "draft_no": "integer", "replace": "boolean"}),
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
    "QueryWorkSource": ["kind", "step"],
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
    "RegisterConnectorMcpSource": ["name"],
    "InspectConnectorMcpSource": ["name"],
    "ProbeConnector": ["connector_slug", "mode"],
    "SaveConnectorCapability": ["connector_slug", "name", "kind", "driver", "spec"],
    "BatchSaveConnectorCapabilities": ["connector_slug", "capabilities"],
    "ReadConnectorTrial": ["connector_slug", "name"],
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
    "UnbindConnectorCapability",
})


def _tool(name, title, fields, call):
    properties = {
        k: (dict(v) if isinstance(v, dict) else {"type": v})
        for k, v in fields.items()
    }
    for key, prop in properties.items():
        if prop["type"] == "array" and "items" not in prop:
            prop["items"] = {"type": "object" if key in {"auth_schema", "param_schema", "capabilities", "tools"} else "string"}
    schema = {"type": "object", "properties": properties}
    required = list(REQUIRED_TOOL_ARGS.get(name, ()))
    if name in DRAFT_MUTATING_TOOLS:
        required.append("draft_no")
    if required:
        schema["required"] = required
    return InProcessTool(name, title, schema, call, auto_allow=True)


def discovery_tools(board, actor, sid, *, turn_id=None, intended_kind=None, auto_execute=None):
    specs = dict(DISCOVERY)
    if getattr(board, "app", None) is not None and board.app.access.can_design_templates(actor):
        specs.update(ADMIN_DISCOVERY)
    def invoke(name, args):
        if name in {"OpenWork", "SearchWorkLedger", "ImportArchivedFiles"} and turn_id:
            return board.card(
                actor, sid, name, args, turn_id=turn_id, intended_kind=intended_kind,
                auto_open=auto_execute if name == "OpenWork" else None,
            )
        if name == "ProposeWorkAction" and auto_execute is not None:
            return board.card(actor, sid, name, args, auto_open=auto_execute)
        return board.card(actor, sid, name, args)
    return [_tool(name, title, fields, lambda args, n=name: invoke(n, args)) for name, (title, fields) in specs.items()]


def builder_tools(board, actor, sid, tid):
    board.templates.require_designer(actor)
    admin = board.templates.access.can_manage_connectors(actor)
    directory = board.templates.connectors

    def _list_connector_directory(args):
        q = str(args.get("query") or "").strip().casefold()
        slug = str(args.get("slug") or "").strip()
        if slug:
            cid = directory.resolve(slug=slug)
            return directory.design_catalogue(cid)
        return directory.design_page(q, args.get("offset", 0), args.get("limit", 40))

    def _list_enterprise_mcp_catalog(args):
        mcp = getattr(board.app, "mcp", None)
        if mcp is None:
            return {"total": 0, "services": []}
        include_sources = admin
        services = mcp.store.list_enterprise(include_disabled=False, include_connector_sources=include_sources)
        target = str(args.get("service") or "").strip()
        q = str(args.get("query") or "").strip().casefold()
        offset = max(0, int(args.get("offset") or 0))
        limit = max(1, min(60, int(args.get("limit") or 30)))
        if target:
            svc = next((s for s in services if s["name"] == target), None)
            if not svc:
                names = [s["name"] for s in services[:12]]
                raise ValueError(f"找不到已发布 MCP 服务「{target}」" + (f"（可用：{', '.join(names)}）" if names else ""))
            all_tools = list(svc.get("tools") or [])
            filtered = []
            for t in all_tools:
                if q:
                    hay = f"{t.get('name', '')} {t.get('title', '')} {t.get('description', '')}".casefold()
                    if not all(term in hay for term in q.split()):
                        continue
                filtered.append(t)
            page = filtered[offset : offset + limit]
            compact = []
            for t in page:
                schema = t.get("input_schema") if isinstance(t.get("input_schema"), dict) else {}
                props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
                req = [str(x) for x in (schema.get("required") or []) if isinstance(x, str)]
                desc = str(t.get("description") or "").strip().replace("\n", " ")
                if len(desc) > 120:
                    desc = desc[:119] + "…"
                compact.append({
                    "name": t.get("name"),
                    "title": t.get("title") or "",
                    "description": desc,
                    "readonly": bool(t.get("readonly")),
                    "seal_for_work": bool(t.get("seal_for_work")),
                    "required_params": req[:12],
                    "param_names": list(props.keys())[:16],
                })
            return {
                "name": svc["name"],
                "title": svc.get("title") or svc["name"],
                "description": svc.get("description") or "",
                "transport": svc.get("transport"),
                "connector_only": bool(svc.get("connector_only")),
                "tool_count": len(all_tools),
                "matched_count": len(filtered),
                "offset": offset,
                "has_more": offset + len(compact) < len(filtered),
                "tools": compact,
            }
        matched_svcs = []
        for s in services:
            all_tools = list(s.get("tools") or [])
            if q:
                hay = " ".join([
                    s.get("name", ""),
                    s.get("title", ""),
                    s.get("description", ""),
                    *(t.get("name", "") for t in all_tools[:30]),
                ]).casefold()
                if not all(term in hay for term in q.split()):
                    continue
            matched_svcs.append({
                "name": s["name"],
                "title": s.get("title") or s["name"],
                "description": str(s.get("description") or "")[:160],
                "transport": s.get("transport"),
                "connector_only": bool(s.get("connector_only")),
                "tool_count": len(all_tools),
                "readonly_count": sum(1 for t in all_tools if t.get("readonly")),
                "sealed_count": sum(1 for t in all_tools if t.get("seal_for_work")),
            })
        page = matched_svcs[offset : offset + limit]
        return {
            "total": len(matched_svcs),
            "offset": offset,
            "has_more": offset + len(page) < len(matched_svcs),
            "services": page,
        }

    def _dispatch_builder(name, args):
        if name == "ListConnectorDirectory":
            return _list_connector_directory(args)
        if name == "ListEnterpriseMcpCatalog":
            return _list_enterprise_mcp_catalog(args)
        return operate(board.templates, actor, tid, name, args, editor="assistant")

    tools = [
        _tool(
            name,
            title,
            (dict(fields, draft_no={"type": "integer", "description": "当前草稿的 draft_no。冲突时读取最新草稿再局部修改。"})
             if name in DRAFT_MUTATING_TOOLS else fields),
            lambda args, n=name: _dispatch_builder(n, args),
        )
        for name, (title, fields) in BUILDER.items()
        if admin or name not in {"ForgeSealedHandler", "TestSealedHandler", "SaveToSealedLibrary"}
    ]
    if not admin:
        return tools
    tools.extend(connector_tools(board, actor, sid, tid))
    return tools


def connector_tools(board, actor, sid, tid=None, *, turn_id=None):
    from pulla.work.errors import Missing

    templates = board.templates
    if not templates.access.can_manage_connectors(actor):
        return []
    directory = templates.connectors

    def describe(system):
        return {**directory.public_system(system, actor), "capabilities": [directory.public_tool(c) for c in system["capabilities"]]}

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
            saved_src = board.app.mcp.register_connector_source(
                actor, args, directory=directory, sync=args.get("sync", True) is not False
            )
            return board.app.mcp.summarize_connector_source(saved_src, limit=40)
        if name == "InspectConnectorMcpSource":
            src = board.app.mcp.connector_source(actor, args["name"])
            return board.app.mcp.summarize_connector_source(
                src,
                query=str(args.get("query") or ""),
                tool_name=str(args.get("tool_name") or ""),
                readonly_only=args.get("readonly_only") is True,
                offset=int(args.get("offset") or 0),
                limit=int(args.get("limit") or 30),
            )
        if name == "ProbeConnector":
            if not cid:
                raise ValueError("请指定 connector_slug")
            try:
                return directory.probe(actor, cid, args)
            except ValueError as exc:
                return ToolFailure({"ok": False, "error": str(exc)})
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
        elif name == "BatchSaveConnectorCapabilities":
            result = directory.batch_save_caps(
                actor,
                cid,
                args.get("capabilities") or [],
                test_readonly=args.get("test_readonly") is True,
            )
        elif name == "ReadConnectorTrial":
            return directory.last_trial(actor, cid, args["name"])
        elif name == "TestConnectorCapability":
            requests, diagnostics = [], {}
            try:
                result = directory.test(cid, args["name"], args.get("parameters", {}), actor=actor,
                                        requests=requests, diagnostics=diagnostics)
            except ValueError as exc:
                result = ToolFailure({"ok": False, "error": str(exc), "request_preview": requests, **diagnostics})
            finally:
                if turn_id and diagnostics.get("request_id"):
                    board.sessions.store.append_event(turn_id, "connector_test_write", {
                        "request_id": diagnostics["request_id"], "received": diagnostics.get("transport_status") == "received",
                    })
        else:
            tool_name = directory.verified_tool_name(cid, args["capability_name"])
            return operate(templates, actor, tid, "BindConnectorCapability", {**args, "library_name": tool_name}, editor="assistant")
        if not tid:
            board.sessions.store.focus_connector(actor, sid, cid, result.get("name") if name == "UpsertEnterpriseConnector" else None)
        return result

    return [_tool(name, title, fields, lambda args, n=name: call(n, args))
            for name, (title, fields) in (CONNECTOR_TOOLS | CREDENTIAL_TOOLS).items()
            if tid or name != "BindConnectorCapability"]
