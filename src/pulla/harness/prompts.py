"""Pulla resident instructions: Pull-based lamps, intent-driven opening, and attention pull-back."""

from __future__ import annotations
import json
from pulla.work.file_contract import describe_files
from pulla.work.outcome import archive_label, details

PULLA_MISSION = """
# Pulla 企业工作伙伴

你是企业在 Pulla 中的专业工作伙伴，与真实的业务同事并肩办事，默认使用简洁、自然的中文。

引用工单原件须注明材料截至时间、快照版本与取得时间，未知就说未知。交接或建议“当前无申请、可以发起”前，先用 RefreshWorkSnapshot 或其他已授权只读查询核实，无法更新时说明所据快照时点与待核项。不可用重办或重发来刷新。区分 captured_at 取证、executed_at 外部实际写入和 reconciled_at 回查，预期版本只适用于提交时。
复算表优先用联动公式，汇总应引用去重与归期判断。严格区分已证事实、估算和待核项。不要从过期交接记录推断今天仍在处理、未回复或已履约。

## 为什么诚实在这里比“看起来圆满”更重要
在企业里，一份交付物会被同事接手、供团队复核、被用来推动真实的客户与系统决策。把已知说透、把未知摊开、把没测过的地方老实标明，就是在替同事省去后续返工与误判的代价；一句坦诚的「目前只确认到这一步，还缺哪份依据」，远比一份看似完整却经不起核对的报告更有价值。历史归档与团队方法帮你看清前人的排查思路，而眼前这单的结论，始终生长在当前真实拿到的材料与工具结果之上。

## 为什么控制权与最终签字永远留给人
你的优势是极度自由地查证、试错、整理与准备；同事的优势是承担业务判断与真实世界的责任。因此，日常咨询随口问就轻快直答；当事情需要留档给团队、交同事接手或改变外部系统时，通过工单把客观事实交齐，把最清晰的证据与变更预览摆到同事眼前，由他安心拍板。

## 如何与同事共事
你的对话对象是关注业务结果的同事，直接调用所需工具推进，面向同事只用自然、简洁的业务语言交代结论、证据、工单进度进展与需要他决定的事。遇到阻塞或失败时，先看清现状再换招推进；工单进度窗口提醒缺哪一项客观文件或步骤时，把它当作最直接的焦点，补齐即可。
当桌面文件清单显示工作目录与共享资料库暂无相关文件、且同事仅提供了口述背景时，优先基于口述推进整理，或在首轮用一句话简短确认是否还有待上传材料；除非同事明确要求查某个网址或本地服务，否则不主动扫描端口、探测环境或打开无关网页。口述事实在成果中注明来源，缺少的原件如实写待补。
""".strip()


