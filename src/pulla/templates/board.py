"""Shared draft operations for the lamp editor and assistant tools."""

from pulla.work.errors import Conflict


def _validate_slot_expected_files(slot: dict) -> None:
    if "expected_files" not in slot or slot["expected_files"] is None:
        return
    raw = slot["expected_files"]
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item.strip() for item in raw):
        raise ValueError(
            'expected_files 必须是文件名或后缀字符串列表（如 ["report.md", "*.pdf"]），不能传对象或空值'
        )
    slot["expected_files"] = [item.strip() for item in raw]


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
        raise Conflict("草稿已更新，请先读取最新工单模板")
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
        for key in allowed_top:
            if key in spec and spec[key] is not None:
                body[key] = spec[key]
        # Ensure clean defaults for routes & goals if omitted so one-shot declaration lands cleanly.
        slots = [dict(s) for s in (body.get("slots") or []) if isinstance(s, dict) and s.get("id")]
        for s in slots:
            _validate_slot_expected_files(s)
        slot_ids = [str(s["id"]) for s in slots]
        slot_confirm_ids = [str(s["id"]) for s in slots if s.get("confirm")]
        body["slots"] = slots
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
            goals.setdefault(r["id"], "已达到本单目标。")
        for s in slots:
            if s.get("stoppable"):
                goals.setdefault(s["id"], s.get("label") or s["id"])
        body["goals"] = goals
        if not isinstance(body.get("select"), list):
            body["select"] = []
        raw_fields = body.get("opening_fields")
        if isinstance(raw_fields, list):
            norm_fields = []
            for item in raw_fields:
                if not isinstance(item, dict):
                    continue
                f = dict(item)
                fname = str(f.get("name") or f.get("key") or f.get("id") or "").strip()
                if fname:
                    f["name"] = fname
                    f.pop("key", None)
                    f.pop("id", None)
                    norm_fields.append(f)
            body["opening_fields"] = norm_fields[:3]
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
            body["goals"]["default"] = "已达到本单目标。"
        route = next(
            (r for r in body["routes"] if r["id"] == args.get("route", body["routes"][0]["id"])), None
        )
        if not route:
            raise ValueError("路线不存在")
        if sid not in route["steps"]:
            route["steps"].append(sid)
        if "confirm" in args:
            route["confirm"] = [s for s in route.get("confirm", []) if s != sid] + (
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
        body["slots"] = [s for s in body["slots"] if s["id"] != sid]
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
            if not any(s["id"] == args.get("step") for s in body["slots"]):
                raise ValueError("找不到要绑定的步骤")
        lib_name = str(args.get("library_name") or args.get("name") or "").strip()
        if not templates.access.can_manage_connectors(actor):
            node = next((s for s in body["slots"] if s["id"] == args.get("step")), None)
            selected = next((t for t in templates.connectors.design_tools() if t["name"] == lib_name), None)
            if not node or not selected or node["kind"] != selected["kind"]:
                raise ValueError("请选择目标节点和同类型的企业连接器能力")
            node.update(connector_tool=lib_name, input_bindings=args.get("input_bindings") or {},
                        expected_files=[selected["default_output_file"]])
            return templates.save_draft(actor, tid, body, base_revision=draft["draft_no"], editor=editor)
        tool = templates.get_library_tool(actor, lib_name)
        default_name = "connector." + args["step"] if tool.get("connector_id") and args.get("step") else lib_name
        target_name = str(args.get("as_name") or default_name).strip()
        spec = dict(tool["spec"])
        if tool.get("connector_id"):
            spec = templates.connectors.binding(tool["connector_id"], lib_name, args.get("input_bindings") or {})["spec"]
        body.setdefault("forged_handlers", {})[target_name] = spec
        if args.get("step"):
            slot = next((s for s in body.get("slots") or [] if s.get("id") == args["step"]), None)
            if slot is not None:
                if name == "BindConnectorCapability":
                    slot["kind"] = tool["kind"]
                slot["handler"] = target_name
                if tool.get("connector_id"):
                    slot.update(connector_tool=tool["name"], input_bindings=spec["input_bindings"],
                                expected_files=[tool["default_output_file"]])
    elif name == "DraftStarterSkill":
        body["starter_skill_draft"] = {"name": args["name"], "body": args["body"]}
        body["starter_skills"] = list(dict.fromkeys([*body.get("starter_skills", []), args["name"]]))
    else:
        raise ValueError("未知工单模板操作")
    return templates.save_draft(actor, tid, body, base_revision=draft["draft_no"], editor=editor)
