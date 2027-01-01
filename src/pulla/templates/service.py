"""Template catalogue. Drafts never open work orders; only published versions become packs."""

from __future__ import annotations

import json

from pulla.templates.access import Access, Forbidden
from pulla.templates.schema import (
    can_publish,
    draft_focus,
    draft_issues,
    normalize_draft,
    publish_blockers,
)
from pulla.templates.store import TemplateStore
from pulla.work.declaration import load_pack
from pulla.work.errors import Conflict, Missing
from pulla.work.handlers import HandlerRegistry
from pulla.work.hashing import fingerprint
from pulla.work.registry import Registry


RESERVED_KINDS = frozenset({"issue_triage", "general_delivery"})


def _editable(body):
    """A connector's live production address is not a change to the template."""
    from pulla.templates.forge import Forge

    result = {k: v for k, v in body.items() if k not in {"audit_summary", "sealed_services", "version"}}
    if result.get("forged_handlers"):
        result["forged_handlers"] = {
            name: Forge.test_definition(spec) if isinstance(spec, dict) and spec.get("connector_tool") else spec
            for name, spec in result["forged_handlers"].items()
        }
    return result


def draft_diff(previous: dict, current: dict) -> dict:
    """Compare editable business fields only. Runtime implementations may contain private settings."""
    def steps(body):
        result = {}
        for slot in body.get("slots", []):
            if not isinstance(slot, dict) or not slot.get("id"):
                continue
            sid = slot["id"]
            result[sid] = {**slot, "confirm": [r["id"] for r in body.get("routes", [])
                                                if isinstance(r, dict) and sid in (r.get("confirm") or [])]}
        return result

    def changes(before, after):
        return [{"field": key, "before": before.get(key), "after": after.get(key)}
                for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]

    old, new = steps(previous), steps(current)
    changed = []
    for sid, slot in new.items():
        if sid in old and (fields := changes(old[sid], slot)):
            changed.append({"id": sid, "label": slot.get("label", sid), "fields": fields})

    def routes(body):
        return {r["id"]: r.get("steps", []) for r in body.get("routes", []) if isinstance(r, dict) and r.get("id")}

    def metadata(body):
        fields = ("title", "description", "trigger_hint", "visibility", "domain", "tags",
                  "opening_fields", "starter_skills", "readonly_tools", "goals", "select")
        result = {k: body[k] for k in fields if k in body}
        for route in body.get("routes", []):
            if isinstance(route, dict) and route.get("id"):
                for key in ("label", "goal", "select", "stoppable", "available_when"):
                    if key in route:
                        result[f"routes.{route['id']}.{key}"] = route[key]
        return result

    return {"meta": changes(metadata(previous), metadata(current)),
            "added": [s for k, s in new.items() if k not in old],
            "removed": [s for k, s in old.items() if k not in new],
            "changed": changed, "order": changes(routes(previous), routes(current)),
            "unchanged": len(old.keys() & new.keys()) - len(changed)}