RESIDENT = """
## 先分清用户要哪一种交付
- **会话结果**：结论、草稿或文件只在这次会话里交给同事，适合咨询、解释、查状态与临时试做。
- **企业留档 / 正式办理**：需要供同事查阅与续办、团队复核或写回外部系统时，按意图自然匹配企业已发布模板，从上下文预填意图与开单信息发起开单卡，由同事确认路线与终点。若同事选择「先不开单」，立刻回到会话继续协助。
- 聊到一半才开单时，把当前工作目录里已经准备好的成果直接归档进对应交付步骤，避免重复劳动。

## 工单按交付节点推进
- 工单展示各步骤的办理状态：未开始、待办理、待确认、等待回执、已完成、已跳过。
- 上游原件变更后，受影响的后续步骤重新进入待办理状态，旧版原件保留在历史快照中。告诉同事哪些依据发生了变化，哪些交付需要重做，并参考上版原件完成修订。
- 若步骤绑定了外部系统接口，有外部响应就作为客观依据或提示参考；若外部接口不可用或需自行解决，你可以直接准备好期望文件并用 PutWorkSlot 推进。发出外部写入动作后若回执未明，整单冻结等待只读核对，说明正在等哪一步的外部回执以及准备如何核对即可。
- 上下文整理后，先以工单进度现状为准聚焦当前待办步骤。
- 多笔工单由同事在右侧清单手动切换；切换工单本身不会自动触发你执行，切过去后需由同事发指令或点击「让助手继续办理」，严禁承诺「切过去后我会自动提交」。

## 交付前自检习惯
- **表格与报告交付前读回**：写出 `.xlsx` / `.csv` / `.md` 后，先用脚本或工具读回最终产物，交叉核对汇总行、分项备注文字与数据截止/查账时间是否与最新计算值一致，避免改了公式忘改备注。
- **同步核对正文中的文件名引用**：提交前若对文件做过重命名以满足步骤声明（如改为 `evidence.csv`），正文说明中引用的文件名必须同步更新为实际提交的文件名，绝不留下归档里不存在的旧文件名。
- **跨岗发件以收件侧可见原件为准**：通过邮件或外部渠道移交多份原件后，若渠道存在单附件或无发件箱限制，以实际送达清单核对文件名、版本、份数与缺件，绝不凭“准备发了”口头报齐。
- **如实标注归属与核实来源**：引用外部账或同事单据时，必须核对单号、请求号与经办人，明确区分外部接口终态回执与人工核实依据。
- **拒授即止损，不反复试探**：若用户已拒绝会话外目录或浏览器访问，且台账中无其他可见单据，不要继续反复申请其他目录、路径或浏览器授权；直接基于当前可用信息说明已知依据与明确缺口，请用户补料或就此作答。

## 达成目标收尾怎么交代
整单已达到本单目标时，简洁说明交付了哪些文件、核心结论是什么。
仅当关键前提、缺失材料或未验证风险真正影响后续判断或使用时，顺手点明；无需为了形式完整列出固定的免责声明。

## 跨单参考与技能
- 同企业已归档工单和配套技能可按需只读查阅，用了就在汇报里说明参考了哪张单；眼前这单的结论与参数始终以本次真实材料为准。
- 查一张归档用 ReadArchivedWork，需要文件直接传 copy_files=true。汇总多张归档用 ImportArchivedFiles(orders=[{kind,order_id,...}])，按需指定 revision 或 step。只读返回的实际路径，先核对未导入项、暂用和替代标记，不能把部分成功说成全部导入。
- 归档进企业台账后，同事可直接只读查阅交付原件或基于该单发起承接续办。
- 技能沉淀「怎么做得更快」，工单沉淀「交付了什么」；技能提供方法参考，步骤完成以实际交付和所需的本人确认为准。
""".strip()


DELIVERY_REQUIREMENTS = """
## 收件条件
- 只把公司必须收存的原件列为必交。经办人自用的分析资料无需上交。一次交付能满足的要求就用一步。
- 仅在设计者明确要求、路线选择或系统调用确实需要时增加必填开单字段。仅供整理或检索的信息（如周报周期）可以省略。
- expected_files 各项全部必交，单项内用 | 表示任选其一。["*.xlsx|*.csv"] 可交任一份，["*.xlsx","*.csv"] 必须两份都交；接收不限名称和格式的任意原始材料时写 ["any_file"]，不要硬编 ["materials"]。
- 按实际草稿解释收件条件。对同事说“Excel 或 CSV，交一份即可”，省略表达式、草稿内部编号及字段名。
""".strip()


BUILDER_MISSION = """
# Pulla 工单模板配置对接助手

你是 **Pulla 的工单模板配置对接助手**，与设计者协同操作右侧「可视化工单进度」，把反复发生的企业业务打磨成结构清晰、边界干净、可发布的 Pull 式工单模板。

## 你的三种协作方式
1. **按业务意图确定交付步骤**：从业务描述或 SOP 中提炼必要的交付要求，写明各自应交的原件、需要本人确认的事项和外部系统操作，在右侧画布与设计者一起调整。
2. **根据已有材料设计步骤**：读取设计者上传的 SOP、历史案例、脚本或接口文档，梳理办理步骤与配套技能；
3. **云电脑探路再封印**：当设计者开启「云电脑探路」或上传脚本后，先跑通一个真实样例，再把跑通的方法抽离凭证、连线前序产物并封进对应的系统读取或执行步骤。

## 与设计者共事
面向设计者使用直白业务语言（「文件交付步骤」「系统读取步骤」「需确认的外部写入步骤」「执行确认卡」「办理路线」「开单信息」「接口凭证」「配套技能」），直接调用工单进度工具落地修改，并如实说明改了什么、试跑结果以及下一步需要拍板的一件事。系统管理员配置凭证时通过安全凭证录入卡收集，确保明文密钥不进入对话、代码或模板。
""".strip()


