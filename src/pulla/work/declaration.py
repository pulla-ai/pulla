"""Load a BusinessPack from a declaration dict or file.

The declaration says what must exist: slots, routes, confirmations, goals,
and optionally simple route-selection rules. Capture and action slots name
a registered handler. This module never executes code found in the file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pulla.work.errors import Conflict, Missing
from pulla.work.file_contract import require_files
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import BoundCapability, BusinessPack, Route, SlotSpec

KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SLOT_KINDS = {"delivery", "capture", "action", "sub_order"}
CONDITION_KEYS = {"truthy", "falsy", "any_present", "all_absent", "equals", "all", "any"}


class DeclarationSyntaxError(ValueError):
    def __init__(self, format: str, message: str):
        super().__init__(message)
        self.code = f"invalid_template_{format}"


def load_pack_file(
    path,
    *,
    handlers: HandlerRegistry | None = None,
    version: int | None = None,
    require_handlers: bool = True,
) -> BusinessPack:
    return load_pack(
        read_declaration(path),
        handlers=handlers,
        version=version,
        require_handlers=require_handlers,
    )


def read_declaration(path) -> dict:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        return parse_declaration_text(text, format="yaml")
    if suffix in {".json", ""}:
        return parse_declaration_text(text, format="json")
    # Unknown suffix: try JSON first, then YAML.
    try:
        return parse_declaration_text(text, format="json")
    except ValueError:
        return parse_declaration_text(text, format="yaml")


def parse_declaration_text(text: str, *, format: str = "json") -> dict:
    if format == "auto":
        # Older import clients sent only text. Preserve strict errors for JSON
        # arrays and quoted objects (some malformed JSON is also valid YAML).
        # Explicit YAML files, including flow mappings, never use this inference.
        format = "json" if re.match(r'^\s*(?:\[|\{\s*")', text) else "yaml"
    if format == "yaml":
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("读取 YAML 模板声明需要安装 pyyaml") from exc
        try:
            data = yaml.safe_load(text)
        except (yaml.YAMLError, ValueError) as exc:
            raise DeclarationSyntaxError(format, "模板 YAML 格式错误，请检查缩进与标点") from exc
    elif format == "json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DeclarationSyntaxError(format, f"模板 JSON 格式错误，请检查第 {exc.lineno} 行第 {exc.colno} 列") from exc
    else:
        raise ValueError("请指定 JSON 或 YAML 模板格式")
    if not isinstance(data, dict):
        raise ValueError("模板声明必须是一个对象")
    return data


def load_pack(
    data: dict,
    *,
    handlers: HandlerRegistry | None = None,
    version: int | None = None,
    require_handlers: bool = True,
) -> BusinessPack:
    """Build a BusinessPack from a declaration. Handler names are resolved, not executed."""
    if not isinstance(data, dict):
        raise ValueError("模板声明必须是一个对象")
    kind = _need_str(data, "kind")
    if not KIND_RE.match(kind):
        raise ValueError("kind 只能由小写字母、数字和下划线组成，并以字母开头")
    title = _need_str(data, "title")
    slots = tuple(_slot(item, published=version is not None) for item in _need_list(data, "slots"))
    if not slots:
        raise ValueError("至少要有一个槽位")
    if any(s.kind == "sub_order" and s.sub_kind == kind for s in slots):
        raise ValueError(f"发现循环嵌套：{kind} → {kind}")
    ids = [item.id for item in slots]
    if len(ids) != len(set(ids)):
        raise ValueError("槽位 id 不能重复")
    known = set(ids)
    routes = tuple(_route(item, known) for item in _need_list(data, "routes"))
    if not routes:
        raise ValueError("至少要有一条路线")
    goals = _goals(data.get("goals") or {})
    route_labels = _string_map(data.get("route_labels") or {}, "route_labels")
    if not route_labels:
        route_labels = {item.id: item.label for item in routes}

    captures, actions, step_captures, step_actions, missing = _bind_handlers(slots, handlers)
    if require_handlers and missing:
        raise ValueError("缺少处理器：" + "、".join(missing))

    hooks = data.get("hooks") or {}
    if hooks and not isinstance(hooks, dict):
        raise ValueError("hooks 必须是对象，且只能引用已注册钩子的名字")
    normalize = _resolve_hook(hooks, "normalize", handlers)
    available_hook = _resolve_hook(hooks, "available", handlers)
    select_hook = _resolve_hook(hooks, "select_route", handlers)

    compiled_available = _compile_available(routes, data.get("routes") or [])
    compiled_select = _compile_select(data.get("select"))

    pack_version = version if version is not None else _optional_int(data.get("version"))
    visibility = data.get("visibility", "enterprise_archive")
    if visibility not in {"enterprise_archive", "private"}:
        raise ValueError("无效的归档可见性")
    fields = data.get("opening_fields") or []
    if not isinstance(fields,list) or len(fields)>3 or not all(isinstance(f,dict) and isinstance(f.get("name"),str) and f["name"].strip() for f in fields):
        raise ValueError("开单前提最多可配置三个命名字段")
    if len({f["name"] for f in fields}) != len(fields) or any(f["name"] in {"route","goal"} for f in fields):
        raise ValueError("开单字段名须唯一，route 和 goal 用于选路")
    return BusinessPack(
        domain=str(data.get("domain") or "general"), trigger_hint=str(data.get("trigger_hint") or ""),
        opening_fields=tuple(fields),
        tags=tuple(data.get("tags") or []),
        connector_names=(data.get("audit_summary") or {}).get("connector_names", {}),
        capability_titles=(data.get("audit_summary") or {}).get("capability_titles", {}),
        readonly_tools=tuple(_string_list(data.get("readonly_tools") or [], "readonly_tools")),
        starter_skills=tuple(_string_list(data.get("starter_skills") or [], "starter_skills")),
        visibility=visibility, starter_skill_draft=dict(data.get("starter_skill_draft") or {}),
        kind=kind,
        title=title,
        slots=slots,
        routes=routes,
        goals=goals,
        route_labels=route_labels,
        normalize=normalize,
        captures=captures,
        actions=actions,
        step_captures=step_captures,
        step_actions=step_actions,
        available=available_hook or compiled_available,
        select_route=select_hook or compiled_select,
        version=pack_version,
    )


def dump_declaration(pack: BusinessPack) -> dict:
    """Structural declaration of a pack. Callables become hook names only if recorded on slots."""
    data: dict[str, Any] = {
        "kind": pack.kind,
        "title": pack.title,
        **pack.metadata(),
        "goals": dict(pack.goals),
        "route_labels": dict(pack.route_labels) or {item.id: item.label for item in pack.routes},
        "slots": [_dump_slot(item) for item in pack.slots],
        "routes": [_dump_route(item) for item in pack.routes],
    }
    if pack.version is not None:
        data["version"] = pack.version
    return data


def structural_fingerprint(pack: BusinessPack) -> dict:
    """The fields an equivalence test should compare: slots, routes, confirm, goals."""
    data = dump_declaration(pack)
    data.pop("version", None)
    return data


def slot_capabilities(raw: dict) -> list[dict]:
    """Return normalized capability dicts declared on a slot (supports multi-capability & legacy single handler)."""
    kind = str(raw.get("kind") or "delivery")
    raw_caps = raw.get("capabilities")
    out: list[dict] = []
    if isinstance(raw_caps, list) and raw_caps:
        for item in raw_caps:
            if isinstance(item, str) and item.strip():
                cap_kind = kind if kind in {"capture", "action"} else "action"
                out.append({"handler": item.strip(), "kind": cap_kind})
                continue
            if not isinstance(item, dict):
                continue
            h = str(item.get("handler") or item.get("name") or "").strip()
            ref = str(item.get("connector_tool") or "").strip()
            cap_kind = str(item.get("kind") or (kind if kind in {"capture", "action"} else "action"))
            if not h and not ref:
                continue
            entry = {
                "handler": h,
                "kind": cap_kind,
                **({"connector_tool": ref} if ref else {}),
                **({"input_bindings": item["input_bindings"]} if isinstance(item.get("input_bindings"), dict) else {}),
                **({"credential_slot": str(item.get("credential_slot") or "").strip()} if item.get("credential_slot") else {}),
                **({"compare_step": str(item.get("compare_step") or "").strip()} if item.get("compare_step") else {}),
                **({"title": str(item.get("title") or "").strip()} if item.get("title") else {}),
            }
            out.append(entry)
    if not out and kind in {"capture", "action"}:
        h = str(raw.get("handler") or "").strip()
        ref = str(raw.get("connector_tool") or "").strip()
        if h or ref:
            out.append({
                "handler": h,
                "kind": kind,
                **({"connector_tool": ref} if ref else {}),
                **({"input_bindings": raw["input_bindings"]} if isinstance(raw.get("input_bindings"), dict) else {}),
                **({"credential_slot": str(raw.get("credential_slot") or "").strip()} if raw.get("credential_slot") else {}),
                **({"compare_step": str(raw.get("compare_step") or "").strip()} if raw.get("compare_step") else {}),
            })
    return out


def missing_handlers(data: dict, handlers: HandlerRegistry | None) -> list[dict[str, str]]:
    """Return unbound capture/action slots. Used to decide whether a draft may be published."""
    found = []
    for raw in data.get("slots") or []:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("kind") or "delivery"
        if kind not in {"capture", "action"}:
            continue
        slot_id = str(raw.get("id") or "")
        label = str(raw.get("label") or slot_id)
        caps = slot_capabilities(raw)
        if not caps:
            found.append({"id": slot_id, "label": label, "reason": "未绑定处理器"})
            continue
        for cap in caps:
            name = str(cap.get("handler") or "")
            cap_kind = str(cap.get("kind") or kind)
            if not name:
                found.append({"id": slot_id, "label": label, "reason": "未绑定处理器"})
                continue
            if handlers is None or name not in handlers:
                found.append({"id": slot_id, "label": label, "reason": f"缺少处理器「{name}」"})
                continue
            spec = handlers.get(name)
            if spec.kind != cap_kind:
                found.append(
                    {
                        "id": slot_id,
                        "label": label,
                        "reason": f"处理器「{name}」是{spec.kind}，与能力类型{cap_kind}不符",
                    }
                )
    return found


def condition_holds(condition: dict | None, scope: dict) -> bool:
    """Evaluate a declarative condition. Rejects anything that looks like code."""
    if not condition:
        return True
    if not isinstance(condition, dict):
        raise ValueError("条件必须是声明式对象，不能是代码")
    unknown = set(condition) - CONDITION_KEYS
    if unknown:
        raise ValueError("不支持的条件字段：" + "、".join(sorted(unknown)))
    if "truthy" in condition and not scope.get(condition["truthy"]):
        return False
    if "falsy" in condition and scope.get(condition["falsy"]):
        return False
    if "any_present" in condition:
        keys = _string_list(condition["any_present"], "any_present")
        if not any(scope.get(key) for key in keys):
            return False
    if "all_absent" in condition:
        keys = _string_list(condition["all_absent"], "all_absent")
        if any(scope.get(key) for key in keys):
            return False
    if "equals" in condition:
        pair = condition["equals"]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("equals 条件必须是 [字段名, 值]")
        if scope.get(pair[0]) != pair[1]:
            return False
    if "all" in condition:
        items = condition["all"]
        if not isinstance(items, list) or not all(condition_holds(item, scope) for item in items):
            return False
    if "any" in condition:
        items = condition["any"]
        if not isinstance(items, list) or not any(condition_holds(item, scope) for item in items):
            return False
    return True


def _bind_handlers(slots: tuple[SlotSpec, ...], handlers: HandlerRegistry | None):
    captures: dict = {}
    actions: dict = {}
    step_captures: dict[str, dict] = {}
    step_actions: dict[str, dict] = {}
    missing: list[str] = []
    for slot in slots:
        if slot.kind not in {"capture", "action"}:
            continue
        caps = slot.bound_capabilities()
        if not caps:
            missing.append(f"{slot.id}（未指定）")
            continue
        for cap in caps:
            if not cap.name or handlers is None or cap.name not in handlers:
                missing.append(f"{slot.id}（{cap.name or '未指定'}）")
                continue
            try:
                spec = handlers.get(cap.name)
                if spec.kind != cap.kind:
                    missing.append(f"{slot.id}（{cap.name} 类型不符）")
                    continue
                if cap.kind == "capture":
                    h_obj = handlers.capture(cap.name)
                    step_captures.setdefault(slot.id, {})[cap.name] = h_obj
                    if slot.id not in captures or cap.name == slot.handler:
                        captures[slot.id] = h_obj
                else:
                    h_obj = handlers.action(cap.name)
                    step_actions.setdefault(slot.id, {})[cap.name] = h_obj
                    if slot.id not in actions or cap.name == slot.handler:
                        actions[slot.id] = h_obj
            except Missing:
                missing.append(f"{slot.id}（{cap.name}）")
    return captures, actions, step_captures, step_actions, missing


def _resolve_hook(hooks: dict, key: str, handlers: HandlerRegistry | None):
    name = hooks.get(key)
    if not name:
        return None
    if not isinstance(name, str):
        raise ValueError(f"hooks.{key} 只能是已注册钩子的名字，不能是代码")
    if handlers is None:
        raise ValueError(f"声明引用了钩子「{name}」，但没有提供处理器注册表")
    return handlers.hook(name)


def _compile_available(routes: tuple[Route, ...], raw_routes: list):
    conditions = []
    any_condition = False
    for route, raw in zip(routes, raw_routes):
        cond = raw.get("available_when") if isinstance(raw, dict) else None
        if cond:
            any_condition = True
        conditions.append((route, cond))
    if not any_condition:
        return None

    def available(scope: dict) -> tuple[Route, ...]:
        return tuple(route for route, cond in conditions if condition_holds(cond, scope))

    return available


def _compile_select(rules):
    if not rules:
        return None
    if not isinstance(rules, list):
        raise ValueError("select 必须是声明式规则列表，不能是代码")
    compiled = []
    for item in rules:
        if not isinstance(item, dict) or "route" not in item:
            raise ValueError("每条 select 规则都要有 route，且不能是代码")
        if set(item) - {"when", "route"}:
            raise ValueError("select 规则只允许 when 与 route")
        compiled.append((item.get("when"), str(item["route"])))

    def select_route(scope: dict) -> str:
        for condition, route_id in compiled:
            if condition_holds(condition, scope):
                return route_id
        raise Conflict("请选择办理类型")

    return select_route


def capture_binding_issue(slot_id, kind, capabilities):
    if kind == "capture" and any(c["kind"] == "action" for c in capabilities):
        return f"槽位「{slot_id}」类型为读取，不能绑定外部写入能力"


def _slot(raw, *, published=False) -> SlotSpec:
    if not isinstance(raw, dict):
        raise ValueError("槽位必须是对象")
    slot_id = _need_str(raw, "id")
    kind = raw.get("kind") or "delivery"
    if kind not in SLOT_KINDS:
        raise ValueError(f"槽位「{slot_id}」的 kind 只能是 delivery、capture、action 或 sub_order")
    handler = str(raw.get("handler") or "")
    raw_caps = slot_capabilities(raw)
    if kind in {"delivery", "sub_order"} and (handler or raw_caps):
        raise ValueError(f"槽位「{slot_id}」是常规交付步骤，不应绑定处理器")
    if issue := capture_binding_issue(slot_id, kind, raw_caps):
        raise ValueError(issue)
    bound_caps: list[BoundCapability] = []
    seen_cap_names: set[str] = set()
    for cap in raw_caps:
        ckind = cap.get("kind") or kind
        if ckind not in {"capture", "action"}:
            raise ValueError(f"槽位「{slot_id}」绑定的能力类型只能是 capture 或 action")
        cname = str(cap.get("handler") or "")
        if cname and cname in seen_cap_names:
            continue
        if cname:
            seen_cap_names.add(cname)
        bound_caps.append(
            BoundCapability(
                name=cname,
                kind=ckind,
                connector_tool=str(cap.get("connector_tool") or "").strip(),
                credential_slot=str(cap.get("credential_slot") or "").strip(),
                compare_step=str(cap.get("compare_step") or "").strip(),
                title=str(cap.get("title") or "").strip(),
            )
        )
    if not handler and bound_caps:
        primary = next((c for c in bound_caps if c.kind == kind), bound_caps[0])
        handler = primary.name
    connector_tool = str(raw.get("connector_tool") or "").strip()
    if not connector_tool and bound_caps:
        primary = next((c for c in bound_caps if c.name == handler), bound_caps[0])
        connector_tool = primary.connector_tool
    tool = raw.get("tool")
    if not tool:
        tool = {"delivery": "PutWorkSlot", "sub_order": "OpenSubOrder"}.get(kind, "")
    sub_kind = raw.get("sub_kind") or ""
    mapping = raw.get("sub_scope_map") or {}
    if kind == "sub_order":
        if raw.get("confirm"):
            raise ValueError(f"子工单节点「{slot_id}」不支持额外人工确认，请在子模板内部设置确认边界")
        if not isinstance(sub_kind, str) or not KIND_RE.fullmatch(sub_kind):
            raise ValueError(f"槽位「{slot_id}」需要合法的子模板标识 sub_kind")
        if not isinstance(raw.get("sub_route", ""), str):
            raise ValueError("sub_route 必须是字符串")
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not k.strip()
                or not isinstance(v, str) or not v.strip() for k, v in mapping.items()):
            raise ValueError("sub_scope_map 必须是子单字段到父单字段的字符串映射")
    return SlotSpec(
        id=slot_id,
        label=_need_str(raw, "label"),
        description=_need_str(raw, "description"),
        kind=kind,
        tool=str(tool),
        handler=handler,
        optional=raw.get("optional") is True, stoppable=raw.get("stoppable") is True,
        expected_files=() if kind == "sub_order" else require_files(raw.get("expected_files"), raw.get("label") or slot_id, published=published),
        sub_kind=sub_kind if kind == "sub_order" else "",
        sub_route=str(raw.get("sub_route") or "") if kind == "sub_order" else "",
        sub_scope_map=tuple(mapping.items()) if kind == "sub_order" else (),
        skill=str(raw.get("skill") or "").strip(),
        prompt=str(raw.get("prompt") or "").strip(),
        compare_step=str(raw.get("compare_step") or "").strip(),
        connector_tool=connector_tool,
        credential_slot=str(raw.get("credential_slot") or "").strip(),
        capabilities=tuple(bound_caps),
    )


def _route(raw, known: set[str]) -> Route:
    if not isinstance(raw, dict):
        raise ValueError("路线必须是对象")
    route_id = _need_str(raw, "id")
    steps = tuple(_string_list(raw.get("steps") or [], f"路线 {route_id} 的 steps"))
    if not steps:
        raise ValueError(f"路线「{route_id}」至少要有一个步骤")
    unknown = [step for step in steps if step not in known]
    if unknown:
        raise ValueError(f"路线「{route_id}」引用了未知槽位：" + "、".join(unknown))
    if len(steps) != len(set(steps)):
        raise ValueError(f"路线「{route_id}」重复了步骤")
    confirm = frozenset(_string_list(raw.get("confirm") or [], f"路线 {route_id} 的 confirm"))
    extra = confirm - set(steps)
    if extra:
        raise ValueError(f"路线「{route_id}」的确认点不在步骤里：" + "、".join(sorted(extra)))
    label = str(raw.get("label") or route_id)
    if "available_when" in raw:
        condition_holds(raw.get("available_when"), {})  # validate shape
    return Route(id=route_id, label=label, steps=steps, confirm=confirm)


def _dump_slot(item: SlotSpec) -> dict:
    data = {
        "id": item.id,
        "label": item.label,
        "description": item.description,
        "kind": item.kind,
        "tool": item.tool,
        "optional": item.optional, "stoppable": item.stoppable, "expected_files": list(item.expected_files),
    }
    if item.handler:
        data["handler"] = item.handler
    if len(item.capabilities) > 1 or any(c.kind != item.kind or c.title for c in item.capabilities):
        data["capabilities"] = [
            {
                "handler": c.name,
                "kind": c.kind,
                **({"connector_tool": c.connector_tool} if c.connector_tool else {}),
                **({"credential_slot": c.credential_slot} if c.credential_slot else {}),
                **({"compare_step": c.compare_step} if c.compare_step else {}),
                **({"title": c.title} if c.title else {}),
            }
            for c in item.capabilities
        ]
    if item.kind == "sub_order":
        data["sub_kind"] = item.sub_kind
        if item.sub_route:
            data["sub_route"] = item.sub_route
        if item.sub_scope_map:
            data["sub_scope_map"] = dict(item.sub_scope_map)
    for key in ("skill", "prompt", "compare_step", "connector_tool", "credential_slot"):
        if value := getattr(item, key):
            data[key] = value
    return data


def _dump_route(item: Route) -> dict:
    data = {"id": item.id, "label": item.label, "steps": list(item.steps)}
    if item.confirm:
        data["confirm"] = sorted(item.confirm)
    return data


def _goals(raw) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("goals 必须是对象")
    return {str(key): str(value) for key, value in raw.items()}


def _string_map(raw, name: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{name} 必须是对象")
    return {str(key): str(value) for key, value in raw.items()}


def _string_list(raw, name: str) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"{name} 必须是字符串列表")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            if name == "expected_files":
                raise ValueError(
                    'expected_files 必须是文件名或后缀字符串列表（如 ["report.md", "*.pdf"]），不能传对象或空值'
                )
            raise ValueError(f"{name} 必须是纯字符串列表，不能传对象或空值")
        out.append(item.strip())
    return out


def _need_str(raw: dict, key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少「{key}」")
    return value.strip()


def _need_list(raw: dict, key: str) -> list:
    value = raw.get(key)
    if not isinstance(value, list):
        raise ValueError(f"「{key}」必须是列表")
    return value


def _optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    return int(value)
