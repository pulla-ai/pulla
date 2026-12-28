"""Completeness of a template draft: what still must exist, not a quality score."""

from __future__ import annotations

import re

from pulla.work.declaration import KIND_RE, condition_holds, capture_binding_issue, missing_handlers, slot_capabilities
from pulla.work.handlers import HandlerRegistry
from pulla.work.file_contract import require_files

EMPTY_DRAFT = {
    "kind": "",
    "title": "",
    "visibility": "enterprise_archive",
    "goals": {},
    "route_labels": {},
    "slots": [],
    "routes": [],
    "select": [],
    "sources": {},
}


def normalize_draft(data: dict | None) -> dict:
    from copy import deepcopy
    draft = deepcopy(EMPTY_DRAFT)
    if data:
        draft.update(data)
    from pulla.accounts.directory import tags
    draft["tags"] = tags(draft.get("tags", []))
    draft.setdefault("kind", "")
    draft.setdefault("title", "")
    # Only omission defaults to an enterprise archive. Never broaden a malformed policy.
    if draft["visibility"] not in ("enterprise_archive", "private"):
        raise ValueError("无效的归档可见性，请明确选择私密归档或企业归档")
    draft.setdefault("goals", {})
    draft.setdefault("route_labels", {})
    draft.setdefault("slots", [])
    draft.setdefault("routes", [])
    draft.setdefault("select", [])
    draft.setdefault("sources", {})
    return draft