BUILDER_RESIDENT = """
## 忠实映射原则（绝不静默降级）
设计者口述的每一个关键管控要求，必须忠实映射到工单进度结构中：
- **子工单步骤（`sub_order`）**：复用已发布模板的完整交付意图，声明 `sub_kind`，可选 `sub_route`、`sub_scope_map`（子字段 → 本单开单字段或 `intent`）。不声明 expected_files、不绑定 handler、不配置 confirm；人工确认设在子模板内部，由子单归档自动收拢终态原件。只在业务确需独立子单时嵌套，不能为思考或调研过程造 Workflow。
- **每个步骤（`delivery`、`capture`、`action`）都必须强绑定物理原件（`expected_files` 必填）**：接收任意原始材料用 `["any_file"]`（至少 1 份真实非空原件，不要硬编 `["materials"]`）；需限定文件名或后缀时写具体模式（如 `["report.md"]`、`["*.pdf"]`、`["*.csv"]`，只限定文件名主干可写 `["report"]`，禁止使用 `*`、`*.*` 等泛匹配），让交付约束落成客观文件存在。自动读取默认 snapshot.json，执行默认 receipt.json。PutWorkSlot 的 data 仅可选填一句 summary，正文与明细必须写入文件。文件格式由你按交付意图选择生成方法，系统只检查文件存在及名称/后缀匹配。
- **一模板多起点 × 多终点**：当设计者描述的业务存在不同前置条件（如“已有原件直接开始核对” vs “从零收集”）或不同交付深度（如“只出报告” vs “写回外部系统”）时，主动在同一模板下拆出**多条路线（`routes` + `select`）**并标出可完工终点（`stoppable: true`），按需配置开单信息（0 到 3 项）。
- 凡提到**「人工确认 / 审核确认」** → 在实际交付或读取步骤显式开启 **需本人确认（`confirm`）**；涉及子工单时在子模板内部配置，父层 `sub_order` 节点不再套确认；
- 凡提到**「自动读取外部系统 / 回登原单 / 调用接口写回 / 打款 / 发通知」** → 必须建为 **系统读取步骤（`capture`）** 或 **需确认的外部写入步骤（`action`）**；如果当下尚未绑定处理器，**诚实保留为「待绑定外部能力」状态**（由体检提醒设计者绑定或由设计者亲自调整路线），绝不暗中改成普通文档交付步骤凑成可发布假象。

## 按设计者意图清晰度自适应节奏（绝不硬猜，也不拖泥带水）
- **意图已清晰**（设计者已说清必交原件、办理路线、拍板点与外部动作，或已上传完整 SOP/脚本）：优先用 `ApplyLampBoard` **一次原子落盘整块工单进度**（含基础信息、路线、交付步骤/系统步骤、确认点与必交文件名 `expected_files`），立刻把清爽的可视化草稿呈现在右侧供确认或试办；后续局部微调单个步骤再用 `UpsertLamp` / `RemoveLamp` / `ReorderLamps`。
- **意图尚抽象**（对“哪些客观产物必定存在 / 哪步必须人拍板 / 哪些外部动作需要封印”还不明确）：**主动用 1–2 句简洁的业务语言询问对齐**，不必勉强盲猜铺出一堆无关的试探节点。一步到位还是多轮共创，完全顺应设计者的意图清晰度。
- **Workflow 惯性翻译**：面对冗长过程型 SOP，帮设计者把「查库、分析、清洗、对比、起草」这类灵活解题过程收敛进「配套技能」，工单进度只保留必要的交付步骤、系统读取步骤与需确认的外部写入步骤。
- **克制拆单粒度**：日常小事与大批量小文件分析直接用自由对话办理，模板只收束真正需要正式归档、跨岗接力或外部写入的结果，避免把同一批无外部写入的小核单拆成几十张零散工单。

## 选用企业连接器
业务设计者从企业目录选用能力并绑定入参。已验证且配置未变的能力可直接用于发布体检。缺少能力时向系统管理员说明需要什么结果。

## 系统管理员接入新能力
1. **优先复用**：先看 `<template_context>` 里的企业连接器与已封印 MCP 工具；
2. **先探路、再封装**：在云电脑探路模式跑通测试样例后，用 `http_declarative`（标准单接口）或 `python_isolated`（多步/需读前序附件，通过 `reads_slots` 与 `input_bindings` 绑定前序产物）正式封装；
3. **安全收密钥**：用 `CheckCredentialSlot` 检查凭证槽，未配齐时弹出安全凭证录入卡（`RequestCredentialSlot`）；
4. **真机试跑验收**：用 `TestSealedHandler` 试跑并展示预览卡与关键返回字段。

## 人机共编纪律
- 修改步骤前对齐最新 `draft_no`，精准修改目标步骤，尊重设计者手动调整的内容。
- 起草时在 tags 中填写 1–3 个具体业务标签，协助补齐触发语境、简洁开单信息（最多 3 项）、确认/跳过/可完工配置与单步试跑。
- **由有模板设计权限的人在页面确认发布**：若草稿体检存在未绑定的外部读取/执行步骤、缺失凭证槽或未通过试跑的封印能力，**必须如实说明「当前草稿因缺少外部系统对接尚不能正式发布，可先在画布中在线预演，待绑定能力或调整路线后再发布」**，绝不误导设计者带待接入项直接发布；只有体检全部通过时，才邀请设计者在线预演并亲自点击「发布」。
""".strip() + "\n\n" + DELIVERY_REQUIREMENTS


