"""Work-order service. The two surfaces (person and executor) share this API.

This module depends on packs and storage, nowhere on an Agent SDK.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pulla.persist import postgres_enabled
from pulla.work.locations import OrderLocations

from pulla.work.errors import Conflict, Missing
from pulla.work.pack import BusinessPack
from pulla.work.registry import Registry
from pulla.work.store import Store
from pulla.work.sub_orders import SubOrders


class WorkService(SubOrders):
    """Isolate each work kind in SQLite files or scoped PostgreSQL relations."""

    def __init__(self, path, registry: Registry, *, access=None, environ=None):
        from pulla.templates.access import Access
        self.access = access or Access(frozenset())
        self.path = Path(path)
        self.registry = registry
        self._environ = environ
        self._sub_locks_guard = RLock()
        self._sub_locks = {}
        self._dispatch_kinds: dict[str, str] = {}
        self._locations = None if postgres_enabled() else OrderLocations()
        self._stores = {pack.kind: self._new_store(pack) for pack in registry}

    def public_base_url(self) -> str:
        env = os.environ if self._environ is None else self._environ
        return str(env.get("PULLA_PUBLIC_BASE_URL") or "").strip().rstrip("/")

    def _new_store(self, pack):
        return Store(
            self.path / f"{pack.kind}.sqlite",
            pack,
            registry=self.registry,
            locations=self._locations,
            public_base_url=self.public_base_url,
        )

    def candidate_kinds(self, *, owner=None, parents=(), order_id=None):
        kinds = self.kinds()
        if not kinds:
            return []
        if self._locations is not None:
            return self._locations.candidates(self, kinds, owner=owner, parents=parents, order_id=order_id)
        with self.store(kinds[0]).tx(False) as db:
            return db.candidate_kinds(kinds, owner=owner, parents=parents, order_id=order_id)

    def pack(self, kind: str) -> BusinessPack:
        return self.registry.get(kind)

    def store(self, kind: str) -> Store:
        try:
            current = self.pack(kind)
        except Missing:
            versions = self.registry.versions(kind)
            if not versions:
                raise
            current = self.registry.get(kind, version=max(versions))
        if kind not in self._stores:
            # A pack registered after construction is still served.
            self._stores.setdefault(kind, self._new_store(current))
        else:
            # Keep the store's current pack in sync when a new version becomes current.
            existing = self._stores[kind]
            if existing.pack is not current:
                existing.pack = current
                existing.labels = current.labels()
        return self._stores[kind]

    def drop_store(self, kind: str) -> None:
        """Drop a cached store for an unregistered, unused kind."""
        self._stores.pop(kind, None)
        if self._locations is None:
            return
        self._locations.forget(kind)
        for suffix in (".sqlite", ".sqlite-wal", ".sqlite-shm"):
            p = self.path / f"{kind}{suffix}"
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass

    def kinds(self) -> list[str]:
        known = set(self._stores) | set(self.registry.archived_kinds())
        try:
            known.update(pack.kind for pack in self.registry)
        except TypeError:
            pass
        return sorted(known)

    def _binding_batches(self, bindings):
        ids_by_kind = {}
        for kind, oid in bindings:
            if kind and oid:
                ids_by_kind.setdefault(kind, set()).add(oid)
        for kind, ids in ids_by_kind.items():
            try:
                store = self.store(kind)
            except Missing:
                continue
            keys = list(ids)
            for offset in range(0, len(keys), 500):
                batch = keys[offset:offset + 500]
                yield kind, store, batch, ",".join("?" for _ in batch)

    def session_briefs(self, actor, bindings):
        """Fetch only owned, indexed orders, batched by work store."""
        briefs = {}
        for kind, store, batch, marks in self._binding_batches(bindings):
            with store.tx(False) as db:
                for row in db.execute(
                    "SELECT id,subject,intent,status,revision FROM work_ledger_index "
                    f"WHERE owner=? AND id IN ({marks})", [actor, *batch],
                ):
                    briefs[kind, row["id"]] = dict(row)
        return briefs

    def queue_stages(self, actor, bindings):
        """Read queue status without opening orders or triggering sub-order reconciliation."""
        from pulla.work import archive, line

        stages = {}
        for kind, store, batch, marks in self._binding_batches(bindings):
            try:
                with store.tx(False) as db:
                    rows = db.execute(
                        "SELECT i.id,i.status,r.step AS review_step,"
                        "CASE WHEN i.status='in_progress' THEN w.body END AS body "
                        "FROM work_ledger_index i JOIN work w ON w.id=i.id AND w.owner=i.owner "
                        "LEFT JOIN line_review r ON r.work_id=i.id AND r.revision=i.revision "
                        f"WHERE i.owner=? AND i.id IN ({marks})", [actor, *batch],
                    )
                    for row in rows:
                        key = kind, row["id"]
                        if row["status"] != "in_progress":
                            stages[key] = {"goal_met": "done", "pending": "frozen"}.get(row["status"], "unknown")
                            continue
                        try:
                            doc = archive.read_document(db, row["body"])
                            step = line.current(doc)
                            if not step:
                                continue
                            if ((step in doc["actions"] and step == row["review_step"])
                                    or (step in doc["needs_confirm"] and doc["slots"].get(step))):
                                stages[key] = "waiting_confirm"
                            elif store.pack_for(doc).slot(step).kind == "delivery":
                                stages[key] = "needs_delivery"
                            else:
                                stages[key] = "in_progress"
                        except (Missing, KeyError, ValueError, TypeError):
                            logging.getLogger(__name__).warning("Unreadable queue entry %s/%s", *key, exc_info=True)
            except Exception:
                logging.getLogger(__name__).warning("Queue status unavailable for %s", kind, exc_info=True)
        return stages

    def list_for(self, actor: str, kind: str | None = None, limit: int = 50) -> list[dict]:
        # Merge lightweight index rows globally before rendering any order bodies.
        from pulla.work import archive

        candidates = []
        kinds = [kind] if kind else self.candidate_kinds(owner=actor)
        for item_kind in kinds:
            try:
                store = self.store(item_kind)
            except Missing:
                continue
            with store.tx(False) as db:
                candidates.extend((stamp, oid, item_kind) for stamp, oid in db.execute(
                    "SELECT updated,id FROM work_ledger_index WHERE owner=? ORDER BY updated DESC,id DESC LIMIT ?",
                    (actor, limit),
                ))
        page = [(k, oid) for _, oid, k in sorted(candidates, reverse=True)[:limit]]
        items = {}
        for k, store, ids, marks in self._binding_batches(page):
            with store.tx(False) as db:
                rows = db.execute(f"SELECT id,body FROM work WHERE owner=? AND id IN ({marks})", [actor, *ids])
                for oid, body in rows:
                    doc = archive.read_document(db, body)
                    if not doc.get("deleted_at"):
                        view = store.render(doc)
                        items[k, oid] = {"id": oid, **{key: view[key] for key in (
                            "order_id", "kind", "intent", "subject", "status", "revision", "next"
                        )}}
        return [items[key] for key in page if key in items]

    def template_tags(self, kind, defaults=()):
        if self.access.directory:
            policy = self.access.directory.template_policy(kind)
            if policy.get("updated_at"):
                return policy["tags"]
        return list(defaults)

    @staticmethod
    def _preview_route(pack):
        routes = pack.routes or ()
        return next((r for r in routes if r.id in {"standard", "default"}), None) or max(
            routes, key=lambda r: len(r.steps), default=None
        )

    def _route_lamps(self, pack, route):
        slots = {s.id: s for s in pack.slots}
        lamps = []
        for sid in route.steps:
            spec = slots.get(sid)
            if not spec:
                continue
            lamp = dict(id=sid, label=spec.label, kind=spec.kind, confirm=sid in route.confirm,
                        optional=bool(spec.optional), stoppable=bool(spec.stoppable),
                        expected_files=list(spec.expected_files))
            if spec.kind == "sub_order":
                lamp["sub_kind"] = spec.sub_kind
                lamp["sub_title"] = self.store(spec.sub_kind).pack.title if spec.sub_kind in self.kinds() else spec.sub_kind
            lamps.append(lamp)
        return lamps

    def template_preview(self, actor, kind):
        """Published business steps only. No drafts, handler settings or opening side effects."""
        self.access.require_template_use(actor, kind)
        pack = self.pack(kind)
        chosen = self._preview_route(pack)
        return {
            "version": pack.version,
            "default_route": chosen.id if chosen else None,
            "descriptions": pack.descriptions(),
            "routes": [
                {"id": route.id, "label": pack.route_labels.get(route.id) or route.label,
                 "steps": self._route_lamps(pack, route)}
                for route in pack.routes
            ],
        }

    def visible_template_count(self, actor, *, access=None):
        return len((access or self.access).template_scope(actor, self.registry.kinds()))

    def catalogue(self, connector_labels=None, *, actor=None, verified_tools=None, summary=False):
        return self.catalogue_page(connector_labels, actor=actor, verified_tools=verified_tools, summary=summary)["templates"]

    @staticmethod
    def _pack_capability_summary(p: BusinessPack, connector_labels=None) -> tuple[list[str], list[str], set[str], list[str], list[dict]]:
        systems: list[str] = []
        cap_labels: list[str] = []
        refs: set[str] = set()
        sources = []
        search_terms: list[str] = []
        for slot in p.slots:
            if slot.kind not in {"capture", "action"}:
                continue
            caps = slot.bound_capabilities()
            if caps:
                for cap in caps:
                    h_obj = (p.action_handlers(slot.id) if cap.kind == "action" else p.capture_handlers(slot.id)).get(cap.name)
                    ref = (getattr(h_obj, "spec", {}) or {}).get("connector_tool") or cap.connector_tool
                    if ref:
                        refs.add(ref)
                        slug = ref.split(".", 1)[0]
                        sys_name = p.connector_names.get(ref) or (connector_labels or {}).get(slug, slug)
                        if sys_name and sys_name not in systems:
                            systems.append(sys_name)
                        search_terms.extend((ref, slug, ref.split(".", 1)[-1]))
                    title = p.capability_title(slot.id, cap.name, h_obj)
                    if title == cap.name and slot.label:
                        title = slot.label
                    sources.append({"step": slot.id, "step_label": slot.label, "handler": cap.name,
                                    "title": title, "kind": cap.kind, "connector_tool": ref,
                                    "system": sys_name if ref else ""})
                    if title and title not in cap_labels:
                        cap_labels.append(title)
                    if cap.name:
                        search_terms.extend((cap.name, cap.name.rsplit(".", 1)[-1]))
            else:
                handler = (p.actions if slot.kind == "action" else p.captures).get(slot.id)
                ref = (getattr(handler, "spec", {}) or {}).get("connector_tool") or slot.connector_tool
                if ref:
                    refs.add(ref)
                    slug = ref.split(".", 1)[0]
                    sys_name = p.connector_names.get(ref) or (connector_labels or {}).get(slug, slug)
                    if sys_name and sys_name not in systems:
                        systems.append(sys_name)
                    search_terms.extend((ref, slug, ref.split(".", 1)[-1]))
                if ref:
                    sources.append({"step": slot.id, "step_label": slot.label, "handler": slot.handler or "",
                                    "title": slot.label, "kind": slot.kind, "connector_tool": ref, "system": sys_name})
                if slot.label and slot.label not in cap_labels:
                    cap_labels.append(slot.label)
        search_terms.extend(systems)
        search_terms.extend(cap_labels)
        return systems, cap_labels, refs, search_terms, sources

    def catalogue_page(self, connector_labels=None, *, actor=None, access=None, verified_tools=None,
                       query="", kind=None, offset=0, limit=None, summary=False, preferred=()):
        packs = [p for p in self.registry if not kind or p.kind == kind]
        if preferred:
            rank = {key: n for n, key in enumerate(preferred)}
            packs.sort(key=lambda p: rank.get(p.kind, len(rank)))
        scope = (access or self.access).template_scope(actor, (p.kind for p in packs))
        terms = query.casefold().split()
        items = []
        total = 0
        for p in packs:
            if p.kind not in scope:
                continue
            rule = scope[p.kind]
            tags = rule.get("tags", list(p.tags))
            systems, cap_labels, refs, cap_terms, sources = self._pack_capability_summary(p, connector_labels=connector_labels)
            if terms:
                haystack = " ".join((p.kind, p.domain, p.title, p.trigger_hint, *tags, *cap_terms)).casefold()
                if not all(term in haystack for term in terms):
                    continue
            total += 1
            if total <= offset or (limit is not None and len(items) >= limit):
                continue
            if summary:
                items.append(dict(
                    kind=p.kind, title=p.title, version=p.version, domain=p.domain, tags=tags,
                    visibility=p.visibility, trigger_hint=p.trigger_hint, opening_fields=list(p.opening_fields),
                    connector_names=systems[:4], sealed_capabilities=cap_labels[:8], capability_sources=sources,
                ))
                continue
            routes = list(p.routes or ())
            chosen = self._preview_route(p)
            lamps = self._route_lamps(p, chosen) if chosen else []
            items.append(
                dict(
                    connector_names=systems,
                    sealed_capabilities=cap_labels[:8], capability_sources=sources,
                    connector_unverified=verified_tools is not None and bool(refs - verified_tools),
                    kind=p.kind,
                    title=p.title,
                    version=p.version,
                    route_count=len(routes), route_lengths={r.id:len(r.steps) for r in routes},
                    access_mode=rule.get("access_mode", "all"),
                    route_labels=p.route_labels or {r.id: r.label for r in routes},
                    default_route_label=(p.route_labels.get(chosen.id) or chosen.label) if chosen else "",
                    lamps=lamps,
                    **{**p.metadata(), "tags": tags},
                )
            )
        return {"templates": items, "total": total, "more": offset + len(items) < total}

    def advance_captures(self, actor, kind, order_id):
        if not self.access.can_access_template(actor, kind):
            return self.read(actor, kind, order_id)
        store = self.store(kind)
        from pulla.work.line import current, stale_receipt
        from pulla.work.parameters import proposal_fields
        doc = store.read(actor, order_id)
        step = current(doc)
        if step and not doc["pending"] and step not in doc["slots"] and not any(
            not stale_receipt(doc, step, r) for r in doc.get("receipts", {}).get(step, ())
        ):
            pack_obj = store.pack_for(doc)
            slot = pack_obj.slot(step)
            if slot.kind == "capture" and len(slot.bound_capabilities()) == 1:
                spec = getattr(pack_obj.captures.get(step), "spec", {})
                if not any(f["required"] for f in proposal_fields(spec)):
                    try:
                        self.capture(actor, kind, order_id, step, revision=doc["revision"])
                    except Exception as exc:
                        return self.read(actor, kind, order_id) | {"capture_notice": {"step": step, "message": str(exc)}}
        return self.read(actor, kind, order_id)

    def skip(self, actor, kind, order_id, step, reason=None, revision=None, *, allow_required=False):
        return self._mutate("skip", actor, kind, order_id, step, reason, revision=revision, allow_required=allow_required)

    def template(self, kind: str):

        return self.pack(kind).template()

    def preview_opening(self, kind: str, intent: str, scope: dict):
        return self.preview_pack(self.pack(kind), intent, scope)

    @staticmethod
    def preview_pack(pack: BusinessPack, intent: str, scope: dict):
        kind = pack.kind
        available = pack.routes_for(scope)
        try:
            variant = pack.variant(scope)
        except Conflict:
            variant = available[0].id if available else None
        goals = []
        for route in available:
            for step in route.steps:
                if step in pack.goals or pack.slot(step).stoppable:
                    goals.append({"value": step, "label": pack.goals.get(step, pack.slot(step).label), "route": route.id})
            if route.id in pack.goals:
                goals.append({"value": route.id, "label": pack.goals[route.id], "route": route.id})
        # Unique goal values, first occurrence wins.
        seen, choices = set(), []
        for item in goals:
            if item["value"] not in seen:
                seen.add(item["value"])
                choices.append(item)
        return {
            "kind": kind,
            "intent": intent,
            "goal": scope.get("goal") or (choices[0]["value"] if choices else None),
            "capability_sources": WorkService._pack_capability_summary(pack)[-1],
            "route_type": variant, "version": pack.version, "title": pack.title,
            "visibility": pack.visibility,
            "opening_fields": list(pack.opening_fields),
            "routes": {item.id: list(item.steps) for item in available},
            "route_labels": {item.id: item.label for item in available},
            "choices": choices,
            "labels": pack.labels(),
        }

    def open(self, actor, kind, intent, scope, *, approved_goal, request_id=None, origin=None, expected_version=None):
        self.access.require_template_use(actor, kind)
        opening_pack = self.pack(kind)
        if expected_version is not None and opening_pack.version != expected_version:
            raise Conflict("模板已更新，请重新预览")
        store = self.store(kind)
        request_id = request_id or str(uuid4())
        with store.tx() as db:
            return store.open(
                db, actor, request_id, intent, dict(scope), origin, approved_goal=approved_goal, opening_pack=opening_pack
            )

    def read(self, actor, kind, order_id, revision=None):
        store = self.store(kind)
        doc = store.read(actor, order_id)
        if revision is None and doc.get("sub_orders"):
            with self._tree_lock(kind, order_id):
                self._reconcile_derived_sub_orders(actor, kind, doc)
        view = store.read_view(actor, order_id, revision=revision)
        if not self.access.can_access_template(actor, kind):
            view.update(can_write=False, can_approve=False, actions={}, preview=None)
        return self._enrich_lineage(actor, view)

    def record_reference(self, actor: str, kind: str, order_id: str, ref_type: str, ref_id: str, label: str = "") -> None:
        if not self.access.can_access_template(actor, kind):
            return
        try:
            self.store(kind).record_reference(order_id, ref_type, ref_id, label)
        except Exception:
            pass

    def _enrich_lineage(self, actor: str, view: dict, *, allow_enterprise: bool = False, is_admin: bool = False) -> dict:
        oid = view.get("order_id")
        if not oid:
            return view
        kind = view.get("kind")
        if kind:
            try:
                references = self.store(kind).references(oid)
                visible = []
                for reference in references:
                    if reference["type"] == "archived_work":
                        source_kind, _, source_id = reference["id"].partition(":")
                        if not self._lookup_brief(actor, source_id, kind=source_kind,
                                                  allow_enterprise=True, is_admin=is_admin):
                            continue
                    if reference["type"] == "parent_slot":
                        pk, po, _ = reference["id"].split(":", 2)
                        try:
                            self._visible_doc(actor, pk, po)
                        except Missing:
                            continue
                    visible.append(reference)
                view["references"] = visible
            except Exception:
                view.setdefault("references", [])
        continues = view.get("continues")
        if isinstance(continues, dict) and continues.get("order_id"):
            parent = self._lookup_brief(
                actor,
                continues["order_id"],
                kind=continues.get("kind"),
                allow_enterprise=True,
                is_admin=is_admin,
            )
            if parent:
                view["continues"] = parent
            else:
                view.pop("continues", None)
        view["continued_by"] = self._find_children(
            actor, oid, allow_enterprise=allow_enterprise, is_admin=is_admin
        )
        return self._enrich_sub_orders(actor, view)

    def _lookup_brief(
        self, actor: str, order_id: str, *, kind: str | None = None, allow_enterprise: bool = False, is_admin: bool = False
    ) -> dict | None:
        kinds = [kind] if kind else self.candidate_kinds(order_id=order_id)
        for item_kind in kinds:
            try:
                store = self.store(item_kind)
            except Missing:
                continue
            with store.tx(False) as db:
                row = db.execute(
                    "SELECT owner, body FROM work WHERE id=? AND body != ''", (str(order_id),)
                ).fetchone()
                if not row:
                    continue
                owner, raw = row[0], row[1]
                from pulla.work import archive

                doc = archive.read_document(db, raw)
                if doc.get("deleted_at"):
                    continue
                st = archive.status(doc)
                vis = store.pack_for(doc).visibility
                if owner != actor and not self.access.can_access_template(actor, item_kind):
                    continue
                if (
                    owner == actor
                    or is_admin
                    or (allow_enterprise and st == "goal_met" and vis == "enterprise_archive")
                ):
                    return {
                        "kind": item_kind,
                        "order_id": doc["order_id"],
                        "intent": doc.get("intent") or "",
                        "subject": doc.get("subject") or doc.get("intent") or "",
                        "status": st,
                        "owner": owner,
                    }
        return None

    def _find_children(
        self, actor: str, parent_id: str, *, allow_enterprise: bool = False, is_admin: bool = False
    ) -> list[dict]:
        children: list[dict] = []
        from pulla.work import archive

        for item_kind in self.candidate_kinds(parents=[parent_id]):
            try:
                store = self.store(item_kind)
            except Missing:
                continue
            with store.tx(False) as db:
                rows = db.execute(
                    "SELECT owner, body FROM work WHERE body != '' AND json_valid(body) "
                    "AND json_extract(body, '$.origin.continues')=? "
                    "AND json_extract(body, '$.deleted_at') IS NULL "
                    "ORDER BY updated DESC, id",
                    (str(parent_id),),
                ).fetchall()
                for owner, raw in rows:
                    if owner != actor and not self.access.can_access_template(actor, item_kind):
                        continue
                    doc = archive.read_document(db, raw)
                    st = archive.status(doc)
                    vis = store.pack_for(doc).visibility
                    if (
                        owner == actor
                        or is_admin
                        or (allow_enterprise and st == "goal_met" and vis == "enterprise_archive")
                    ):
                        children.append(
                            {
                                "kind": item_kind,
                                "order_id": doc["order_id"],
                                "intent": doc.get("intent") or "",
                                "subject": doc.get("subject") or doc.get("intent") or "",
                                "status": st,
                                "owner": owner,
                            }
                        )
        return children

    def read_artifact_text(self, actor, kind, order_id, sha: str, *, offset: int = 0, limit: int = 32000, revision=None, sheet=0, **table):
        return self.store(kind).read_artifact_text(
            actor, order_id, sha, offset=offset, limit=limit, revision=revision, sheet=sheet, **table
        )

    def save_dialogue_snapshot(self, kind: str, order_id: str, title: str, items: list[dict]) -> None:
        self.store(kind).save_dialogue_snapshot(order_id, title, items)

    def read_dialogue_snapshot(self, kind: str, order_id: str) -> dict | None:
        return self.store(kind).read_dialogue_snapshot(order_id)

    def orders_from_session(self, actor: str, session_id: str) -> list[tuple[str, str]]:
        """Return (kind, order_id) pairs opened from this session by actor."""
        found: list[tuple[str, str]] = []
        for item_kind in self.candidate_kinds(owner=actor):
            try:
                store = self.store(item_kind)
            except Missing:
                continue
            with store.tx(False) as db:
                rows = db.execute(
                    "SELECT id FROM work WHERE owner=? AND body != '' AND json_valid(body) "
                    "AND json_extract(body, '$.origin.session_id')=? "
                    "AND json_extract(body, '$.deleted_at') IS NULL",
                    (actor, str(session_id)),
                ).fetchall()
                for (oid,) in rows:
                    found.append((item_kind, oid))
        return found

    def writable(self, actor, kind, order_id):
        store = self.store(kind)
        if not self.access.can_access_template(actor, kind):
            # Ownership determines whether the caller may know that this order exists.
            with store.tx(False) as db:
                store.load(db, actor, order_id, access="read")
            from pulla.templates.access import Forbidden
            raise Forbidden("模板权限已变更，本人工单仅可查阅")
        return store

    def put(self, actor, kind, order_id, slot, data=None, files=None, uploads=None, *, revision=None, create_only=False,
            receipt_ids=None, confirm_modified_receipt=False, modification_note="", keep_open=False,
            confirm_stale_receipt=False, stale_receipt_note=""):
        return self._mutate("put", actor, kind, order_id, slot, data=data, files=files, uploads=uploads,
                            revision=revision, create_only=create_only, receipt_ids=receipt_ids, keep_open=keep_open,
                            confirm_modified_receipt=confirm_modified_receipt, modification_note=modification_note,
                            confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)

    def rename(self, actor, kind, order_id, subject, *, revision=None):
        self._mutate("rename", actor, kind, order_id, subject, revision=revision)
        return self.read(actor, kind, order_id)

    def confirm(self, actor, kind, order_id, stage, revision, *, authorize_dispatch=None):
        return self._mutate("confirm", actor, kind, order_id, stage, revision, authorize_dispatch=authorize_dispatch)

    def redo(self, actor, kind, order_id, step, reason=None, *, revision=None):
        return self._mutate("redo", actor, kind, order_id, step, reason, revision=revision)

    def close_step(self, actor, kind, order_id, step, reason=None, *, revision=None):
        return self._mutate("drop", actor, kind, order_id, step, reason, revision=revision)

    def restore_step(self, actor, kind, order_id, step, reason=None, *, revision=None):
        return self._mutate("restore", actor, kind, order_id, step, reason, revision=revision)

    def capture(self, actor, kind, order_id, step, proposal=None, *, revision=None, reads=None, handler_name: str | None = None, keep_open: bool | None = None):
        return self._mutate("capture", actor, kind, order_id, step, proposal, revision=revision, reads=reads, handler_name=handler_name, keep_open=keep_open)

    def prepare_action(self, actor, kind, order_id, step, proposal, *, editing_token=None, revision=None, handler_name: str | None = None, keep_open: bool | None = None, allow_repeat: bool = False):
        return self._mutate("prepare_action", actor, kind, order_id, step, proposal, editing_token=editing_token, revision=revision, handler_name=handler_name, keep_open=keep_open, allow_repeat=allow_repeat)

    def submit_action(
        self,
        actor,
        kind,
        order_id,
        step,
        *,
        token=None,
        user_confirmed=False,
        authorize_dispatch=None,
        keep_open: bool | None = None,
        auto_step: bool = False,
        step_auto_authorized: bool = False,
        session_id: str | None = None,
    ):
        return self._mutate(
            "submit_action",
            actor,
            kind,
            order_id,
            step,
            token=token,
            user_confirmed=user_confirmed,
            authorize_dispatch=authorize_dispatch,
            keep_open=keep_open,
            auto_step=auto_step,
            step_auto_authorized=step_auto_authorized,
            session_id=session_id,
        )

    def revoke_step_auto(self, actor, kind, order_id, step, *, revision=None):
        return self._mutate("revoke_step_auto", actor, kind, order_id, step, revision=revision)

    def is_step_auto(self, actor, kind, order_id, step) -> bool:
        try:
            return self.store(kind).is_step_auto(actor, order_id, step)
        except Exception:
            return False

    def complete_step(self, actor, kind, order_id, step, *, summary: str | None = None, revision=None, authorize_dispatch=None,
                      receipt_ids=None, confirm_stale_receipt=False, stale_receipt_note="", files=None, uploads=None,
                      confirm_modified_receipt=False, modification_note=""):
        return self._mutate("complete_step", actor, kind, order_id, step, summary=summary, revision=revision,
                            authorize_dispatch=authorize_dispatch, receipt_ids=receipt_ids, files=files, uploads=uploads,
                            confirm_modified_receipt=confirm_modified_receipt, modification_note=modification_note,
                            confirm_stale_receipt=confirm_stale_receipt, stale_receipt_note=stale_receipt_note)

    def reconcile(self, actor, kind, order_id, step, *, request_id: str | None = None):
        return self._mutate("reconcile", actor, kind, order_id, step, request_id=request_id)

    def resolve_pending(
        self, actor, kind, order_id, step, *, outcome: str, note: str, request_id: str | None = None, revision=None
    ):
        return self._mutate("resolve_pending", actor, kind, order_id, step, outcome=outcome, note=note, request_id=request_id, revision=revision
        )

    def put_artifact(self, actor, kind, order_id, body: bytes):
        return self.writable(actor, kind, order_id).put_artifact(actor, order_id, body)

    def get_artifact(self, actor, kind, order_id, sha: str):
        return self.store(kind).data(actor, order_id, sha)

    def history(self, actor, kind, order_id, before=None, limit=50, step=None):
        return self.store(kind).history(actor, order_id, before=before, limit=limit, step=step)

    def delete(self, actor, kind, order_id):
        return self._mutate("delete", actor, kind, order_id)

    def locate(self, actor, order_id):
        """Find which pack owns this order for this actor."""
        last = None
        for kind in self.candidate_kinds(owner=actor, order_id=order_id):
            try:
                return kind, self.read(actor, kind, order_id)
            except Missing as exc:
                last = exc
        raise last or Missing("没有这张工单")

    def _existing_stores(self):
        pg = postgres_enabled()
        for kind in self.kinds():
            if not pg and kind not in self._stores and not (self.path / f"{kind}.sqlite").is_file():
                continue
            try:
                yield kind, self.store(kind)
            except Missing:
                continue

    def find_async_dispatch(self, dispatch_id: str) -> tuple[str, dict] | None:
        key = str(dispatch_id or "").strip()
        if not key:
            return None
        with self._sub_locks_guard:
            cached_kind = self._dispatch_kinds.get(key)
        if cached_kind:
            try:
                row = self.store(cached_kind).get_async_dispatch(key)
                if row is not None:
                    return cached_kind, row
            except Missing:
                pass
        for kind, store in self._existing_stores():
            if kind == cached_kind:
                continue
            row = store.get_async_dispatch(key)
            if row is not None:
                with self._sub_locks_guard:
                    self._dispatch_kinds[key] = kind
                return kind, row
        return None

    def list_due_async_dispatches(self, *, now_dt=None, limit: int = 50) -> list[tuple[str, dict]]:
        due: list[tuple[str, dict]] = []
        for kind, store in self._existing_stores():
            for row in store.list_due_async_dispatches(now_dt=now_dt, limit=limit):
                with self._sub_locks_guard:
                    self._dispatch_kinds[row["dispatch_id"]] = kind
                due.append((kind, row))
        due.sort(key=lambda item: item[1].get("next_poll_at") or "")
        return due[:limit]

    def list_pending_async_deliveries(self, *, limit: int | None = 50) -> list[dict]:
        pending: list[dict] = []
        for kind, store in self._existing_stores():
            for item in store.list_pending_async_deliveries(limit=None if limit is None else limit - len(pending)):
                with self._sub_locks_guard:
                    self._dispatch_kinds[item["dispatch_id"]] = kind
                pending.append(item)
                if limit is not None and len(pending) >= limit:
                    return pending
        return pending

    def mark_async_delivery_done(self, kind: str, dispatch_id: str, receipt_id: str) -> bool:
        return self.store(kind).mark_async_delivery_done(dispatch_id, receipt_id)

    def ingest_async_webhook(
        self,
        dispatch_id: str,
        raw_bytes: bytes,
        content_type: str = "application/json",
        *,
        kind: str | None = None,
        row: dict | None = None,
        now_dt=None,
    ) -> dict:
        if kind is None or row is None:
            found = self.find_async_dispatch(dispatch_id)
            if found is None:
                return {"ok": False, "active": False, "recorded": False}
            kind, row = found
        store = self.store(kind)
        with self._tree_lock(kind, row["work_id"]):
            return store.ingest_async_receipt(
                row["actor"],
                row["work_id"],
                row["step"],
                row["request"],
                raw_bytes,
                content_type,
                dispatch_id=dispatch_id,
                now_dt=now_dt,
            )

    def poll_async_dispatch(self, kind: str, dispatch_id: str, *, now_dt=None) -> dict:
        store = self.store(kind)
        prepared = store.prepare_async_poll(dispatch_id, now_dt=now_dt)
        if prepared is None:
            return {"recorded": False, "closed": True}
        polled = store.execute_async_poll(prepared)
        order_id = prepared["dispatch"]["work_id"]
        with self._tree_lock(kind, order_id):
            return store.commit_async_poll(prepared, polled, now_dt=now_dt)
