"""Pull attention back to whatever is still missing.

After context compression, or after a refusal, the executor should re-read the
order or look at the rejection. This helper turns a view into a short reminder
that names the missing fact. It does not score quality and it does not add a gate.
"""


def focus(view: dict) -> str:
    prefix = ""
    if view.get("parent_chain"):
        path = " › ".join([*(p["subject"] for p in view["parent_chain"]), view["subject"]])
        prefix = f"当前位于子工单「{view['subject']}」（order_id={view['order_id']}；路径：{path}）。"
    if popped := view.get("popped_from_sub_order"):
        prefix += (f"子工单「{popped['subject']}」已完工归档，父工单「{view['subject']}」（order_id={view['order_id']}）"
                   f"的「{popped['step_label']}」节点已自动点亮。当前焦点已切回父工单。")
    return prefix + _focus(view)


def _focus(view: dict) -> str:
    if view.get("historical"):
        return (
            f"当前读取的是工单 {view['order_id']} 的只读历史快照（修订 #{view.get('revision')}，"
            f"最新修订为 #{view.get('current_revision')}）。要继续推进请不带 revision 读取当前版本。"
        )
    if view.get("frozen"):
        step_id = view["frozen"]["step"]
        label = next(
            (s.get("label") for s in view.get("steps", []) if s.get("id") == step_id),
            step_id,
        )
        message = view["frozen"]["message"]
        return f"当前工单已发出「{label}」（{step_id}），正在等待外部回执。{message}"
    if view.get("goal_met"):
        return (
            f"已交付 · 已归档，工单 {view['order_id']} 已完成"
            f"（终点：{view.get('goal')}）。收尾请用业务语言交代交了什么、没包含什么、运行前还要什么、没验证什么。"
        )
    nxt = view.get("next") or "请先读取工单，确认当前缺少的交付。"
    current = next((step for step in view.get("steps", []) if step.get("state") == "todo"), None)
    if current:
        if current.get("kind") == "sub_order":
            sub = current.get("sub_order") or {}
            if sub.get("frozen"):
                return "子工单存在未决外部请求，请调用 OpenSubOrder 或 SwitchWorkOrder 进入子工单完成只读对账或人工核实。"
            if sub.get("order_id"):
                progress = sub.get("progress") or {}
                return (f"子工单「{sub.get('subject', '')}」正在办理中（{progress.get('done', 0)}/{progress.get('total', 0)}），"
                        "请调用 OpenSubOrder 或 SwitchWorkOrder 进入子工单继续推进。")
            fields = "、".join(f["name"] for f in sub.get("missing_opening_fields", []))
            return (f"当前待办「{current['label']}」（{current['id']}）是子工单节点，目标模板：{sub.get('sub_title', '')}。"
                    "请调用 OpenSubOrder 派生并进入子工单，或等待办理人手动挂载归档子单。"
                    + (f"需在 scope 中补填：{fields}。" if fields else ""))
        extra = []
        if current.get("waiting_confirm"):
            extra.append("正在等本人在步骤卡片上确认执行确认")
        if current.get("expected_files"):
            extra.append("期望文件：" + "、".join(current["expected_files"]))
        if current.get("skill"):
            extra.append(f"本步骤推荐技能：{current['skill']}（需要时用 ReadSkill 读取）")
        if current.get("optional"):
            extra.append("此步骤允许跳过")
        cap_notice = view.get("capture_notice")
        if isinstance(cap_notice, dict) and cap_notice.get("step") == current.get("id") and cap_notice.get("message"):
            extra.append(f"外部接口提示：{cap_notice['message']}（可自行解决并用 PutWorkSlot 提交对应文件）")
        suffix = f"（{'；'.join(extra)}）" if extra else ""
        return (
            f"工单 {view['order_id']} 当前待办步骤「{current['label']}」（{current['id']}，"
            f"{current.get('kind', 'delivery')}）{suffix}。{nxt}"
        )
    return f"工单 {view['order_id']}：{nxt}"