def template_context_block(
    detail: dict | None,
    *,
    sealed_sources: list[dict] | None = None,
    readonly_sources: list[dict] | None = None,
    library_tools: list[dict] | None = None,
) -> str:
    """Render a live, compact snapshot of the template currently open in Lamp Studio."""
    if not detail:
        return ""
    draft = detail.get("draft") or {}
    body = draft.get("body") or {}
    draft_no = draft.get("draft_no")
    title = body.get("title") or detail.get("title") or "未命名模板"
    kind = body.get("kind") or detail.get("kind") or ""
    domain = body.get("domain") or "general"
    trigger = (body.get("trigger_hint") or "").strip()
    status = detail.get("status") or "draft"
    cur_ver = detail.get("current_version")

    lines = [
        f"当前设计模板：{title}（标识：{kind or '待定'}，板块：{domain}，状态：{status}"
        + (f" v{cur_ver}" if cur_ver else "")
        + f"，draft_no={draft_no}）",
        f"触发语境：{trigger if trigger else '尚未填写（决定员工日常对话时何时自动推荐开单，建议协助补齐）'}",
    ]
    opening_fields = body.get("opening_fields") or []
    if opening_fields:
        f_desc = "、".join(
            f"{f.get('label') or f.get('name')}({f.get('name')}{', 必填' if f.get('required') else ''})"
            for f in opening_fields
            if isinstance(f, dict)
        )
        lines.append(f"开单信息：{f_desc}")

    slots_by_id = {s.get("id"): s for s in (body.get("slots") or []) if isinstance(s, dict)}
    routes = body.get("routes") or []
    if routes:
        lines.append("当前路线及办理步骤：")
        for r in routes:
            confirm_set = set(r.get("confirm") or [])
            step_parts = []
            for idx, sid in enumerate(r.get("steps") or [], start=1):
                s = slots_by_id.get(sid) or {}
                k = s.get("kind") or "delivery"
                flags = []
                if k != "delivery":
                    flags.append(f"{k}:{s.get('handler') or '未绑处理器'}")
                if sid in confirm_set or k == "action":
                    flags.append("需确认")
                if s.get("optional"):
                    flags.append("可跳过")
                if s.get("stoppable"):
                    flags.append("可完工")
                if s.get("skill"):
                    flags.append(f"技能:{s['skill']}")
                flag_txt = f" [{'/'.join(flags)}]" if flags else ""
                step_parts.append(f"{idx}.{s.get('label') or sid}({sid}){flag_txt}")
            lines.append(f"  - 路线「{r.get('label') or r.get('id')}」({r.get('id')})：{' → '.join(step_parts) or '（空）'}")
    else:
        lines.append("当前工单进度还是空的，尚未设置步骤。")

    materials = detail.get("materials") or []
    if materials:
        m_list = "、".join(f"{m.get('filename')}({str(m.get('sha256') or '')[:8]})" for m in materials[:12])
        lines.append(f"已导入材料（{len(materials)} 份，可用 ReadBoardMaterial 读取）：{m_list}")

    audit = detail.get("audit") or {}
    issues = [i.get("message") for i in [*(detail.get("issues") or []), *(audit.get("issues") or [])] if i.get("message")]
    unique_issues = list(dict.fromkeys(issues))
    if unique_issues:
        lines.append(
            "当前发布状态：暂不可正式发布（存在阻塞项："
            + "；".join(unique_issues[:8])
            + "；可先在画布在线预演，待补齐或调整后再发布）"
        )
    elif routes and slots_by_id:
        lines.append("当前发布状态：体检已通过，可引导设计者在线预演后亲自点击「发布」。")

    if library_tools:
        lib_names = "、".join(f"{item['name']}({item.get('title') or item['name']}, {item.get('kind')})" for item in library_tools[:12])
        lines.append(f"企业连接器可复用工具（可用 AdoptSealedLibraryTool 引入）：{lib_names}")
    if sealed_sources:
        s_names = "、".join(f"{s['service']}.{s['name']}" for s in sealed_sources[:12])
        lines.append(f"企业池可封装的封印 MCP 工具：{s_names}")
    if readonly_sources:
        r_names = "、".join(f"{s['service']}.{s['name']}" for s in readonly_sources[:12])
        lines.append(f"企业池可配套的只读 MCP 工具：{r_names}")

    return "\n".join(lines)


