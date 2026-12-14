"""Pull attention back to whatever is still missing.

After context compression, or after a refusal, the executor should re-read the
order or look at the rejection. This helper turns a view into a short reminder
that names the missing fact. It does not score quality and it does not add a gate.
"""

from pulla.work.file_contract import describe_files
from pulla.work.outcome import archive_label, details


def _manual_verified_notes(view: dict) -> list[str]:
    notes: list[str] = []
    seen: set[str] = set()
    for s in (*(view.get("steps") or ()), *(view.get("closed_steps") or ())):
        if not isinstance(s, dict):
            continue
        ver = s.get("verification") if isinstance(s.get("verification"), dict) else {}
        if s.get("provenance") == "manual_verified" or ver.get("source") == "manual_verification":
            sid = str(s.get("id") or "")
            if sid in seen:
                continue
            seen.add(sid)
            ev = s.get("evidence") if isinstance(s.get("evidence"), dict) else {}
            v_by = ver.get("verified_by") or ev.get("verified_by") or s.get("confirmed_by") or "人工办理人"
            v_at = ver.get("verified_at") or ev.get("verified_at") or ""
            v_note = ver.get("note") or ev.get("note") or ""
            label = s.get("label") or sid
            notes.append(
                f"「{label}」为人工核实登记（核实人：{v_by}"
                + (f"，时间：{v_at}" if v_at else "")
                + (f"，依据：{v_note}" if v_note else "")
                + "；无最终接口回执，严禁表述为接口已确认）。"
            )
    return notes


def evidence_context(view: dict) -> str:
    notes = []
    for row in [*view.get("steps", []), *view.get("closed_steps", [])]:
        if row.get("provenance") != "system_issued":
            continue
        if row.get("kind") == "capture":
            version = row.get("snapshot_version")
            notes.append(f"{row['id']} 所据快照版本 {version if version is not None else '未知'}，"
                         f"取得于 {row.get('captured_at') or '未知时间'}。")
        elif row.get("kind") == "action":
            notes.append(f"{row['id']} 外部写入时间 {row.get('executed_at') or '未知'}，"
                         f"回查时间 {row.get('reconciled_at') or '未记录'}。")
    if notes:
        notes.append("引用快照须带版本与取得时间。交接或建议当前无申请、可发起写入前，先用 RefreshWorkSnapshot 或授权只读查询核实。"
                     "查不到则说明所据时点和待核项。提交用的预期版本不能当作写入后的版本，回查时间不能当作登记时间。")
    return "".join(notes)


def focus(view: dict) -> str:
    prefix = ""
    if view.get("parent_chain"):
        path = " › ".join([*(p["subject"] for p in view["parent_chain"]), view["subject"]])
        prefix = f"当前位于子工单「{view['subject']}」（order_id={view['order_id']}；路径：{path}）。"
    if popped := view.get("popped_from_sub_order"):
        prefix += (f"子工单「{popped['subject']}」已归档，父工单「{view['subject']}」（order_id={view['order_id']}）"
                   f"的「{popped['step_label']}」节点已自动点亮。当前焦点已切回父工单。")
    if not view.get("historical") and not view.get("goal_met") and (extra := details(view.get("outcome"))):
        prefix += f"办理记录含以下情况，{extra}。"
    manual_notes = _manual_verified_notes(view)
    if manual_notes:
        prefix += "".join(manual_notes)
    return prefix + evidence_context(view) + _focus(view)


def _focus(view: dict) -> str:
    if view.get("historical"):
        state = archive_label(view.get("outcome")) if view.get("goal_met") else details(view.get("outcome"))
        return (
            f"当前读取的是工单 {view['order_id']} 的只读历史快照（修订 #{view.get('revision')}，"
            f"最新修订为 #{view.get('current_revision')}）。要继续推进请不带 revision 读取当前版本。"
            + (f"此修订记录为{state}。" if state else "")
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
            f"工单 {view['order_id']} {archive_label(view.get('outcome'))}。"
            "按本次归档范围说明实际交付、未交付和待核实的内容。子单摘要不算业务原件，未知回执不可推断成功或重发。"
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
                return (f"子工单「{sub.get('subject', '')}」正在办理中（完成 {progress.get('done', 0)}/{progress.get('total', 0)}，"
                        f"跳过 {progress.get('skipped', 0)} 步），"
                        "请调用 OpenSubOrder 或 SwitchWorkOrder 进入子工单继续推进。")
            fields = "、".join(f["name"] for f in sub.get("missing_opening_fields", []))
            return (f"当前待办「{current['label']}」（{current['id']}）是子工单节点，目标模板：{sub.get('sub_title', '')}。"
                    "请调用 OpenSubOrder 派生并进入子工单，或等待办理人手动挂载归档子单。"
                    + (f"需在 scope 中补填：{fields}。" if fields else ""))
        extra = []
        if current.get("waiting_confirm"):
            extra.append("正在等本人在步骤卡片上确认")
        if current.get("expected_files"):
            extra.append("期望文件：" + describe_files(current["expected_files"]))
        if current.get("skill"):
            extra.append(f"本步骤推荐技能：{current['skill']}（需要时用 ReadSkill 读取）")
        if current.get("optional"):
            extra.append("此步骤允许跳过")
        cap_notice = view.get("capture_notice")
        if isinstance(cap_notice, dict) and cap_notice.get("step") == current.get("id") and cap_notice.get("message"):
            extra.append(f"外部接口提示：{cap_notice['message']}（可自行解决并用 PutWorkSlot 提交对应文件）")
        unapplied = current.get("last_unapplied_action")
        if isinstance(unapplied, dict):
            stmt = unapplied.get("statement") or f"本人请求 {unapplied.get('request_id', '')} 未生效"
            extra.append(
                f"{stmt}仅凭金额或时间相近严禁将他人或已有单据归到本人名下，必须按请求号、外部申请号和经办人核对归属"
            )
        suffix = f"（{'；'.join(extra)}）" if extra else ""
        return (
            f"工单 {view['order_id']} 当前待办步骤「{current['label']}」（{current['id']}，"
            f"{current.get('kind', 'delivery')}）{suffix}。{nxt}"
        )
    return f"工单 {view['order_id']}：{nxt}"