def draft_issues(data: dict | None, handlers: HandlerRegistry | None = None, *, warnings=None) -> list[dict[str, str]]:
    """Each issue names one missing fact a person or the assistant should address next."""
    draft = normalize_draft(data)
    issues: list[dict[str, str]] = []
    kind = (draft.get("kind") or "").strip()
    if not kind:
        issues.append({"code": "kind", "message": "还没有模板标识"})
    elif not KIND_RE.match(kind):
        issues.append({"code": "kind", "message": "模板标识只能用小写英文字母、数字和下划线，并以字母开头"})
    if not (draft.get("title") or "").strip():
        issues.append({"code": "title", "message": "还没有业务名称"})

    slots = draft.get("slots") or []
    if not slots:
        issues.append({"code": "slots", "message": "还没有写明做完时要交齐哪些项"})
    ids = []
    for index, slot in enumerate(slots):
        if not isinstance(slot, dict):
            issues.append({"code": "slots", "message": f"第 {index + 1} 项格式不对"})
            continue
        slot_id = (slot.get("id") or "").strip()
        if not slot_id:
            issues.append({"code": "slots", "message": f"第 {index + 1} 项还没有编号"})
            continue
        if slot_id in ids:
            issues.append({"code": "slots", "message": f"编号「{slot_id}」重复了"})
        ids.append(slot_id)
        if not (slot.get("label") or "").strip():
            issues.append({"code": f"slot:{slot_id}", "message": f"「{slot_id}」还没有名称"})
        if not (slot.get("description") or "").strip():
            issues.append({"code": f"slot:{slot_id}", "message": f"「{slot_id}」还没写怎样算完成"})
        kind_name = slot.get("kind") or "delivery"
        if kind_name == "sub_order" and slot.get("confirm"):
            issues.append({"code": f"slot:{slot_id}:confirm", "message": f"子工单节点「{slot_id}」不支持额外人工确认，请在子模板内部设置确认边界"})
        if kind_name not in {"delivery", "capture", "action", "sub_order"}:
            issues.append({"code": f"slot:{slot_id}", "message": f"「{slot_id}」的类型只能是由人提交、自动读取或自动执行"})
        if kind_name in {"delivery", "sub_order"} and (slot.get("handler") or slot.get("capabilities")):
            issues.append({"code": f"slot:{slot_id}", "message": f"「{slot_id}」由人提交，不需要对接系统"})
        if issue := capture_binding_issue(slot_id, kind_name, slot_capabilities(slot)):
            issues.append({"code": f"slot:{slot_id}", "message": issue})
        try:
            if kind_name != "sub_order":
                require_files(slot.get("expected_files"), slot.get("label") or slot_id)
        except ValueError as exc:
            issues.append({"code": f"slot:{slot_id}:files", "message": str(exc)})

    for item in missing_handlers(draft, handlers):
        issues.append(
            {
                "code": f"handler:{item['id']}",
                "message": f"系统操作「{item['label'] or item['id']}」{_handler_reason(item['reason'])}",
            }
        )

    routes = draft.get("routes") or []
    if not routes:
        issues.append({"code": "routes", "message": "还没有写明有几种结局、各要完成哪些项"})
    known = set(ids)
    sub_orders = {s.get("id") for s in slots if isinstance(s, dict) and s.get("kind") == "sub_order"}
    route_ids = []
    def check_condition(condition, code):
        try:
            condition_holds(condition, {})
            if isinstance(condition, dict):
                for key in ("all", "any"):
                    for child in condition.get(key, []):
                        check_condition(child, code)
        except (TypeError, ValueError) as exc:
            issues.append({"code": code, "message": f"开单条件无效。{exc}。请用 equals 或删除该条件"})

    for index, route in enumerate(routes):
        if not isinstance(route, dict):
            issues.append({"code": "routes", "message": f"第 {index + 1} 种结局格式不对"})
            continue
        route_id = (route.get("id") or "").strip()
        if not route_id:
            issues.append({"code": "routes", "message": f"第 {index + 1} 种结局还没有编号"})
            continue
        if route_id in route_ids:
            issues.append({"code": "routes", "message": f"结局编号「{route_id}」重复了"})
        route_ids.append(route_id)
        check_condition(route.get("available_when"), f"route:{route_id}")
        steps = list(route.get("steps") or [])
        if not steps:
            issues.append({"code": f"route:{route_id}", "message": f"结局「{route_id}」还没有要完成的项"})
        unknown = [step for step in steps if step not in known]
        if unknown:
            issues.append(
                {"code": f"route:{route_id}", "message": f"结局「{route_id}」里有不存在的项：" + "、".join(unknown)}
            )
        if len(steps) != len(set(steps)):
            issues.append({"code": f"route:{route_id}", "message": f"结局「{route_id}」里有重复的项"})
        confirm = list(route.get("confirm") or [])
        if extra_confirm := sub_orders.intersection(confirm):
            issues.append({"code": f"route:{route_id}:confirm", "message": "子工单节点不支持额外人工确认，请在子模板内部设置确认边界：" + "、".join(sorted(extra_confirm))})
        extra = [item for item in confirm if item not in steps]
        if extra:
            issues.append(
                {"code": f"route:{route_id}", "message": f"结局「{route_id}」要确认的项不在它的完成项里：" + "、".join(extra)}
            )

    fields = {"route", "goal"} | {f.get("name") for f in draft.get("opening_fields", []) if isinstance(f, dict)}
    handlers_by_name = draft.get("forged_handlers") or {}
    sources = {s.get("id"): slot_capabilities(s) for s in slots if isinstance(s, dict)}
    for slot in slots:
        if not isinstance(slot, dict) or slot.get("kind") not in {"capture", "action"}:
            continue
        sid = slot.get("id")
        caps = slot_capabilities(slot) or [{"handler": slot.get("handler"), "input_bindings": slot.get("input_bindings")}]
        for cap in caps:
            spec = handlers_by_name.get(cap.get("handler")) or {}
            for param, rule in (spec.get("input_bindings") or cap.get("input_bindings") or {}).items():
                if not isinstance(rule, dict):
                    continue
                source = rule.get("from")
                problem = ""
                if source == "scope" and (key := rule.get("key") or param) not in fields:
                    problem = f"绑定了不存在的开单字段「{key}」"
                if source in {"slot_files", "slot_data"}:
                    ref = rule.get("slot")
                    if ref not in known:
                        problem = f"引用了不存在的节点「{ref}」"
                    else:
                        upstream = sources.get(ref, [])
                        target = rule.get("handler")
                        if target and not any(c.get("handler") == target for c in upstream):
                            problem = f"指定的来源能力「{target}」不在前序步骤「{ref}」中"
                        elif not target and len(upstream) > 1 and warnings is not None:
                            warnings.append({"code": f"binding:{sid}:{param}",
                                             "message": f"节点「{sid}」入参「{param}」的前序步骤「{ref}」有多个能力，请指定来源 handler"})
                        for route in routes:
                            steps = route.get("steps", []) if isinstance(route, dict) else []
                            if sid in steps and ref not in steps[:steps.index(sid)]:
                                problem = f"引用的「{ref}」必须在路线「{route.get('id')}」的当前节点之前"
                                break
                if problem:
                    issues.append({"code": f"binding:{sid}:{param}", "message": f"节点「{slot.get('label') or sid}」的入参「{param}」{problem}"})

    goals = draft.get("goals") or {}
    if slots and routes and not goals:
        issues.append({"code": "goals", "message": "还没有写完成时告诉用户的话"})

    select = draft.get("select") or []
    select_help = 'select 是规则数组，每项只允许 when 和 route，例如 {"when": {"equals": ["开单字段名", "值"]}, "route": "路线ID"}'
    if select and not isinstance(select, list):
        issues.append({"code": "select", "message": select_help})
    elif isinstance(select, list):
        for index, rule in enumerate(select):
            if (not isinstance(rule, dict) or not isinstance(rule.get("route"), str)
                    or not isinstance(rule.get("when", {}), dict) or set(rule) - {"when", "route"}):
                issues.append({"code": "select", "message": f"第 {index + 1} 条选择规则格式不对。{select_help}"})
            elif rule["route"] not in route_ids and route_ids:
                issues.append({"code": "select", "message": f"选择规则指向了不存在的结局「{rule['route']}」"})

            else:
                check_condition(rule.get("when"), f"select:{index}")

    return issues