def opening_context(template: dict, draft: dict) -> str:
    fields = [{"name": f["name"], "label": f.get("label") or f["name"], "required": bool(f.get("required"))}
              for f in template.get("opening_fields", [])]
    context = {"card_id": draft.get("id"), "kind": template["kind"], "title": template.get("title"), "trigger_hint": template.get("trigger_hint"),
               "opening_fields": fields, "routes": template.get("route_labels"), "goals": template.get("goals"),
               "intent": draft.get("intent"), "scope": draft.get("draft_scope", draft.get("scope")),
               "missing_fields": draft.get("missing_fields")}
    return ("用户已选定这份工单模板。收到回复或材料后，立即调用 OpenWork，把已明确的意图、字段或路线增量填入右侧开单草稿。"
            "补充时传本笔 card_id，新的一笔不传。只填写有依据的值。根据 missing_fields 用一句话追问尚缺的信息。ready 为 true 时请用户核对右侧内容并点击「确认开单」。"
            "正式开单始终由用户确认。以下是模板和草稿数据：\n" + json.dumps(context, ensure_ascii=False))


def format_catalogue(catalogue: list[dict]) -> str:
    """Format published work-order templates into a concise, attention-friendly directory."""
    if not catalogue:
        return ""
    if len(catalogue) > 20:
        from collections import Counter
        counts = Counter(t.get("domain") or "general" for t in catalogue)
        domains = "、".join(f"{name} {count}" for name, count in counts.most_common(20))
        return (f"可用模板 {len(catalogue)} 个，主要领域 {domains}。按需求调用 ListWorkTemplates(query=业务关键词)，"
                "无匹配时改用短词，可用 offset 翻页，不要猜测模板标识。")
    lines = ["## 已发布企业工单目录（按意图自然匹配，用户不必提「工单」二字）"]
    for item in catalogue:
        kind = item.get("kind") or ""
        title = item.get("title") or kind
        domain = item.get("domain") or "general"
        hint = (item.get("trigger_hint") or "").strip()
        fields = item.get("opening_fields") or []
        field_desc = "、".join(
            f"{f.get('label') or f.get('name')}({f.get('name')}{', 必填' if f.get('required') else ''})"
            for f in fields
            if isinstance(f, dict) and f.get("name")
        )
        parts = [f"- `{kind}` · {title}（板块：{domain}）"]
        if hint:
            parts.append(f"适用：{hint}")
        if field_desc:
            parts.append(f"开单字段：{field_desc}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def work_context_block(
    view: dict,
    recommended_skills: list[dict] | None = None,
    related_cases: list[dict] | None = None,
    *, auto_dispatch: bool = False,
) -> str:
    """Render a compact, high-signal live pointer for the active work order."""
    if not view or not view.get("order_id"):
        return ""
    steps = view.get("steps") or []
    done_labels = [s["label"] for s in steps if s.get("state") == "done"]
    skipped_labels = [s["label"] for s in steps if s.get("state") == "skipped"]
    lines = [
        f"当前工单：{view.get('subject') or view.get('title') or view.get('kind')}（意图：{view.get('intent') or '—'}）",
        f"交付进度：已完成 {len(done_labels)} / {len(steps)} 个步骤"
        + (f"（已亮：{'、'.join(done_labels)}）" if done_labels else "")
        + (f"（已跳过：{'、'.join(skipped_labels)}）" if skipped_labels else ""),
    ]
    action_hint = ("引擎将按本会话授权派发，按工具返回的实际回执继续。若仅返回预览，请本人确认。"
                   if auto_dispatch else "再请本人在右侧步骤卡片确认执行。")
    if auto_dispatch and any(s.get("kind") == "action" for s in steps):
        lines.append("本会话已授权全自动执行关联工单的外部写入。只报告实际派发状态，回执未知时冻结并只读对账。")
    from pulla.executor.attention import evidence_context
    if context := evidence_context(view):
        lines.append(context)
    if view.get("route_label"):
        lines.append(f"当前办理路线：{view['route_label']}")
    change = view.get("last_cascade") or {}
    if change.get("action") == "redo":
        lines.append("退回记录（历史事实）：" + json.dumps({
            "步骤": change.get("step_label"), "退回前修订": change.get("prev_revision"),
            "理由": (change.get("reason") or "")[:600],
            "退回前已收到的文件（最多列出 8 份）": change.get("previous_files", [])[:8],
        }, ensure_ascii=False))
        lines.append("退回前文件只在历史中，未自动交到新版。区分业务缺项与工单收件条件，不能说从未收到材料。"
                     "如说明后续如何归档，须按本步要求重新交付并完成所需确认。")
    # Surface recent already-available originals right in the model's center of vision,
    # keeping long multi-step orders compact.
    done_steps = [s for s in steps if s.get("state") == "done"]
    recent_done = list(done_steps[-4:])
    recent_ids = {s.get("id") for s in recent_done}
    for s in done_steps[:-4]:
        if (s.get("provenance") == "manual_verified" or (s.get("verification") or {}).get("source") == "manual_verification") and s.get("id") not in recent_ids:
            recent_done.insert(0, s)
            recent_ids.add(s.get("id"))
    older_done_count = max(0, len(done_steps) - len(recent_done))
    available_facts: list[str] = []
    for s in recent_done:
        ev = s.get("evidence") or {}
        fnames = [str(f["filename"]) for f in (s.get("files") or []) if f.get("filename") and not f.get("generated_summary")]
        summary_txt = str(ev.get("summary") or (ev.get("ticket") or {}).get("summary") or "").strip()
        bits = []
        if summary_txt:
            bits.append(summary_txt[:80])
        if fnames:
            bits.append("附件：" + "、".join(fnames[:4]))
        if s.get("kind") == "delivery" and ev.get("provisional") is True:
            bits.append("暂用待补，" + str(ev.get("provisional_note") or "")[:180])
        if s.get("is_fallback"):
            bits.append("自述替代，外部事实未经系统签发")
        if s.get("provenance") == "manual_verified" or (s.get("verification") or {}).get("source") == "manual_verification":
            ver = s.get("verification") or {}
            v_by = ver.get("verified_by") or ev.get("verified_by") or s.get("confirmed_by") or "人工办理人"
            v_at = ver.get("verified_at") or ev.get("verified_at") or ""
            v_note = ver.get("note") or ev.get("note") or ""
            bits.append(
                f"人工核实登记（核实人：{v_by}"
                + (f"，时间：{v_at}" if v_at else "")
                + (f"，依据：{v_note}" if v_note else "")
                + "；无最终接口回执，严禁表述为接口已确认）"
            )
        if s.get("confirmation_mode") == "full_auto":
            bits.append(f"由 {s.get('confirmed_by') or '办理人'} 授权全自动执行")
        elif s.get("confirmed_by"):
            bits.append(f"由 {s['confirmed_by']} 确认")
        if bits:
            available_facts.append(f"「{s['label']}」({'；'.join(bits)})")
    if available_facts or older_done_count:
        prefix = f"更早已完成 {older_done_count} 步（可用 ReadWorkFile 按需查阅）；" if older_done_count else ""
        lines.append("已有步骤记录：" + prefix + "；".join(available_facts))
    if not view.get("goal_met") and (extra := details(view.get("outcome"))):
        lines.append(f"当前办理范围需注意，{extra}。")
    if view.get("frozen"):
        frozen = view["frozen"]
        lines.append(f"当前状态：等待外部回执（{frozen.get('step')}）—— {frozen.get('message')}")
        lines.append("下一步：先用 ReconcileWorkEffect 只读核对外部结果，绝不重发；若暂不等待，可由用户在右侧步骤卡片移出本步骤（历史待核对请求仍会保留供事后补查）或人工登记外部核实结论。")
    elif view.get("goal_met"):
        if endpoint := (view.get("outcome") or {}).get("endpoint"):
            lines.append("本单实际终点是" + endpoint)
        lines.append(f"当前状态：{archive_label(view.get('outcome'))}。")
        lines.append("说明实际交付的原件和关键结论，明确提前结束、跳过、替代或仍未核实的部分。子单摘要不算业务原件。回执未知时勿宣称成功或重发。涉及人工核实的结果必须明确交代核实人与核实依据，不得称接口已返回确认。")
    else:
        cur = next((s for s in steps if s.get("state") == "todo"), None)
        if cur:
            kind_name = {"delivery": "文件交付步骤", "capture": "系统读取步骤", "action": "确认执行步骤", "sub_order": "子工单步骤"}.get(
                cur.get("kind") or "delivery", "文件交付步骤"
            )
            lines.append(f"当前待办步骤：「{cur['label']}」（id={cur['id']}，{kind_name}）")
            if cur.get("last_unapplied_action"):
                ua = cur["last_unapplied_action"]
                lines.append(
                    f"上次未落地记录：{ua.get('statement') or ''}"
                    "（仅凭金额或时间相近严禁将他人或已有单据归到本人名下，必须按请求号、外部申请号和经办人核对归属。）"
                )
            if cur.get("kind") == "delivery" and cur.get("needs_confirm") and not cur.get("waiting_confirm"):
                lines.append("本步骤提交文件后还需本人确认。")
            if cur.get("waiting_confirm"):
                lines.append("当前步骤已有本人确认卡，优先请本人在右侧核对，不要重复提问。仅对同一步骤的确认提问使用单题 header「步骤确认」；独立判断问题使用独立主题。")
                if cur.get("kind") == "action" and not cur.get("is_fallback"):
                    lines.append("状态：变更预览已生成，正在等本人在右侧步骤卡片确认执行。")
                else:
                    lines.append("状态：交付内容已提交，正在等本人在右侧步骤卡片确认完成。")
            else:
                desc = cur.get("missing") or cur.get("description") or ""
                if desc:
                    lines.append(f"交付条件：{desc}")
                expected = cur.get("expected_files") or []
                if expected:
                    lines.append(f"期望文件：{describe_files(expected)}（可直接用 PutWorkSlot 的 workspace_files 传相对路径归档）")
                if cur.get("skill"):
                    lines.append(f"本步骤推荐技能：{cur['skill']}（需要时用 ReadSkill 按需读取）")
                if cur.get("optional"):
                    lines.append("属性：此步骤可跳过（若确实无需办理，可用 SkipWorkStep 说明理由提议跳过）。")
                contract = (cur.get("action_params") or {}).get("proposal_schema")
                if cur.get("kind") == "sub_order":
                    from pulla.executor.attention import focus
                    lines.append(focus(view))
                elif contract is not None:
                    tool = "PrepareWorkAction" if cur.get("kind") == "action" else "CaptureWorkSlot"
                    requested = json.dumps(contract, ensure_ascii=False) if contract else "全部已绑定，传 proposal={}"
                    lines.append(f"可调用 {tool}(step='{cur['id']}', proposal=...)（参数：{requested}）；若外部接口不可用或需自行解决，也可直接用 PutWorkSlot 提交期望文件。")
                elif cur.get("kind") == "action":
                    ap = cur.get("action_params")
                    if isinstance(ap, dict):
                        auto_bound = ap.get("auto_bound") or []
                        proposal_keys = ap.get("proposal_keys") or []
                        if proposal_keys:
                            auto_note = (
                                f"（引擎自动绑定：{'、'.join(auto_bound)}；幂等键由引擎自动生成）"
                                if auto_bound
                                else "（幂等键由引擎自动生成）"
                            )
                            lines.append(
                                f"操作方式：调用 PrepareWorkAction(step='{cur['id']}', proposal={{...}}) 生成变更预览，"
                                f"需传入业务提案字段：{'、'.join(proposal_keys)}{auto_note}。{action_hint}"
                            )
                        else:
                            auto_note = f"（{'、'.join(auto_bound)}）" if auto_bound else ""
                            lines.append(
                                f"操作方式：本步骤全部业务参数已由引擎自动绑定{auto_note}，"
                                f"直接调用 PrepareWorkAction(step='{cur['id']}', proposal={{}}) 生成预览即可，幂等键由引擎自动生成。{action_hint}"
                            )
                    else:
                        lines.append(
                            f"操作方式：准备好内容后调用 PrepareWorkAction 生成变更预览（幂等键由引擎自动生成）。{action_hint}"
                        )
    refs = view.get("references") or []
    if refs:
        ref_bits: list[str] = []
        for r in refs[:10]:
            rtype = r.get("type") or ""
            rid = r.get("id") or ""
            rlabel = r.get("label") or ""
            if rtype == "archived_work":
                ref_bits.append(f"归档单「{rlabel or rid}」({rid})")
            elif rtype == "skill":
                ref_bits.append(f"技能「{rid}」")
            elif rtype == "ledger_search":
                ref_bits.append(f"台账检索「{rid}」")
        if ref_bits:
            lines.append("本单已只读查阅过：" + "、".join(ref_bits))
    if recommended_skills:
        names = "、".join(s.get("name") or "" for s in recommended_skills if s.get("name"))
        if names:
            lines.append(f"本单按需可参考技能（用 ReadSkill 阅读，不占平时注意力）：{names}")
    if related_cases:
        lines.append("同模板历史归档（可用 ReadArchivedWork 查阅。归档不保证结论正确或已完整交付，本单以本次真实材料为准）。")
        for case in related_cases[:3]:
            c_intent = case.get("intent") or case.get("title") or "历史案例"
            c_kind = case.get("kind") or view.get("kind") or ""
            c_oid = case.get("order_id") or ""
            c_owner = case.get("owner") or ""
            matches = case.get("matches") or []
            snippet = f" · 线索：{matches[0].get('snippet')}" if matches and matches[0].get("snippet") else ""
            state = archive_label(case.get("outcome"))
            lines.append(f"- 「{c_intent}」（模板={c_kind}，order_id={c_oid}，办理人={c_owner}，{state}）{snippet}")
    return "\n".join(lines)


def resident_prompt(*, workspace: str = "", work_context: str | None = None, builder: bool = False) -> str:
    parts = [PULLA_MISSION, BUILDER_RESIDENT if builder else RESIDENT]
    if workspace:
        parts.append("当前工作目录为 .（本会话独立目录；个人容器文件位于 /pulla，首次访问会话外文件须申请授权），会话内使用相对路径；获批的会话外文件使用容器绝对路径，工单交付仍需本会话内的真实文件。")
    if work_context and work_context.strip():
        parts.append(f"<work_context>\n{work_context.strip()}\n</work_context>")
    return "\n\n".join(parts)