class TemplateService:
    def __init__(
        self,
        path,
        *,
        access: Access,
        handlers: HandlerRegistry,
        registry: Registry,
        work_service=None,
        forge_services=None, test_handlers=None,
        reserved_kinds: frozenset[str] = RESERVED_KINDS,
    ):
        self.store = TemplateStore(path)
        self.access = access
        self.handlers = handlers
        self.registry = registry
        self.work_service = work_service
        self.reserved_kinds = reserved_kinds
        from pulla.templates.forge import Forge
        self.forge = Forge(self.store, handlers, *forge_services, test_handlers=test_handlers) if forge_services else None
        from pulla.templates.connectors import Connectors
        self.connectors = Connectors(self)
        self.reload_published()

    def seed_builtin(self, declaration):
        kind, version = declaration["kind"], declaration["version"]
        with self.store.tx() as db:
            row = db.execute("SELECT template_id FROM template_version WHERE kind=? AND version=?", (kind,version)).fetchone()
            if row:
                tid = row[0]
            else:
                item = self.store.create_template(db,"Pulla",declaration["title"])
                tid = item["id"]
                body = normalize_draft(declaration)
                self.store.save_draft(db,tid,"Pulla",body,track=False)
                self.store.publish(db,tid,"Pulla",body,version)
            if self.store.get(db, tid)["status"] in {"disabled", "archived"}:
                self.registry.drop_current(kind)

    def _registry(self, body):
        return self.forge.registry(body, "prod") if self.forge else self.handlers

    def published_graph(self, db):
        from pulla.work.declaration import dump_declaration
        graph = {p.kind: dump_declaration(p) for p in self.registry}
        for item in self.store.list(db, include_archived=True):
            if item["kind"]:
                graph.pop(item["kind"], None)
            if item["status"] == "published" and item["current_version"]:
                graph[item["kind"]] = self.store.version(db, item["kind"], item["current_version"])["body"]
        return graph

    def require_admin(self, actor: str) -> str:
        return self.access.require_admin(actor)

    def require_designer(self, actor):
        return self.access.require_designer(actor)

    @staticmethod
    def _business_body(body):
        protected = {"forged_handlers", "sealed_services", "audit_summary", "sources", "readonly_tools", "hooks"}
        return {k: v for k, v in body.items() if k not in protected}

    def _bind_designer_draft(self, db, tid, body):
        previous = self.store.current_draft(db, tid)["body"]
        if any(body.get(key) for key in ("forged_handlers", "sealed_services", "audit_summary", "readonly_tools", "sources", "hooks")):
            raise Forbidden("只有管理员可以配置封印实现和系统工具")
        body = self._business_body(body)
        for key in ("sources", "readonly_tools", "hooks"):
            if key in previous:
                body[key] = previous[key]
        from pulla.work.declaration import slot_capabilities

        handlers = {}
        old_slots = {s["id"]: s for s in previous.get("slots", [])}
        for slot in body.get("slots", []):
            if not isinstance(slot, dict):
                continue
            raw_caps = slot.get("capabilities")
            if isinstance(raw_caps, list) and raw_caps:
                old = old_slots.get(slot["id"], {})
                old_caps = {c.get("handler"): c for c in slot_capabilities(old) if c.get("handler")}
                compiled_caps = []
                used_local: set[str] = set()
                for idx, cap in enumerate(raw_caps):
                    if not isinstance(cap, dict):
                        continue
                    ref = cap.get("connector_tool")
                    hname = cap.get("handler")
                    if ref:
                        item = self.store.get_library_tool(db, ref)
                        spec, _ = self.connectors._compiled(db, item["connector_id"], ref, cap.get("input_bindings"))
                        if not item["connector_id"]:
                            raise Forbidden("请从企业连接器中选用能力")
                        if len(raw_caps) == 1 and spec["kind"] != slot.get("kind"):
                            raise Forbidden("请选择同类型的企业连接器能力")
                        short = ref.split(".", 1)[-1] if "." in ref else ref
                        target_h = "connector." + slot["id"] if len(raw_caps) == 1 else f"connector.{slot['id']}.{short}"
                        if hname and old_caps.get(hname, {}).get("connector_tool") == ref:
                            target_h = hname  # Existing downstream bindings refer to this identity.
                        if target_h in used_local or target_h in handlers:
                            target_h = f"{target_h}_{idx + 1}"
                        if target_h in handlers:
                            raise Forbidden("连接器能力名称重复")
                        used_local.add(target_h)
                        handlers[target_h] = spec
                        compiled_caps.append({**cap, "handler": target_h, "kind": spec["kind"], "connector_tool": ref})
                    elif hname:
                        prev_cap = old_caps.get(hname)
                        if not prev_cap or prev_cap.get("connector_tool") or prev_cap.get("kind") != cap.get("kind"):
                            raise Forbidden("新增系统操作请从企业连接器中选用")
                        if hname in previous.get("forged_handlers", {}):
                            if hname in handlers:
                                raise Forbidden("连接器能力名称重复")
                            handlers[hname] = previous["forged_handlers"][hname]
                        compiled_caps.append(cap)
                slot["capabilities"] = compiled_caps
                if compiled_caps:
                    has_action = any(c.get("kind") == "action" for c in compiled_caps)
                    # Keep an explicit read-only declaration for the same draft checks as an admin.
                    if slot.get("kind") != "capture":
                        slot["kind"] = "action" if has_action else "capture"
                    primary = next((c for c in compiled_caps if c.get("kind") == slot["kind"]), compiled_caps[0])
                    slot["handler"] = primary.get("handler", "")
                    if primary.get("connector_tool"):
                        slot["connector_tool"] = primary["connector_tool"]
                    if isinstance(primary.get("input_bindings"), dict):
                        slot["input_bindings"] = primary["input_bindings"]
                continue
            ref, handler = slot.get("connector_tool"), slot.get("handler")
            if ref:
                item = self.store.get_library_tool(db, ref)
                spec, _ = self.connectors._compiled(db, item["connector_id"], ref, slot.get("input_bindings"))
                if not item["connector_id"] or spec["kind"] != slot.get("kind"):
                    raise Forbidden("请选择同类型的企业连接器能力")
                handler = slot["handler"] = "connector." + slot["id"]
                if handler in handlers:
                    raise Forbidden("连接器能力名称重复")
                handlers[handler] = spec
            elif handler:
                old = old_slots.get(slot["id"], {})
                if old.get("handler") != handler or old.get("kind") != slot.get("kind") or old.get("connector_tool"):
                    raise Forbidden("新增系统操作请从企业连接器中选用")
                if handler in previous.get("forged_handlers", {}):
                    if handler in handlers:
                        raise Forbidden("连接器能力名称重复")
                    handlers[handler] = previous["forged_handlers"][handler]
        if handlers:
            body["forged_handlers"] = handlers
        return body

    def reload_published(self):
        """Hot-plug every currently published (not disabled/archived) template into the work registry."""
        with self.store.tx(False) as db:
            templates = self.store.list(db, include_archived=True)
            versions = []
            for item in templates:
                if not item["current_version"] or not item["kind"]:
                    continue
                versions.append(self.store.version(db, item["kind"], item["current_version"]))
                # Also keep older versions available for already-opened orders.
                for entry in self.store.list_versions(db, item["id"]):
                    versions.append(entry)
        seen = set()
        for entry in versions:
            key = (entry["kind"], entry["version"])
            if key in seen:
                continue
            seen.add(key)
            if key[0] in self.registry and self.registry.get(key[0]).version is None:
                # A handwritten built-in occupies this kind; do not overwrite it.
                continue
            try:
                existing = self.registry.get(key[0], version=key[1])
            except Missing:
                existing = None
            if existing is not None:
                continue
            pack = load_pack(entry["body"], handlers=self._registry(entry["body"]), version=entry["version"])
            current = None
            try:
                current = self.registry.get(pack.kind)
            except Missing:
                current = None
            as_current = current is None or (
                current.version is not None and pack.version is not None and pack.version >= current.version
            )
            # Disabled or archived templates should not be current.
            row = next((item for item in templates if item["id"] == entry["template_id"]), None)
            if row and row["status"] in {"disabled", "archived"}:
                as_current = False
            if as_current and row and row["current_version"] != entry["version"]:
                as_current = False
            self.registry.register(pack, as_current=as_current)

    def _verified_tools(self, db):
        verified = {r[0] for r in db.execute(
            "SELECT name FROM sealed_library WHERE connector_id<>'' AND verified_at<>''"
        )}
        # MCP endpoint or tool permissions can also change outside the connector editor.
        if self.forge:
            for row in db.execute("SELECT name,driver,spec,verified_at,verified_snapshot FROM sealed_library "
                                  "WHERE connector_id<>'' AND verified_at<>'' AND driver='mcp_sealed'"):
                tool = {**dict(row), "spec": json.loads(row["spec"])}
                if not self.forge.verified_connector(tool):
                    verified.discard(tool["name"])
        return verified

    def catalogue(self, actor):
        return self.catalogue_page(actor)["templates"]

    def catalogue_page(self, actor, *, summary=False, **filters):
        if summary:
            return self.work_service.catalogue_page(actor=actor, summary=True, **filters)
        with self.store.tx(False) as db:
            labels = {r[0]: r[1] for r in db.execute("SELECT slug,name FROM enterprise_connector")}
            verified = self._verified_tools(db)
        return self.work_service.catalogue_page(labels, actor=actor, verified_tools=verified, **filters)

    def list(self, actor: str) -> list[dict]:
        self.require_designer(actor)
        with self.store.tx(False) as db:
            items = self.store.list(db)
            verified = self._verified_tools(db)
            policies = self.access.template_scope(actor, (item["kind"] for item in items if item.get("kind")))
            populated = set(self.work_service.candidate_kinds()) if self.work_service else set()
            return [self._summary(item, db=db, verified=verified, policies=policies, populated=populated) for item in items]

    def create(self, actor: str, *, title: str = "") -> dict:
        self.require_designer(actor)
        with self.store.tx() as db:
            item = self.store.create_template(db, actor, title=title)
            draft = self.store.current_draft(db, item["id"])
            conversation = self.store.conversation(db, item["id"])
        return self._detail(actor, item, draft=draft, conversation=conversation)

    def get(self, actor: str, template_id: str, *, since=None) -> dict:
        self.require_designer(actor)
        with self.store.tx(False) as db:
            item = self.store.get(db, template_id)
            draft_no = self.store.current_draft_no(db, template_id)
            if since is not None:
                # Draft/material writes advance template.updated_at. A dependency-only
                # change also invalidates the board without replacing unsaved edits.
                marker = db.execute(
                    "SELECT (SELECT count(*) FROM handler_test WHERE template_id=?),"
                    "(SELECT max(failed_at) FROM handler_trial_failure WHERE template_id=?),"
                    "(SELECT max(published_at) FROM template_version),"
                    "(SELECT max(updated_at) FROM enterprise_connector),"
                    "(SELECT count(*) FROM sealed_library),(SELECT max(updated_at) FROM sealed_library),"
                    "(SELECT max(verified_at) FROM sealed_library)", (template_id, template_id),
                ).fetchone()
                token = fingerprint([template_id, draft_no, item["updated_at"], item["current_version"],
                                     item["status"], self.access.can_manage_connectors(actor), *marker])
                if since == token:
                    return {"unchanged": True, "sync_token": token}
            draft = self.store.draft_at(db, template_id, draft_no)
            conversation = self.store.conversation(db, template_id)
            turns = self.store.turns(db, conversation["id"]) if since is None else None
            materials = self.store.list_materials(db, template_id)
            versions = self.store.list_versions(db, template_id, bodies=False)
        result = self._detail(
            actor, item, draft=draft, conversation=conversation, turns=turns, materials=materials, versions=versions
        )
        if since is not None:
            result["sync_token"] = token
        return result

    def save_draft(self, actor: str, template_id: str, body: dict, *, base_revision=None, editor="human", bindings_only=False) -> dict:
        self.require_designer(actor)
        draft_body = normalize_draft(body)
        with self.store.tx() as db:
            current = self.store.current_draft_no(db, template_id)
            if base_revision is not None and current != base_revision:
                raise Conflict(f"草稿已由其他编辑者更新，当前 draft_no={current}。请载入新修订后再修改。")
            if "visibility" not in body:
                previous = self.store.current_draft(db, template_id)["body"]
                draft_body["visibility"] = previous.get("visibility", "enterprise_archive")
            if bindings_only or not self.access.can_manage_connectors(actor):
                draft_body = self._bind_designer_draft(db, template_id, draft_body)
            saved = self.store.save_draft(db, template_id, actor, draft_body,editor=editor)
            item = self.store.get(db, template_id)
        return self._detail(actor, item, draft=saved)

    def begin_revision(self, actor: str, template_id: str, *, from_version: int | None = None) -> dict:
        """Start a new conversation whose draft is based on a published version."""
        self.require_designer(actor)
        with self.store.tx() as db:
            item = self.store.get(db, template_id)
            if not item["kind"] or not item["current_version"]:
                raise Conflict("还没有已发布版本可以开下一版")
            version = from_version if from_version is not None else item["current_version"]
            published = self.store.version(db, item["kind"], version)
            self.store.save_draft(db, template_id, actor, normalize_draft(published["body"]))
            self.store.start_conversation(db, template_id, actor)
        return self.get(actor, template_id)

    def upload_material(self, actor: str, template_id: str, filename: str, body: bytes, media_type: str = "") -> dict:
        self.require_designer(actor)
        with self.store.tx() as db:
            return self.store.put_material(db, template_id, actor, filename, body, media_type)

    def material(self, actor: str, template_id: str, sha: str) -> dict:
        self.require_designer(actor)
        with self.store.tx(False) as db:
            item = self.store.material(db, template_id, sha)
            if not self.access.can_manage_connectors(actor) and item.get("uploaded_by") != actor:
                raise Missing("没有这份来源材料")
            return item

    def list_materials(self, actor: str, template_id: str) -> list[dict]:
        self.require_designer(actor)
        with self.store.tx(False) as db:
            materials = self.store.list_materials(db, template_id)
        return materials if self.access.can_manage_connectors(actor) else [m for m in materials if m.get("uploaded_by") == actor]

    def add_turn(self, actor: str, template_id: str, role: str, body: dict) -> dict:
        self.require_designer(actor)
        with self.store.tx() as db:
            conversation = self.store.conversation(db, template_id)
            return self.store.add_turn(db, conversation["id"], role, body)

    def turns(self, actor: str, template_id: str) -> list[dict]:
        self.require_admin(actor)
        with self.store.tx(False) as db:
            conversation = self.store.conversation(db, template_id)
            return self.store.turns(db, conversation["id"])

    def handlers_catalogue(self, actor: str) -> list[dict]:
        self.require_admin(actor)
        return self.handlers.catalogue()

    def list_library(self, actor: str, *, kind: str | None = None) -> list[dict]:
        self.access.require_connector_admin(actor)
        with self.store.tx(False) as db:
            return [self._library_view(db, item) for item in self.connectors.tools(db, kind=kind)]

    def _library_view(self, db, item):
        if item["connector_id"]:
            from pulla.templates.connectors import compile_spec
            item["spec"] = compile_spec(self.connectors._system(db, item["connector_id"]), item, allow_unconfigured=True)
        return item

    def get_library_tool(self, actor: str, name: str) -> dict:
        self.access.require_connector_admin(actor)
        with self.store.tx(False) as db:
            return self._library_view(db, self.store.get_library_tool(db, name))

    def save_library_tool(
        self,
        actor: str,
        name: str,
        spec: dict,
        *,
        title: str = "",
        description: str = "",
        source_template_id: str | None = None,
    ) -> dict:
        self.access.require_connector_admin(actor)
        from pulla.work.sealed_runner import validate

        validated = validate(spec)
        with self.store.tx() as db:
            grouped = db.execute("SELECT connector_id FROM sealed_library WHERE name=?", (name,)).fetchone()
            if grouped and grouped[0]:
                raise Conflict("请在所属企业连接器中编辑能力")
            return self.store.upsert_library_tool(
                db,
                actor,
                name,
                title=title or name,
                description=description,
                spec=validated,
                source_template_id=source_template_id,
            )

    def delete_library_tool(self, actor: str, name: str) -> None:
        self.access.require_connector_admin(actor)
        with self.store.tx() as db:
            self.store.delete_library_tool(db, name)

    def publish(self, actor: str, template_id: str, *, confirmed: bool, draft_no=None, once=False) -> dict:
        self.require_designer(actor)
        if not confirmed:
            raise Conflict("请在设计台确认发布")
        with self.store.tx() as db:
            item = self.store.get(db, template_id)
            draft = self.store.current_draft(db, template_id)
            body = normalize_draft(draft["body"])
            self._require_unique_title(db, template_id, body["title"], body["kind"])
            if draft_no is not None and draft["draft_no"] != draft_no:
                raise Conflict("发布预览已过期，请重新核对")
            if once and item["current_version"]:
                published = self.store.version(db, item["kind"], item["current_version"])
                if _editable(published["body"]) == _editable(body):
                    raise Conflict("此草稿已发布")
            if self.forge:
                body.pop("sealed_services",None)
                audit = self.forge.audit(db, template_id, body, seal=True, published=self.published_graph(db))
                body["audit_summary"] = audit
                blockers = audit["issues"]
            else:
                blockers = publish_blockers(body, self.handlers, self.published_graph(db))
            if blockers:
                raise Conflict("还不能发布：" + blockers[0]["message"])
            kind = body["kind"]
            if kind in self.reserved_kinds and not item["current_version"]:
                raise Conflict(f"「{kind}」是内置示例，请换一个 kind")
            load_pack(body, handlers=self._registry(body), require_handlers=True)
            version = self.store.next_version(db, kind)
            published = self.store.publish(db, template_id, actor, body, version)
        pack = load_pack(published["body"], handlers=self._registry(published["body"]), version=published["version"])
        self.registry.register(pack, as_current=True)
        return {
            "kind": published["kind"],
            "version": published["version"],
            "published_at": published["published_at"],
            "published_by": published["published_by"],
            "ref": f"{published['kind']}/{published['version']}",
        }

    def disable(self, actor: str, template_id: str) -> dict:
        self.require_designer(actor)
        with self.store.tx() as db:
            item = self.store.disable(db, template_id, actor)
            summary = self._summary(item, db=db)
        if item["kind"]:
            self.registry.drop_current(item["kind"])
        return summary

    def enable(self, actor: str, template_id: str) -> dict:
        self.require_designer(actor)
        with self.store.tx() as db:
            item = self.store.enable(db, template_id, actor)
            published = self.store.version(db, item["kind"], item["current_version"])
            self._require_unique_title(db, template_id, published["body"]["title"], item["kind"])
            summary = self._summary(item, db=db)
        kind, version = published["kind"], published["version"]
        try:
            self.registry.set_current(kind, version)
        except Missing:
            pack = load_pack(published["body"], handlers=self._registry(published["body"]), version=version)
            self.registry.register(pack, as_current=True)
        return summary

    def _require_unique_title(self, db, template_id, title, kind):
        # Compare published versions, not unfinished drafts. The transaction also
        # serializes competing publications before the in-memory registry refresh.
        rows = db.execute(
            "SELECT v.body FROM template t JOIN template_version v "
            "ON v.kind=t.kind AND v.version=t.current_version "
            "WHERE t.status='published' AND t.id!=?", (template_id,),
        ).fetchall()
        other_titles = [json.loads(row[0])["title"] for row in rows]
        other_titles += [p.title for p in self.registry if p.kind != kind]
        if title.strip() in {name.strip() for name in other_titles}:
            raise Conflict(f"已有启用的工单模板「{title.strip()}」，请修改模板名称后再发布或启用")

    def delete(self, actor: str, template_id: str) -> dict:
        """Hard-delete templates with zero orders; archive-delete templates with historical orders."""
        self.require_admin(actor)
        with self.store.tx() as db:
            item = self.store.get(db, template_id)
            kind = item.get("kind") or ""
            total_orders = sum(self._order_counts(kind).values()) if item.get("current_version") else 0
            if total_orders == 0:
                self.store.delete_template(db, template_id, include_versions=True)
                mode = "deleted"
            else:
                self.store.archive_template(db, template_id)
                mode = "archived"
        if kind:
            if mode == "deleted":
                self.registry.unregister(kind)
                if self.work_service is not None and hasattr(self.work_service, "drop_store"):
                    self.work_service.drop_store(kind)
            else:
                self.registry.drop_current(kind)
        return {
            "ok": True,
            "id": template_id,
            "title": item.get("title") or "",
            "mode": mode,
            "order_count": total_orders,
        }

    def versions(self, actor: str, template_id: str) -> list[dict]:
        self.require_designer(actor)
        with self.store.tx(False) as db:
            item = self.store.get(db, template_id)
            entries = self.store.list_versions(db, template_id)
        counts = self._order_counts(item.get("kind")) if entries else {}
        result = []
        for entry in entries:
            result.append(
                {
                    "kind": entry["kind"],
                    "version": entry["version"],
                    "ref": f"{entry['kind']}/{entry['version']}",
                    "published_at": entry["published_at"],
                    "published_by": entry["published_by"],
                    "is_current": item["current_version"] == entry["version"] and item["status"] == "published",
                    "order_count": counts.get(entry["version"], 0),
                    "body": entry["body"] if self.access.can_manage_connectors(actor) else self._business_body(entry["body"]),
                }
            )
        return result

    def issues(self, body: dict) -> list[dict[str, str]]:
        return draft_issues(body, self.handlers)

    def focus(self, body: dict) -> str:
        return draft_focus(body, self.handlers)

    def ready_to_publish(self, body: dict) -> bool:
        return can_publish(body, self.handlers)

    def touch(self, kind: str):
        with self.store.tx() as db:
            self.store.touch(db, kind)

    def _order_counts(self, kind: str, *, by_status=False) -> dict:
        if not kind or self.work_service is None:
            return {}
        try:
            store = self.work_service.store(kind)
        except Missing:
            return {}
        # The ledger removes deleted orders in the same transaction as the revision.
        with store.tx(False) as db:
            key = "status" if by_status else "version"
            return dict(db.execute(f"SELECT {key},count(*) FROM work_ledger_index GROUP BY {key}").fetchall())

    def _preview_body(self, db, item: dict) -> dict:
        if item.get("kind") and item.get("current_version"):
            try:
                return self.store.version(db, item["kind"], item["current_version"])["body"]
            except Missing:
                pass
        try:
            return self.store.current_draft(db, item["id"])["body"]
        except Missing:
            return {}

    def _lamp_preview(self, body: dict) -> tuple[str, int, list[dict]]:
        domain = (body.get("domain") or "general").strip() or "general"
        routes = body.get("routes") or []
        slots = {s.get("id"): s for s in (body.get("slots") or []) if isinstance(s, dict) and s.get("id")}
        lamps: list[dict] = []
        if routes:
            primary = max(
                routes,
                key=lambda r: (
                    r.get("id") in {"standard", "default"},
                    len(r.get("steps") or []),
                ),
            )
            confirm_set = set(primary.get("confirm") or [])
            for step_id in primary.get("steps") or []:
                s = slots.get(step_id)
                if not s:
                    continue
                kind = s.get("kind") or "delivery"
                lamps.append(
                    {
                        "id": step_id,
                        "label": s.get("label") or step_id,
                        "kind": kind,
                        "confirm": kind == "action" or step_id in confirm_set,
                        "optional": bool(s.get("optional")),
                        "stoppable": bool(s.get("stoppable")),
                    }
                )
        elif slots:
            for step_id, s in slots.items():
                kind = s.get("kind") or "delivery"
                lamps.append(
                    {
                        "id": step_id,
                        "label": s.get("label") or step_id,
                        "kind": kind,
                        "confirm": kind == "action",
                        "optional": bool(s.get("optional")),
                        "stoppable": bool(s.get("stoppable")),
                    }
                )
        for lamp in lamps:
            if lamp["kind"] == "sub_order":
                target = slots[lamp["id"]].get("sub_kind", "")
                lamp.update(sub_kind=target, sub_title=self.registry.get(target).title if target in self.registry else target)
        return domain, len(routes), lamps

    def _summary(self, item: dict, *, db=None, verified=None, policies=None, populated=None) -> dict:
        body = {}
        domain = "general"
        route_count = 0
        counts = {}
        lamps: list[dict] = []
        if db is not None:
            body = self._preview_body(db, item)
            if verified is None:
                verified = self._verified_tools(db)
            domain, route_count, lamps = self._lamp_preview(body)
            if item.get("kind") and item.get("current_version") and (populated is None or item["kind"] in populated):
                counts = self._order_counts(item["kind"], by_status=True)
        from pulla.work.declaration import slot_capabilities

        handlers = body.get("forged_handlers", {})
        refs = {
            c.get("connector_tool") or handlers.get(c.get("handler"), {}).get("connector_tool")
            for s in body.get("slots", [])
            if isinstance(s, dict)
            for c in (slot_capabilities(s) or [{"handler": s.get("handler"), "connector_tool": s.get("connector_tool")}])
        }
        kind = item.get("kind") or body.get("kind") or ""
        if policies is not None:
            policy = policies.get(kind, {})
        else:
            policy = self.access.directory.template_policy(kind) if kind and self.access.directory else {}
            if not policy.get("updated_at"):
                policy = {}
        return {
            "tags": policy.get("tags", body.get("tags", [])),
            "access_mode": policy.get("access_mode", "all"),
            "access_groups": len(policy.get("allowed_groups", [])),
            "access_members": len(policy.get("allowed_actors", [])),
            "id": item["id"],
            "kind": kind,
            "title": item["title"] or "未命名模板",
            "status": item["status"],
            "current_version": item["current_version"],
            "ref": f"{item['kind']}/{item['current_version']}" if item["kind"] and item["current_version"] else "",
            "domain": domain,
            "route_count": route_count,
            "connector_unverified": bool(refs - {None, ""} - (verified or set())),
            "order_count": sum(counts.values()),
            "archived_count": counts.get("goal_met", 0),
            "active_count": counts.get("in_progress", 0) + counts.get("pending", 0),
            "lamps": lamps,
            "created_at": item["created_at"],
            "updated_at": item["updated_at"],
            "last_used_at": item["last_used_at"],
            "created_by": item["created_by"],
        }

    def _detail(self, actor, item, *, draft=None, conversation=None, turns=None, materials=None, versions=None):
        body = (draft or {}).get("body") or normalize_draft(None)
        data = self._summary(item)
        data["draft"] = {
            "draft_no": (draft or {}).get("draft_no"),
            "created_at": (draft or {}).get("created_at"),
            "created_by": (draft or {}).get("created_by"),
            "editor": (draft or {}).get("editor") or "human",
            "body": body,
        }
        with self.store.tx(False) as db:
            data["manage_connectors"] = self.access.can_manage_connectors(actor)
            version = item.get("current_version")
            published = self.store.version(db, item["kind"], version)["body"] if version else {}
            data["pending_publication"] = bool(version and _editable(body) != _editable(published))
            if data["pending_publication"]:
                data["draft_diff"] = draft_diff(published, body)
            undo, redo = self.store.cursor(db,item["id"])
            data.update(can_undo=bool(undo), can_redo=bool(redo))
        if self.forge:
            try:
                with self.store.tx(False) as db:
                    audit = self.forge.audit(db, item["id"], body, published=self.published_graph(db))
            except (ValueError, SyntaxError) as exc:
                audit = {"ok":False, "issues":[{"code":"invalid","message":str(exc)}], "handlers":{}}
            data.update(audit=audit, issues=audit["issues"], warnings=audit.get("warnings", []))
        else:
            from pulla.templates.schema import sub_order_audit
            with self.store.tx(False) as db:
                nested_issues, warnings = sub_order_audit(body, self.published_graph(db))
            data.update(issues=draft_issues(body, self.handlers, warnings=warnings) + nested_issues, warnings=warnings)
        data["ready"] = not data["issues"]
        data["focus"] = data["issues"][0]["message"] if data["issues"] else "草稿已齐，可以发布。"
        if conversation is not None:
            data["conversation_id"] = conversation["id"]
        if turns is not None:
            data["turns"] = [
                {"seq": turn["seq"], "role": turn["role"], "body": turn["body"], "created_at": turn["created_at"]}
                for turn in turns
            ]
        if materials is not None:
            data["materials"] = materials
        if versions is not None:
            counts = self._order_counts(item.get("kind")) if versions else {}
            data["versions"] = [
                {
                    "kind": entry["kind"],
                    "version": entry["version"],
                    "ref": f"{entry['kind']}/{entry['version']}",
                    "published_at": entry["published_at"],
                    "published_by": entry["published_by"],
                    "order_count": counts.get(entry["version"], 0),
                }
                for entry in versions
            ]
        if not data["manage_connectors"]:
            data["draft"]["body"] = self._business_body(body)
            if "audit" in data:
                data["audit"] = {k: data["audit"][k] for k in ("ok", "issues", "warnings", "prod_ready", "test_ready", "checked_routes", "runtime_readiness") if k in data["audit"]}
            data.pop("turns", None)
            if "materials" in data:
                data["materials"] = [m for m in data["materials"] if m.get("uploaded_by") == actor]
        return data


# Re-export so callers can catch the same exception.
__all__ = ["RESERVED_KINDS", "TemplateService", "Forbidden"]
