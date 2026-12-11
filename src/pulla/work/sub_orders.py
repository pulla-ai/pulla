"""Cross-order orchestration owned by WorkService, never by the line engine.

The parent's live link is authoritative. Reverse references are an index, so an
interrupted cross-database write cannot keep a detached child locked forever.
"""

from contextlib import contextmanager
from threading import RLock

from pulla.work import archive, line
from pulla.work.errors import Conflict, Frozen, Missing
from pulla.work.ledger import Ledger
from pulla.work.view import _slot_provenance


class MissingOpeningFields(ValueError):
    def __init__(self, fields):
        message = "子工单还需补填：" + "、".join(f.get("label") or f["name"] for f in fields)
        self.detail = {"reason": "missing_opening_fields", "message": message, "missing_opening_fields": fields}
        super().__init__(message)


class SubOrders:
    """Mixin for WorkService; all public operations retain actor authorization."""

    def _order_doc(self, kind, oid):
        store = self.store(kind)
        with store.tx(False) as db:
            row = db.execute("SELECT owner FROM work WHERE id=?", (oid,)).fetchone()
            if not row:
                raise Missing("没有这张工单")
            return store.load(db, row[0], oid)

    def _visible_doc(self, actor, kind, oid):
        store = self.store(kind)
        with store.tx(False) as db:
            owner = Ledger(self, self.access)._visible_owner(db, actor, kind, oid, require_goal_met=False)
            return store.load(db, owner, oid)

    def _parents(self, kind, oid):
        for pk, po, step in self.store(kind).parent_slot_references(oid):
            try:
                parent = self._order_doc(pk, po)
            except Missing:
                continue
            link = parent.get("sub_orders", {}).get(step) or {}
            if step in parent["line"] and (link.get("kind"), link.get("order_id"), link.get("mode")) == (kind, oid, "derived"):
                yield pk, po, step, parent

    def _ancestor_keys(self, kind, oid, visited=None):
        visited = set() if visited is None else visited
        if (kind, oid) in visited:
            return visited
        visited.add((kind, oid))
        for pk, po, _, _ in self._parents(kind, oid):
            self._ancestor_keys(pk, po, visited)
        return visited

    def require_same_work_tree(self, actor, kind, order_id, target_kind, target_order_id):
        # Authorize both orders before traversing their live derived links.
        self.store(kind).read(actor, order_id)
        self.store(target_kind).read(actor, target_order_id)
        if not self._ancestor_keys(kind, order_id).intersection(self._ancestor_keys(target_kind, target_order_id)):
            raise Conflict("只能在当前工单及同一棵派生工单树内切换，不能切换到无关工单")

    @contextmanager
    def _tree_lock(self, kind, oid):
        # Independent work orders do not wait on another user's network call.
        key, seen = (kind, oid), set()
        while key not in seen:
            seen.add(key)
            parents = list(self._parents(*key))
            if not parents:
                break
            key = parents[0][:2]
        with self._sub_locks_guard:
            lock = self._sub_locks.setdefault(key, RLock())
        with lock:
            yield

    def _assert_ancestors_mutable(self, kind, order_id, *, visited=None):
        visited = set() if visited is None else visited
        if (kind, order_id) in visited:
            return
        visited.add((kind, order_id))
        for pk, po, step, parent in self._parents(kind, order_id):
            labels = self.store(pk).labels_for(parent)
            line._frozen(parent, labels)
            try:
                line.protect_downstream(parent, labels, step)
            except Conflict as exc:
                raise Conflict(f"上层工单「{parent.get('subject') or parent['intent']}」下游已完成不可逆外部写入，"
                               "不能修改此子工单，请基于当前事实开启后续补正工单") from exc
            later = parent["line"][parent["line"].index(step) + 1:]
            if later:
                self._assert_children_mutable(parent, later[0])
            self._assert_ancestors_mutable(pk, po, visited=visited)

    def _child_frozen(self, doc, visited=None):
        visited = set() if visited is None else visited
        key = (doc["kind"], doc["order_id"])
        if key in visited:
            return False
        visited.add(key)
        if doc.get("pending") or any(x.get("status") == "unresolved" for x in doc.get("unresolved_receipts", [])):
            return True
        for step, link in doc.get("sub_orders", {}).items():
            if step not in doc["line"] or link["mode"] != "derived":
                continue
            try:
                if self._child_frozen(self._order_doc(link["kind"], link["order_id"]), visited):
                    return True
            except Missing:
                pass
        return False

    def _assert_children_mutable(self, doc, step=None):
        affected = doc["line"][doc["line"].index(step):] if step in doc["line"] else doc["line"]
        for sid, link in doc.get("sub_orders", {}).items():
            if sid not in affected or link["mode"] != "derived":
                continue
            try:
                frozen = self._child_frozen(self._order_doc(link["kind"], link["order_id"]))
            except Missing:
                continue
            if frozen:
                raise Frozen(sid, [sid], "子工单存在未决外部请求，请先进入子单完成只读对账或人工核实")

    def _cleanup_detached(self, kind, oid, before, after):
        for step, link in before.get("sub_orders", {}).items():
            if link["mode"] == "derived" and after.get("sub_orders", {}).get(step) != link:
                self.store(link["kind"]).remove_reference(link["order_id"], "parent_slot", f"{kind}:{oid}:{step}")

    def _mutate(self, method, actor, kind, oid, *args, **kwargs):
        store = self.writable(actor, kind, oid)
        before = store.read(actor, oid)  # Authorize before inspecting any ancestors.
        with self._tree_lock(kind, oid):
            self._assert_ancestors_mutable(kind, oid)
            before = store.read(actor, oid)
            if method not in {"reconcile", "resolve_pending"}:
                self._assert_children_mutable(before, args[0] if args else None)
            result = getattr(store, method)(actor, oid, *args, **kwargs)
            if method == "delete":
                after = {"sub_orders": {}}
            else:
                after = store.read(actor, oid)
            self._cleanup_detached(kind, oid, before, after)
            if (parent := self._sync_ancestors(kind, oid)) and isinstance(result, dict):
                result["parent_lit"] = parent
            return result

    @staticmethod
    def _collect_child_terminal_files(child_doc, child_pack):
        files, fallback = [], False
        for step, state in line.states(child_doc).items():
            if state != line.DONE:
                continue
            value = child_doc["slots"].get(step) or {}
            kind = child_pack.slot(step).kind
            fallback |= (kind in {"capture", "action"} and _slot_provenance(child_doc, step, kind, value) == "self_reported")
            fallback |= bool(value.get("data", {}).get("sub_order", {}).get("has_fallback"))
            files.extend({**f, "from_step": step} for f in value.get("files", []))
        return files, bool(fallback)

    def _complete_child(self, parent, step, child, mode):
        ck, co = child["kind"], child["order_id"]
        cs = self.store(ck)
        files, fallback = self._collect_child_terminal_files(child, cs.pack_for(child))
        ps = self.store(parent["kind"])
        result = ps.complete_sub_order_slot(
            parent["owner"], parent["order_id"], step, child_kind=ck, child_order_id=co,
            child_revision=child["revision"], child_subject=child.get("subject") or child["intent"],
            mode=mode, truncated=child["line"] != child.get("plan", child["line"]), has_fallback=fallback,
            child_files=files, blob_loader=lambda sha: cs.data(child["owner"], co, sha))
        self._cleanup_detached(parent["kind"], parent["order_id"], parent, ps.read(parent["owner"], parent["order_id"]))
        return result

    def _sync_ancestors(self, kind, order_id, *, visited=None):
        visited = set() if visited is None else visited
        if (kind, order_id) in visited:
            return None
        visited.add((kind, order_id))
        try:
            child = self._order_doc(kind, order_id)
        except Missing:
            child = None
        highest = None
        for pk, po, step, parent in self._parents(kind, order_id):
            if child and archive.status(child) == "goal_met":
                result = self._complete_child(parent, step, child, "derived")
                highest = {"kind": pk, "order_id": po, "subject": result["subject"], "next": result["next"],
                           "step": step, "step_label": self.store(pk).labels_for(parent)[step]}
            elif step in parent["slots"]:
                self.store(pk).uncomplete_sub_order_slot(parent["owner"], po, step, reason="派生子工单已返工")
                self._cleanup_detached(pk, po, parent, self._order_doc(pk, po))
            higher = self._sync_ancestors(pk, po, visited=visited)
            highest = higher or highest
        return highest

    def _reconcile_derived_sub_orders(self, actor, parent_kind, parent_doc, visited=None):
        visited = set() if visited is None else visited
        key = (parent_kind, parent_doc["order_id"])
        if key in visited:
            return
        visited.add(key)
        for step, link in parent_doc.get("sub_orders", {}).items():
            if step not in parent_doc["line"]:
                continue
            try:
                child = self._order_doc(link["kind"], link["order_id"])
            except Missing:
                if link["mode"] == "derived":
                    self._sync_ancestors(link["kind"], link["order_id"])
                continue
            if link["mode"] == "derived":
                # Repair a crash between binding the parent and indexing the child.
                origin = child.get("origin") or {}
                if (origin.get("parent_kind"), origin.get("parent_order_id"), origin.get("parent_step")) != (*key, step):
                    continue
                cs = self.store(link["kind"])
                if (*key, step) not in cs.parent_slot_references(child["order_id"]):
                    cs.record_reference(child["order_id"], "parent_slot", f"{key[0]}:{key[1]}:{step}")
                self._reconcile_derived_sub_orders(actor, child["kind"], child, visited)
                self._sync_ancestors(child["kind"], child["order_id"])
            elif step not in parent_doc["slots"]:
                # An attached snapshot can also be interrupted after link commit.
                cs = self.store(child["kind"])
                with cs.tx(False) as db:
                    target = archive.document_at(db, child, link["attached_revision"])
                target["owner"] = child["owner"]
                self._complete_child(parent_doc, step, target, "attached")

    @staticmethod
    def _child_scope(parent, spec, child_pack, extra=None):
        scope = {key: parent["intent"] if source == "intent" else parent["scope"].get(source)
                 for key, source in spec.sub_scope_map}
        scope.update(extra or {})
        scope.setdefault("route", spec.sub_route or child_pack.variant(scope))
        scope.setdefault("goal", scope["route"])
        missing = [dict(f) for f in child_pack.opening_fields if f.get("required") and scope.get(f["name"]) in (None, "")]
        return scope, missing

    def _sub_parent(self, actor, kind, oid, step):
        store = self.writable(actor, kind, oid)
        doc = store.read(actor, oid)
        spec = store.pack_for(doc).slot(step)
        if spec.kind != "sub_order":
            raise Conflict("此节点不是子工单")
        line.require(doc, store.labels_for(doc), step)
        self._assert_ancestors_mutable(kind, oid)
        return doc, spec

    def spawn_sub_order(self, actor, parent_kind, parent_order_id, step, *, intent=None, scope=None, session_id=None):
        self.writable(actor, parent_kind, parent_order_id).read(actor, parent_order_id)
        with self._tree_lock(parent_kind, parent_order_id):
            parent, spec = self._sub_parent(actor, parent_kind, parent_order_id, step)
            link = parent.get("sub_orders", {}).get(step)
            if link:
                if link["mode"] != "derived":
                    raise Conflict("此节点已挂载归档快照")
                try:
                    child = self.read(actor, link["kind"], link["order_id"])
                except Missing:
                    self.redo(actor, parent_kind, parent_order_id, step, "原派生子单已删除，重新派生")
                    parent, spec = self._sub_parent(actor, parent_kind, parent_order_id, step)
                else:
                    return {"parent": self.read(actor, parent_kind, parent_order_id), "child": child, "reused": True}
            if line.current(parent) != step:
                raise Conflict("只能从当前待办节点派生子工单")
            self.access.require_template_use(actor, spec.sub_kind)
            try:
                child_pack = self.pack(spec.sub_kind)
            except Missing as exc:
                raise Conflict("子模板已停用或尚未发布，无法派生；仍可挂载历史归档子单") from exc
            if spec.sub_kind in {k for k, _ in self._ancestor_keys(parent_kind, parent_order_id)}:
                raise Conflict("不能循环嵌套子工单")
            scope, missing = self._child_scope(parent, spec, child_pack, scope)
            if missing:
                raise MissingOpeningFields(missing)
            child = self.open(actor, spec.sub_kind, intent or f"{parent.get('subject') or parent['intent']} · {spec.label}", scope,
                              approved_goal=scope["goal"], expected_version=child_pack.version,
                              request_id=f"sub:{parent_kind}:{parent_order_id}:{step}:{parent['revision']}",
                              origin={"kind": "sub_order", "session_id": session_id, "parent_kind": parent_kind,
                                      "parent_order_id": parent_order_id, "parent_step": step})
            self.store(parent_kind).bind_sub_order(actor, parent_order_id, step, spec.sub_kind, child["order_id"])
            self.store(spec.sub_kind).record_reference(child["order_id"], "parent_slot", f"{parent_kind}:{parent_order_id}:{step}")
            self.advance_captures(actor, spec.sub_kind, child["order_id"])
            return {"parent": self.read(actor, parent_kind, parent_order_id),
                    "child": self.read(actor, spec.sub_kind, child["order_id"]), "reused": False}

    def attach_sub_order(self, actor, parent_kind, parent_order_id, step, child_kind, child_order_id):
        self.writable(actor, parent_kind, parent_order_id).read(actor, parent_order_id)
        with self._tree_lock(parent_kind, parent_order_id):
            parent, spec = self._sub_parent(actor, parent_kind, parent_order_id, step)
            if child_kind != spec.sub_kind or (child_kind, child_order_id) in self._ancestor_keys(parent_kind, parent_order_id):
                raise Conflict("不能挂载自身、祖先或不同模板的工单")
            child = self._visible_doc(actor, child_kind, child_order_id)
            if archive.status(child) != "goal_met":
                raise Conflict("只能挂载已完工归档的子单")
            self.store(parent_kind).bind_sub_order(actor, parent_order_id, step, child_kind, child_order_id,
                                                   mode="attached", attached_revision=child["revision"])
            self._complete_child(self._order_doc(parent_kind, parent_order_id), step, child, "attached")
            lit = self._sync_ancestors(parent_kind, parent_order_id)
            view = self.read(actor, parent_kind, parent_order_id)
            if lit:
                view["parent_lit"] = lit
            return view

    def list_attachable_sub_orders(self, actor, parent_kind, parent_order_id, step, *, q="", limit=20, offset=0):
        _, spec = self._sub_parent(actor, parent_kind, parent_order_id, step)
        # A same-kind ancestor cannot exist in a published acyclic graph; runtime
        # filtering also protects old/imported declarations.
        excluded = self._ancestor_keys(parent_kind, parent_order_id)
        page = Ledger(self, self.access).search(actor, kind=spec.sub_kind, status="goal_met", q=q, limit=limit, offset=offset)
        page["items"] = [v for v in page["items"] if (v["kind"], v["order_id"]) not in excluded]
        return page

    def _enrich_sub_orders(self, actor, view):
        kind, oid = view["kind"], view["order_id"]
        chain, seen = [], {(kind, oid)}
        cursor = (kind, oid)
        while parents := list(self._parents(*cursor)):
            pk, po, step, parent = parents[0]
            if (pk, po) in seen:
                break
            seen.add((pk, po))
            try:
                self._visible_doc(actor, pk, po)
            except Missing:
                break
            chain.insert(0, {"kind": pk, "order_id": po, "subject": parent.get("subject") or parent["intent"],
                             "step": step, "step_label": self.store(pk).labels_for(parent)[step]})
            cursor = (pk, po)
        view["parent_chain"] = chain
        for row in view.get("steps", []):
            if row["kind"] != "sub_order":
                continue
            info = row.setdefault("sub_order", {})
            if not info.get("order_id"):
                try:
                    cp = self.pack(info["sub_kind"])
                    info["sub_title"] = cp.title
                    doc = self._order_doc(kind, oid)
                    spec = self.store(kind).pack_for(doc).slot(row["id"])
                    _, info["missing_opening_fields"] = self._child_scope(doc, spec, cp)
                    info["can_spawn"] = self.access.can_access_template(actor, cp.kind)
                except Missing:
                    info["can_spawn"] = False
                continue
            try:
                child = self._visible_doc(actor, info["sub_kind"], info["order_id"])
            except Missing:
                info["can_access"] = False
                continue
            info.update(can_access=True, sub_title=self.store(child["kind"]).pack_for(child).title)
            if info.get("mode") == "attached":
                info["latest_revision"] = child["revision"]
                continue
            state = line.states(child)
            current = line.current(child)
            info.update(subject=child.get("subject") or child["intent"], status=archive.status(child),
                        progress={"done": sum(s in {line.DONE, line.SKIPPED} for s in state.values()), "total": len(state)},
                        current_step_label=self.store(child["kind"]).labels_for(child).get(current, ""), frozen=self._child_frozen(child))
            if info["frozen"]:
                view.get("actions", {}).pop("SkipWorkStep", None)
        return view
