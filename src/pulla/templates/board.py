"""Shared draft operations for the lamp editor and assistant tools."""

from pulla.work.declaration import slot_capabilities
from pulla.work.errors import Conflict


def _sync_slot_capabilities(node: dict, caps: list[dict]) -> None:
    """Keep legacy handler/connector_tool/input_bindings synchronized with multi-capability list."""
    clean = [dict(c) for c in caps if isinstance(c, dict) and (c.get("handler") or c.get("connector_tool"))]
    if not clean:
        node.pop("capabilities", None)
        node.pop("handler", None)
        node.pop("connector_tool", None)
        node.pop("input_bindings", None)
        return
    has_action = any(c.get("kind") == "action" for c in clean)
    node["kind"] = "action" if has_action else "capture"
    primary = next((c for c in clean if c.get("kind") == node["kind"]), clean[0])
    if primary.get("handler"):
        node["handler"] = primary["handler"]
    else:
        node.pop("handler", None)
    if primary.get("connector_tool"):
        node["connector_tool"] = primary["connector_tool"]
    else:
        node.pop("connector_tool", None)
    if isinstance(primary.get("input_bindings"), dict):
        node["input_bindings"] = primary["input_bindings"]
    else:
        node.pop("input_bindings", None)
    if len(clean) > 1 or any(c.get("kind") != node["kind"] for c in clean):
        node["capabilities"] = clean
    else:
        node["capabilities"] = clean


def _discard_unused_handlers(body, removed):
    used = {c.get("handler") for slot in body["slots"] for c in slot_capabilities(slot)}
    for cap in removed:
        name = cap.get("handler")
        if name and name not in used:
            (body.get("forged_handlers") or {}).pop(name, None)


def _cap_handler_name(sid: str, lib_name: str, existing_caps: list[dict], *, replace: bool = False) -> str:
    if replace or not existing_caps:
        return "connector." + sid
    short = lib_name.split(".", 1)[-1] if "." in lib_name else lib_name
    base = f"connector.{sid}.{short}"
    used = {str(c.get("handler") or "") for c in existing_caps}
    if base not in used:
        return base
    idx = 2
    while f"{base}_{idx}" in used:
        idx += 1
    return f"{base}_{idx}"


def _validate_slot_expected_files(slot: dict) -> None:
    if "expected_files" not in slot or slot["expected_files"] is None:
        return
    raw = slot["expected_files"]
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item.strip() for item in raw):
        raise ValueError(
            'expected_files 必须是文件名或后缀字符串列表（如 ["report.md", "*.pdf"]），不能传对象或空值'
        )
    slot["expected_files"] = [item.strip() for item in raw]


def _binding_help(body, tool):
    # Describe the contract only. Never include spec, credentials or draft values.
    spec = tool.get("spec") or {}
    fields = tool.get("param_schema") or spec.get("param_schema") or []
    required = [f["name"] for f in fields if f.get("required")]
    params = [f"{f['name']}({f['type']})" for f in fields] or spec.get("parameters", [])
    opening = [f["name"] for f in body.get("opening_fields", []) if isinstance(f, dict) and f.get("name")]
    slots = [s["id"] for s in body["slots"]]
    sources = ("scope(key=开单字段)、proposal(办理时填写)、const(value=固定值)、slot_files(slot,filename,handler)、"
               "slot_data(slot,key,handler)。多能力前序步骤请指定 handler，文件参数不支持 slot_data")
    return (
        f"目标参数：{', '.join(params) or '无'}；必填：{', '.join(required) or '无'}。"
        f"可用来源：{sources}。开单字段：{', '.join(opening) or '无'}；草稿步骤 ID：{', '.join(slots) or '无'}。"
        'input_bindings 格式 {"参数名":{"from":"scope","key":"开单字段名"}}，仅绑定已声明参数，request 由系统生成。'
    )