def sub_order_audit(data, published):
    """Check the declaration graph without changing the one-dimensional line engine."""
    issues, warnings = [], []
    root = (data or {}).get("kind", "")
    graph = {**(published or {}), root: data or {}}
    for slot in (data or {}).get("slots", []):
        if slot.get("kind") != "sub_order":
            continue
        target = slot.get("sub_kind")
        label = slot.get("label") or slot.get("id")
        code = "sub_order:" + str(slot.get("id"))
        if not isinstance(target, str) or not KIND_RE.fullmatch(target):
            choices = sorted(k for k in (published or {}) if k != root)
            issues.append({"code": code, "message": f"「{label}」请选择子工单模板，填写 slots 中的 sub_kind。"
                           "child_kind 只用于关联已有工单。", "choices": choices})
            continue
        if target != root and target not in (published or {}):
            issues.append({"code": code, "message": f"「{label}」引用的子模板「{target}」尚未发布或已停用"})
            continue
        child = graph[target]
        mapping = slot.get("sub_scope_map") or {}
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not k.strip()
                or not isinstance(v, str) or not v.strip() for k, v in mapping.items()):
            issues.append({"code": code, "message": f"「{label}」的开单字段映射必须是字符串映射"})
            continue
        fields = {f["name"]: f for f in child.get("opening_fields", [])}
        missing = [f.get("label") or k for k, f in fields.items() if f.get("required") and k not in mapping]
        unknown = set(mapping) - set(fields) - {"route", "goal"}
        sources = {"intent", "route", "goal"} | {f["name"] for f in data.get("opening_fields", [])}
        if missing:
            warnings.append({"code": code, "message": f"「{label}」派生时需补填：{'、'.join(missing)}"})
        if unknown or set(mapping.values()) - sources:
            warnings.append({"code": code, "message": f"「{label}」映射了不存在的子单或父单字段，请核对"})
        if slot.get("sub_route") and slot["sub_route"] not in {r["id"] for r in child.get("routes", [])}:
            issues.append({"code": code, "message": f"「{label}」的子模板路线不存在"})
    depths = {}
    def walk(kind, trail):
        if kind in trail:
            raise ValueError("发现循环嵌套：" + " → ".join([*trail, kind]))
        if kind in depths:
            return depths[kind]
        depth = 1 + max((walk(s.get("sub_kind"), [*trail, kind]) for s in graph.get(kind, {}).get("slots", [])
                         if s.get("kind") == "sub_order" and s.get("sub_kind") in graph), default=0)
        depths[kind] = depth
        return depth
    try:
        depth = walk(root, [])
        if depth > 3:
            warnings.append({"code": "sub_order:depth", "message": f"当前嵌套共 {depth} 层，超过 3 层，请留意办理层级"})
    except ValueError as exc:
        issues.append({"code": "sub_order:cycle", "message": str(exc)})
    return issues, warnings


def publish_blockers(data: dict | None, handlers: HandlerRegistry | None, published=None) -> list[dict[str, str]]:
    return draft_issues(data, handlers) + sub_order_audit(data, published)[0]


def can_publish(data: dict | None, handlers: HandlerRegistry | None) -> bool:
    return not publish_blockers(data, handlers)


def draft_focus(data: dict | None, handlers: HandlerRegistry | None = None) -> str:
    """Pull attention back to the first missing fact. Not a quality score."""
    issues = draft_issues(data, handlers)
    if not issues:
        return "草稿已齐，可以发布。"
    return f"还缺：{issues[0]['message']}。"


def reserved_kind(kind: str, reserved: set[str]) -> bool:
    return kind in reserved


_SAFE_KIND = re.compile(r"^[a-z][a-z0-9_]*$")


def looks_like_kind(kind: str) -> bool:
    return bool(kind and _SAFE_KIND.match(kind))


def _handler_reason(reason: str) -> str:
    text = str(reason or "")
    if text == "未绑定处理器":
        return "还没有选择要对接的系统"
    if text.startswith("缺少处理器"):
        name = text[len("缺少处理器"):]
        return f"要对接的系统{name}还没有接入"
    if text.startswith("处理器"):
        return "对接的系统类型不符"
    return text