def operate(templates, actor, tid, name, args, *, editor="human"):
    if name in {"ForgeSealedHandler", "TestSealedHandler", "SaveToSealedLibrary"}:
        templates.access.require_connector_admin(actor)
    detail = templates.get(actor, tid)
    draft = detail["draft"]
    body = draft["body"]
    if name in {"UndoLampBoard", "RedoLampBoard"}:
        with templates.store.tx() as db:
            templates.store.rewind(db, tid, actor, args.get("draft_no"), reverse=name == "RedoLampBoard")
        return templates.get(actor, tid)
    if name == "ReadLampBoard":
        if args.get("trial_handler"):
            templates.access.require_connector_admin(actor)
            return templates.store.last_trial(actor, tid, args["trial_handler"])
        return {"draft": draft, "materials": detail["materials"], "audit": detail.get("audit")}
    if name == "ReadBoardMaterial":
        return templates.material(actor, tid, args["sha256"])["text"]
    if name == "RunTemplateContractCheck":
        return detail["audit"]
    if name == "TestSealedHandler":
        return templates.forge.test(tid, args["name"], args.get("sample") or {}, actor=actor)
    if name == "ListSealedLibrary":
        if templates.access.can_manage_connectors(actor):
            return {"tools": templates.list_library(actor, kind=args.get("kind"))}
        return {"tools": [t for t in templates.connectors.design_tools() if not args.get("kind") or t["kind"] == args["kind"]]}
    if name == "SaveToSealedLibrary":
        hname = str(args.get("handler") or args.get("name") or "").strip()
        spec = (body.get("forged_handlers") or {}).get(hname)
        if not spec:
            raise ValueError("当前模板草稿中找不到该连接器能力：" + hname)
        lib_name = str(args.get("library_name") or hname).strip()
        return templates.save_library_tool(
            actor,
            lib_name,
            spec,
            title=str(args.get("title") or lib_name),
            description=str(args.get("description") or ""),
            source_template_id=tid,
        )
    if args.get("draft_no") != draft["draft_no"]:
        raise Conflict(f"草稿已更新，当前 draft_no={draft['draft_no']}。请重读草稿，保留人工修改后再调整相关步骤。")
    if name == "ApplyLampBoard":
        spec = args.get("board") if isinstance(args.get("board"), dict) else args
        allowed_top = {
            "title",
            "kind",
            "domain",
            "trigger_hint",
            "tags",
            "opening_fields",
            "slots",
            "routes",
            "goals",
            "select",
            "readonly_tools",
            "starter_skills",
            "visibility",
            "sources",
        }
        previous_caps = [cap for s in body["slots"] for cap in slot_capabilities(s)]
        for key in allowed_top:
            if key in spec and (spec[key] is not None or key == "visibility"):
                body[key] = spec[key]
        # Ensure clean defaults for routes & goals if omitted so one-shot declaration lands cleanly.
        for index, slot in enumerate(body.get("slots") or []):
            if not isinstance(slot, dict) or not slot.get("id"):
                raise ValueError(f"第 {index + 1} 个步骤缺少 id，草稿未改动")
        slots = [dict(s) for s in body.get("slots") or []]
        for s in slots:
            try:
                _validate_slot_expected_files(s)
            except ValueError as exc:
                raise ValueError(f"步骤 {s['id']} · {exc}") from exc
        slot_ids = [str(s["id"]) for s in slots]
        slot_confirm_ids = [str(s["id"]) for s in slots if s.get("confirm")]
        body["slots"] = slots
        _discard_unused_handlers(body, previous_caps)
        routes = [r for r in (body.get("routes") or []) if isinstance(r, dict) and r.get("id")]
        if not routes and slot_ids:
            routes = [{"id": "standard", "label": "标准路线", "steps": slot_ids, "confirm": list(slot_confirm_ids)}]
        for r in routes:
            if not r.get("steps") and slot_ids:
                r["steps"] = list(slot_ids)
            explicit_confirm = [s for s in (r.get("confirm") or []) if s in r["steps"]]
            for cid in slot_confirm_ids:
                if cid in r["steps"] and cid not in explicit_confirm:
                    explicit_confirm.append(cid)
            r["confirm"] = explicit_confirm
        body["routes"] = routes
        raw_goals = body.get("goals")
        if isinstance(raw_goals, dict):
            goals = dict(raw_goals)
        elif isinstance(raw_goals, list):
            slot_labels = {str(s["id"]): str(s.get("label") or s["id"]) for s in slots}
            goals = {str(g): slot_labels.get(str(g), str(g)) for g in raw_goals if str(g).strip()}
        else:
            goals = {}
        for r in routes:
            goals.setdefault(r["id"], "完整路线")
        for s in slots:
            if s.get("stoppable"):
                goals.setdefault(s["id"], s.get("label") or s["id"])
        body["goals"] = goals
        if not isinstance(body.get("select"), list):
            body["select"] = []
        raw_fields = body.get("opening_fields")
        if isinstance(raw_fields, list):
            norm_fields = []
            for index, item in enumerate(raw_fields, 1):
                f = dict(item) if isinstance(item, dict) else {}
                fname = str(f.get("name") or f.get("key") or f.get("id") or "").strip()
                if not fname:
                    raise ValueError(f"第 {index} 个开单字段缺少 name")
                f["name"] = fname
                f.pop("key", None)
                f.pop("id", None)
                norm_fields.append(f)
            body["opening_fields"] = norm_fields
    elif name == "UpdateBoardMeta":
        allowed = {
            "title",
            "kind",
            "goals",
            "routes",
            "select",
            "domain",
            "trigger_hint",
            "tags",
            "opening_fields",
            "readonly_tools",
            "starter_skills",
            "visibility",
            "sources",
        }
        for key, value in args["meta"].items():
            if key not in allowed:
                raise ValueError("未知工单模板属性 " + key)
            body[key] = value
    elif name == "UpsertLamp":
        slot = dict(args["lamp"])
        _validate_slot_expected_files(slot)
        if not slot.get("id"):
            raise ValueError("请提供要修改的步骤 lamp.id")
        sid = slot["id"]
        old = next((s for s in body["slots"] if s["id"] == sid), None)
        if (slot.get("kind") or (old or {}).get("kind")) == "sub_order":
            if args.get("confirm") or slot.get("confirm"):
                raise ValueError("子工单节点不支持额外人工确认，请在子模板内部设置确认边界")
            # Changing a delivery node into a sub-order also removes its old gate.
            for r in body["routes"]:
                r["confirm"] = [s for s in r.get("confirm", []) if s != sid]
            if old:
                old.pop("confirm", None)
        if old is None:
            body["slots"].append(slot)
        else:
            old.update(slot)
        if not body["routes"]:
            body["routes"].append({"id": "default", "label": "默认路线", "steps": [], "confirm": []})
            body["goals"]["default"] = "完整路线"
        route = None
        if old is None or "route" in args:
            if "route" not in args and len(body["routes"]) > 1:
                raise ValueError("新增步骤有多条可选路线，请用 route 指定归属")
            rid = args.get("route", body["routes"][0]["id"])
            route = next((r for r in body["routes"] if r["id"] == rid), None)
            if not route:
                raise ValueError("路线不存在")
            if sid not in route["steps"]:
                route["steps"].append(sid)
        if "confirm" in args:
            targets = [route] if route else [r for r in body["routes"] if sid in r["steps"]]
            if len(targets) > 1:
                raise ValueError("该步骤属于多条路线，请用 route 指定要调整确认点的路线")
            for target in targets:
                if sid in target["steps"]:
                    target["confirm"] = [s for s in target.get("confirm", []) if s != sid] + (
                        [sid] if args["confirm"] else []
                    )
        if slot.get("stoppable"):
            body["goals"][sid] = slot.get("label", sid)
        if args.get("source"):
            body.setdefault("sources", {})[sid] = args["source"]
    elif name == "ReorderLamps":
        route = next((r for r in body["routes"] if r["id"] == args["route"]), None)
        if not route or sorted(route["steps"]) != sorted(args["steps"]):
            raise Conflict("排序中本路线的每个步骤必须恰好出现一次")
        route["steps"] = args["steps"]
    elif name == "RemoveLamp":
        sid = args["step"]
        removed = [c for s in body["slots"] if s["id"] == sid for c in slot_capabilities(s)]
        body["slots"] = [s for s in body["slots"] if s["id"] != sid]
        _discard_unused_handlers(body, removed)
        for r in body["routes"]:
            r["steps"] = [s for s in r["steps"] if s != sid]
            r["confirm"] = [s for s in r.get("confirm", []) if s != sid]
        body["goals"].pop(sid, None)
        body.setdefault("sources", {}).pop(sid, None)
    elif name == "ForgeSealedHandler":
        from pulla.work.sealed_runner import validate

        handler_name = str(args.get("name") or "").strip()
        if not handler_name:
            raise ValueError("请提供系统能力名称 name")
        spec_raw = args.get("spec")
        if isinstance(spec_raw, str):
            import json as _json

            try:
                spec_raw = _json.loads(spec_raw)
            except ValueError:
                raise ValueError(
                    'spec 必须是合法 JSON 对象（不能是普通字符串），例如 {"driver":"http_declarative","kind":"action","allowed_hosts":["api.example.com"],"test":{"execute":"https://api.example.com/..."}}'
                ) from None
        body.setdefault("forged_handlers", {})[handler_name] = validate(spec_raw)
    elif name in {"AdoptSealedLibraryTool", "BindConnectorCapability"}:
        if name == "BindConnectorCapability":
            templates.access.require_connector_admin(actor)
        admin = templates.access.can_manage_connectors(actor)
        lib_name = str(args.get("library_name") or args.get("name") or "").strip()
        if admin:
            tool = templates.get_library_tool(actor, lib_name)
        else:
            tool = next((t for t in templates.connectors.design_tools() if t["name"] == lib_name), None)
            if not tool:
                raise ValueError("请用 ListSealedLibrary 查找可选的企业连接器能力名称")
        sid = args.get("step")
        node = next((s for s in body["slots"] if s["id"] == sid), None)
        replace = bool(args.get("replace")) or str(args.get("mode") or "").lower() == "replace"
        try:
            if not node and (sid or not admin or name == "BindConnectorCapability"):
                raise ValueError("找不到要绑定的步骤")
            bindings = args.get("input_bindings", {})
            if not isinstance(bindings, dict):
                raise ValueError("input_bindings 需要按参数名映射的对象")
            existing_caps = slot_capabilities(node) if node else []
            if not admin:
                if not existing_caps and node.get("kind") in {"capture", "action"} and node["kind"] != tool["kind"]:
                    raise ValueError("请选择目标节点和同类型的企业连接器能力")
                new_cap = {
                    "kind": tool["kind"],
                    "connector_tool": lib_name,
                    "input_bindings": bindings,
                    **({"title": tool["title"]} if tool.get("title") else {}),
                }
                if replace:
                    updated_caps = [new_cap]
                else:
                    match_idx = next((i for i, c in enumerate(existing_caps) if c.get("connector_tool") == lib_name), -1)
                    updated_caps = list(existing_caps)
                    if match_idx >= 0:
                        updated_caps[match_idx] = {**updated_caps[match_idx], **new_cap}
                    else:
                        updated_caps.append(new_cap)
                _sync_slot_capabilities(node, updated_caps)
                if not node.get("expected_files"):
                    node["expected_files"] = [tool.get("default_output_file") or "any_file"]
            else:
                match_idx = (
                    next(
                        (
                            i
                            for i, c in enumerate(existing_caps)
                            if (args.get("as_name") and c.get("handler") == args["as_name"])
                            or (tool.get("connector_id") and c.get("connector_tool") == tool["name"])
                        ),
                        -1,
                    )
                    if node
                    else -1
                )
                if args.get("as_name"):
                    target_name = str(args["as_name"]).strip()
                elif match_idx >= 0 and existing_caps[match_idx].get("handler"):
                    target_name = str(existing_caps[match_idx]["handler"])
                elif tool.get("connector_id") and sid:
                    target_name = _cap_handler_name(sid, tool["name"], existing_caps, replace=replace)
                else:
                    target_name = lib_name
                spec = dict(tool["spec"])
                if tool.get("connector_id"):
                    spec = templates.connectors.binding(tool["connector_id"], lib_name, bindings)["spec"]
                body.setdefault("forged_handlers", {})[target_name] = spec
                if node:
                    new_cap = {
                        "handler": target_name,
                        "kind": tool["kind"],
                        **({"connector_tool": tool["name"], "input_bindings": spec["input_bindings"]} if tool.get("connector_id") else {}),
                        **({"title": tool["title"]} if tool.get("title") else {}),
                    }
                    if replace:
                        updated_caps = [new_cap]
                    else:
                        updated_caps = list(existing_caps)
                        if match_idx >= 0:
                            updated_caps[match_idx] = new_cap
                        else:
                            updated_caps.append(new_cap)
                    _sync_slot_capabilities(node, updated_caps)
                    if tool.get("connector_id") and not node.get("expected_files"):
                        node["expected_files"] = [tool.get("default_output_file") or "any_file"]
            if replace:
                _discard_unused_handlers(body, existing_caps)
            result = templates.save_draft(actor, tid, body, base_revision=draft["draft_no"], editor=editor)
        except ValueError as exc:
            raise ValueError(f"{exc}。{_binding_help(body, tool)}") from exc
        # A partial draft can save successfully while its route audit still rejects a mapping.
        if any(issue.get("code", "").startswith(f"binding:{sid}:") for issue in result.get("issues", [])):
            result["binding_help"] = _binding_help(body, tool)
        return result
    elif name == "UnbindConnectorCapability":
        sid = str(args.get("step") or "").strip()
        node = next((s for s in body["slots"] if s["id"] == sid), None)
        if not node:
            raise ValueError("找不到要解绑的步骤")
        target_h = str(args.get("handler") or "").strip()
        target_ref = str(args.get("connector_tool") or args.get("capability_name") or "").strip()
        existing_caps = slot_capabilities(node)
        matched = [c for c in existing_caps
                   if (not target_h or c.get("handler") == target_h)
                   and (not target_ref or c.get("connector_tool") == target_ref
                        or c.get("connector_tool", "").endswith("." + target_ref))]
        if not matched or not (target_h or target_ref):
            raise ValueError("该步骤上找不到指定的绑定能力")
        if len(matched) > 1:
            choices = "、".join(f"{c.get('handler')} ({c.get('connector_tool')})" for c in matched)
            raise ValueError(f"匹配到多个能力，请指定完整 handler 或 connector_tool：{choices}")
        kept = [c for c in existing_caps if c is not matched[0]]
        _sync_slot_capabilities(node, kept)
        if not kept:
            node["kind"] = "delivery"
        _discard_unused_handlers(body, matched)
    elif name == "DraftStarterSkill":
        body["starter_skill_draft"] = {"name": args["name"], "body": args["body"]}
        body["starter_skills"] = list(dict.fromkeys([*body.get("starter_skills", []), args["name"]]))
    else:
        raise ValueError("未知工单模板操作")
    if editor == "mcp":
        return templates.save_draft(actor, tid, templates._business_body(body), base_revision=draft["draft_no"],
                                    editor=editor, bindings_only=True)
    return templates.save_draft(actor, tid, body, base_revision=draft["draft_no"], editor=editor)
