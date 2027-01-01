"""Draft-specific handler tests and immutable publication manifests."""

import base64
import json
from copy import copy
from hashlib import sha256
from uuid import uuid4

from pulla.work import connector_files, line
from pulla.work.file_contract import alternatives, sample_names, missing_files, overlapping_file_declarations
from pulla.work.declaration import load_pack, slot_capabilities
from pulla.work.errors import Conflict, Missing
from pulla.work.hashing import fingerprint, pack
from pulla.work.sealed_runner import SealedHandler, _redact
from pulla.templates.schema import draft_issues, sub_order_audit
from pulla.templates.store import now


def trial_passed(spec, result, diagnostics):
    """Trial eligibility uses the transport and MCP envelope, never vendor data."""
    status = diagnostics.get("http_status")
    if diagnostics.get("transport_status") != "received" or diagnostics.get("truncated"):
        return False
    if status is not None and not 200 <= status < 300:
        return False
    if spec["driver"] != "mcp_sealed":
        return True
    if diagnostics.get("mcp_envelope_ok") is False:
        return False
    raw = result["receipt"] if spec["kind"] == "action" else result
    return not connector_files.mcp_error(raw)


def readiness_summary(issues):
    grouped = {}
    for issue in issues:
        system = issue.get("system") or issue["handler"]
        key = (issue.get("connector_id") or system, issue["code"])
        entry = grouped.setdefault(key, {"system": system, "code": issue["code"],
                                         "connector_id": issue.get("connector_id"), "references": set()})
        entry["references"].add(issue.get("reference") or issue["handler"])
    result = []
    for entry in grouped.values():
        entry["count"] = len(entry.pop("references"))
        result.append(entry)
    return result


class Forge:
    def __init__(self, store, base, secrets, mcp, *, test_handlers=None):
        self.store = store
        self.base = base
        self.test_base = test_handlers or base
        self.secrets = secrets
        self.mcp = mcp

    def _handler(self, spec, **options):
        if spec.get("driver") == "demo_finance":
            from pulla.packs.onboarding import Finance
            store = Finance(self.secrets.root.parent / ("demo_finance_" + options["environment"] + ".sqlite"))
            options["local_call"] = store.run
        return SealedHandler(spec, **options)

    def snapshots(self, spec):
        if spec.get("driver") != "mcp_sealed":
            return {}
        snapshots = {}
        for env in ("test", "prod"):
            name = spec.get("test_service", spec["service"]) if env == "test" else spec["service"]
            try:
                service = self.mcp.store.get_enterprise(name, include_connector_sources=True)
            except Missing as exc:
                raise Conflict("找不到企业封印服务 " + name) from exc
            phases = ["capture"] if spec["kind"] == "capture" else ["execute", "reconcile"]
            for phase in phases:
                if phase == "reconcile" and not spec.get(phase):
                    continue
                target_tool = spec.get(phase)
                if service["status"] != "published":
                    raise Conflict(f"MCP 服务「{name}」尚未启用，请先启用后再试")
                tool = next((t for t in service["tools"] if t["name"] == target_tool), None)
                if not tool:
                    avail = [t["name"] for t in service["tools"][:8]]
                    sample_hint = f"（已同步 {len(service['tools'])} 个工具，如：{', '.join(avail)}；请用 InspectConnectorMcpSource 检索真实工具名）" if avail else "（当前已同步 0 个工具，请先同步该 MCP 源）"
                    raise Conflict(f"MCP 源「{name}」中找不到工具「{target_tool}」{sample_hint}")
                if not (tool.get("seal_for_work") or spec.get("connector_tool")):
                    raise Conflict(f"请为 {name}.{target_tool} 启用对应封印，读取和对账需标记只读")
                if phase != "execute" and not tool.get("readonly"):
                    raise Conflict(
                        f"工具「{name}.{target_tool}」当前未标记为只读（readonly=true），读取或对账能力须先将其标记为只读"
                        f"（可调用 RegisterConnectorMcpSource(name='{name}', readonly_tools=['{target_tool}'], sync=false) 标记后再试）"
                    )
            snapshots[env] = {k: service[k] for k in ("name", "config", "transport", "auth_schema")}
        return snapshots

    def verified_connector(self, tool):
        if not tool["verified_at"] or tool["driver"] != "mcp_sealed":
            return bool(tool["verified_at"])
        try:
            current = self.snapshots({**tool["spec"], "connector_tool": tool["name"]})
        except (ValueError, Missing):
            return False
        return tool["verified_snapshot"] == fingerprint(current)

    @staticmethod
    def output_spec(body, name, spec):
        files = [
            alternatives(f)[0]
            for slot in body.get("slots", [])
            if isinstance(slot, dict)
            and (
                slot.get("handler") == name
                or any(c.get("handler") == name for c in slot_capabilities(slot))
            )
            for f in (slot.get("expected_files") or [])
            if isinstance(f, str)
        ]
        if not files:
            return spec
        preferred = spec.get("output_file")
        if preferred in files:
            files = [preferred, *(f for f in files if f != preferred)]
        else:
            preferred = next((f for f in files if f.lower().endswith(".json")), files[0])
        spec = {**spec, "output_file": preferred}
        if len(set(files)) > 1:
            spec["output_files"] = list(dict.fromkeys(files))
        return spec

    @staticmethod
    def test_definition(spec):
        definition = {k: v for k, v in spec.items() if k not in {"prod", "base_urls", "relative_endpoint", "relative_reconcile_endpoint"}}
        # Previously tested handlers implicitly have no personal fields.
        if not definition.get("personal_credential_fields"):
            definition.pop("personal_credential_fields", None)
        if "base_urls" in spec:
            definition["base_test"] = spec["base_urls"].get("test")
        if "transport" in definition:
            definition["transport"] = {k: v for k, v in spec["transport"].items() if k != "prod"}
        return definition

    def test_digest(self, body, name, spec, snapshots):
        tested = self.test_definition(self.output_spec(body, name, spec))
        return fingerprint([tested, snapshots.get("test")])

    def production_base(self, ref):
        with self.store.tx(False) as db:
            row = db.execute("SELECT base_url_prod FROM enterprise_connector WHERE slug=?", (ref.split(".", 1)[0],)).fetchone()
        if row is None:
            return None  # A removed directory entry leaves the published endpoint in effect.
        if not row[0]:
            raise Conflict("尚未配置该连接器的生产地址")
        return row[0]

    def registry(self, body, env):
        base = self.test_base if env == "test" else self.base
        registry = copy(base)
        registry._specs = dict(base._specs)
        for name, spec in (body.get("forged_handlers") or {}).items():
            handler = self._handler(
                self.output_spec(body, name, spec),
                environment=env,
                secrets=self.secrets,
                mcp=self.mcp,
                service_snapshot=(body.get("sealed_services", {}).get(name) or {}).get(env)
                if env == "prod"
                else None,
            )
            if env == "prod" and spec.get("connector_tool"):
                handler.production_base = self.production_base
            register = registry.register_capture if spec["kind"] == "capture" else registry.register_action
            register(name, handler)
        return registry

    def trial_snapshots(self, spec, actor, resource, name, parameters):
        """Source validation can fail before a sample has a handler or a reply."""
        try:
            return self.snapshots(spec)
        except Conflict as exc:
            if actor:
                handler = self._handler(spec, environment="test", secrets=self.secrets, mcp=self.mcp)
                record = {"ok": False, "passed": False, "parameters": parameters, "message": f"未发出请求。{exc}",
                          "transport_status": "not_dispatched", "request_preview": []}
                self.store.record_trial(actor, resource, name, _redact(record, handler.credentials(actor=actor)))
            raise

    def test(self, tid, name, sample, *, requests=None, actor=""):
        with self.store.tx(False) as db:
            body = self.store.current_draft(db, tid)["body"]
        spec = (body.get("forged_handlers") or {}).get(name)
        if not spec:
            raise ValueError("请先保存封印配置")
        snapshots = self.trial_snapshots(spec, actor, tid, name, sample.get("proposal", {}))
        requests = [] if requests is None else requests
        diagnostics = {}
        digest = self.test_digest(body, name, spec, snapshots)
        try:
            result = self.run_sample(self.output_spec(body, name, spec), sample, snapshots,
                                     request_log=requests, diagnostics=diagnostics, actor=actor, trial=(tid, name, digest))
        except (Conflict, ValueError):
            self._record_trial(tid, name, spec, snapshots, digest, passed=False)
            raise
        passed = trial_passed(spec, result, diagnostics)
        if not self._record_trial(tid, name, spec, snapshots, digest, passed=passed, result=result):
            raise Conflict("处理器已更新，请重新测试")
        return {"name": name, "sha256": digest, "passed": passed, "result": result, "request_preview": requests, **diagnostics}

    def _record_trial(self, tid, name, spec, snapshots, digest, *, passed, result=None):
        with self.store.tx() as db:
            current_body = self.store.current_draft(db, tid)["body"]
            current = (current_body.get("forged_handlers") or {}).get(name)
            if not current or self.test_digest(current_body, name, current, self.snapshots(current)) != digest:
                return False
            if passed:
                db.execute(
                    "INSERT INTO handler_test(template_id,name,digest,receipt) VALUES(?,?,?,?) "
                    "ON CONFLICT(template_id,name,digest) DO UPDATE SET receipt=excluded.receipt",
                    (tid, name, digest, pack(result)),
                )
                db.execute("DELETE FROM handler_trial_failure WHERE template_id=? AND name=? AND digest=?",
                           (tid, name, digest))
            else:
                # Invalidate both digest formats accepted by audit, including a prior successful run.
                db.execute("DELETE FROM handler_test WHERE template_id=? AND name=? AND digest IN (?,?)",
                           (tid, name, digest, fingerprint([spec, snapshots])))
                if spec.get("connector_tool"):
                    db.execute("INSERT INTO handler_trial_failure VALUES(?,?,?,?) "
                               "ON CONFLICT(template_id,name,digest) DO UPDATE SET failed_at=excluded.failed_at",
                               (tid, name, digest, now()))
        return True

    def run_sample(self, spec, sample, snapshots, *, request_log=None, diagnostics=None, actor="", trial=None):
        handler = self._handler(
            spec,
            environment="test",
            secrets=self.secrets,
            mcp=self.mcp,
            service_snapshot=snapshots.get("test"),
        )
        handler.request_log = request_log
        handler.diagnostics = diagnostics
        if not trial or not actor:
            return self._execute_sample(handler, spec, sample, diagnostics, actor)

        # This private record is for inspection only. Publication still checks the live digest.
        resource, name, digest = trial
        credentials = handler.credentials(actor=actor)
        source_ref = ((snapshots.get("test") or {}).get("config") or {}).get("source_credential_ref")
        if source_ref:
            credentials = {**self.secrets.get_json(source_ref), **credentials}
        record = {"tested_digest": digest, "parameters": sample.get("proposal", {}), "request_preview": request_log}
        try:
            result = self._execute_sample(handler, spec, sample, diagnostics, actor)
        except ValueError as exc:
            record.update(ok=False, passed=False, message=str(exc))
            raise
        else:
            record.update(ok=True, passed=trial_passed(spec, result, diagnostics), result=result)
            return result
        finally:
            record.update(diagnostics or {})
            self.store.record_trial(actor, resource, name, _redact(record, credentials))

    @staticmethod
    def _execute_sample(handler, spec, sample, diagnostics, actor):
        cases = spec.get("contract_cases", [])
        if spec["driver"] == "python_isolated":
            from pulla.work.sealed_runner import _fn_arg_count

            main_phase = "capture" if spec["kind"] == "capture" else "execute"
            uses_ctx = _fn_arg_count(spec.get("source", ""), main_phase) >= 2
            if not cases and not uses_ctx and "param_schema" not in spec:
                raise Conflict("请先为隔离 Python 包补充至少一条契约样例")
            for case in cases:
                actual = handler.python(
                    case["phase"], case["input"], handler.credentials(actor=actor) if case["phase"] != "prepare" else {}, doc={"owner": actor}
                )
                if not isinstance(actual, dict) or not all(
                    actual.get(k) == v for k, v in case["expect"].items()
                ):
                    raise Conflict("Python 契约样例的输出与期望不一致")
        def file_bytes(val):
            if isinstance(val, dict):
                content = val.get("content", "")
                return base64.b64decode(content, validate=True) if val.get("encoding") == "base64" else content.encode("utf-8")
            return val.encode("utf-8") if isinstance(val, str) else bytes(val)

        inline_files: dict[str, dict[str, bytes]] = {}
        for sid, fmap in (sample.get("slot_files") or {}).items():
            if isinstance(fmap, dict):
                inline_files[sid] = {
                    str(fn): file_bytes(val)
                    for fn, val in fmap.items()
                }
        slots_doc = {}
        for sid, val in (sample.get("slots") or {}).items():
            if isinstance(val, dict) and ("data" in val or "files" in val or
                                          ("receipt_ids" in val and sid in (sample.get("receipts") or {}))):
                slots_doc[sid] = val
            elif isinstance(val, dict):
                slots_doc[sid] = {"data": val, "files": []}
        doc = {"owner": actor, "scope": sample.get("scope", {}), "slots": slots_doc, "revision": 1,
               "receipts": sample.get("receipts", {})}
        if spec["driver"] == "demo_finance":
            doc["order_id"] = "sample-" + uuid4().hex
        def original(reply):
            if diagnostics is not None:
                diagnostics.update(transport_status="received", http_status=getattr(reply, "http_status", None))
                if spec["driver"] == "mcp_sealed" and diagnostics["http_status"] is not None:
                    diagnostics["mcp_envelope_ok"] = getattr(reply, "source", None) == "mcp_sealed"
                if getattr(reply, "truncated", False):
                    diagnostics.update(truncated=True, stored_bytes=len(reply.body))
                if getattr(reply, "binary", False):
                    diagnostics["raw_encoding"] = "base64"
            return getattr(reply, "raw", reply)

        with handler.blob_context(None, inline_files):
            if spec["kind"] == "capture":
                result = handler.capture(doc, sample.get("proposal"))
                result = original(result)
            else:
                preview = handler.prepare(doc, sample.get("proposal", {}))
                request = str(uuid4())
                try:
                    if diagnostics is not None:
                        diagnostics["request_id"] = request
                    dispatch = handler.execute(doc, preview, request)
                except (Conflict, ValueError) as exc:
                    msg = str(exc)
                    if request not in msg:
                        msg = f"{msg}（request_id={request}，可凭此单号做只读核对）"
                    raise type(exc)(msg) from exc
                if not dispatch.has_response:
                    raise Conflict(f"测试请求未收到返回（request_id={request}）")
                result = {"request_id": request, "preview": preview, "receipt": original(dispatch.data)}
        return result

    def audit(self, db, tid, body, *, seal=False, published=None):
        registry = self.registry(body, "test")
        nested_issues, warnings = sub_order_audit(body, published)
        issues = draft_issues(body, registry, warnings=warnings)
        issues.extend(nested_issues)
        from pulla.templates.connectors import Connectors, compile_spec
        verified = {}
        failed = {(r[0], r[1]): r[2] for r in db.execute(
            "SELECT name,digest,failed_at FROM handler_trial_failure WHERE template_id=?", (tid,))}
        references = {}
        prod_issues = []
        connector_names = {}
        capability_titles = {}
        for slot in body.get("slots", []):
            if not isinstance(slot, dict):
                continue
            for cap in slot_capabilities(slot):
                reference = cap.get("connector_tool")
                hname = cap.get("handler")
                if not reference:
                    continue
                if hname:
                    references[hname] = reference
                tool = None
                try:
                    tool = self.store.get_library_tool(db, reference)
                    system = Connectors._system(db, tool["connector_id"])
                    connector_names[reference] = system["name"]
                    capability_titles[reference] = tool["title"]
                    latest = compile_spec(system, tool, cap.get("input_bindings"))
                    bound = (body.get("forged_handlers") or {}).get(hname) or {}
                    # An address used only in production does not change what the test exercised.
                    latest_test = self.test_definition(latest)
                    bound_test = self.test_definition(bound)
                    # Declarations saved before output_file was recorded inherit the slot's file contract.
                    bound_test.setdefault("output_file", latest_test.get("output_file"))
                    if latest_test != bound_test:
                        raise ValueError("请同步连接器最新定义并重新试跑")
                    phases = ["capture"] if latest["kind"] == "capture" else (
                        ["execute"] if latest.get("sync_receipt") else ["execute", "reconcile"])
                    if latest["driver"] == "http_declarative" and any(not latest.get("prod", {}).get(p) for p in phases):
                        prod_issues.append({"code":"prod_address","connector_id":system["id"],"system": system["name"], "reference": reference, "handler": hname, "message":system["name"] + " 尚未配置生产地址"})
                    if seal and hname:
                        body["forged_handlers"][hname] = latest
                    if hname and self.verified_connector(tool):
                        verified[hname] = tool["verified_at"]
                except (ValueError, Missing) as exc:
                    issues.append({"code": "connector", "connector_id": tool["connector_id"] if tool and reference in connector_names else None, "handler": hname, "message": f"{slot.get('label') or reference} · {exc}"})
        manifest = {}
        credential_slots: dict[str, dict[str, bool]] = {}
        for name, spec in (body.get("forged_handlers") or {}).items():
            snapshots = self.snapshots(spec)
            if seal and snapshots:
                body.setdefault("sealed_services", {})[name] = snapshots
            digest = fingerprint([spec, snapshots])
            test_digest = self.test_digest(body, name, spec, snapshots)
            tested = verified.get(name, "") > failed.get((name, test_digest), "") or db.execute(
                "SELECT 1 FROM handler_test WHERE template_id=? AND name=? AND digest IN (?,?)",
                (tid, name, test_digest, digest)
            ).fetchone()
            if spec["driver"] == "http_declarative" and not spec.get("connector_tool"):
                phases = ["capture"] if spec["kind"] == "capture" else (["execute"] if spec.get("sync_receipt") else ["execute","reconcile"])
                if any(not (spec.get("prod") or {}).get(p) for p in phases):
                    prod_issues.append({"code":"prod_address", "handler":name, "message":f"{name} 尚未配置完整生产地址"})
            slot = str(spec.get("credential_slot") or "").strip()
            slot_required = slot and spec.get("credential_fields") != []
            if slot_required:
                status = credential_slots.setdefault(slot, {"test": True, "prod": True})
                for env in status:
                    values = self.secrets.get_json("work-" + env + "-" + slot)
                    status[env] = status[env] and bool(values) and all(values.get(k) for k in spec.get("credential_fields", []))
            manifest[name] = {
                "sha256": digest,
                "tested": bool(tested),
                "driver": spec["driver"],
                "hosts": (spec.get("transport") or spec).get("allowed_hosts", []),
                "credential_slot": slot or None,
            }
            if spec["driver"] == "python_isolated":
                manifest[name]["source_sha256"] = sha256(spec["source"].encode()).hexdigest()
                manifest[name]["contract_cases"] = len(spec.get("contract_cases", []))
            if not tested:
                issues.append({"code": "test", "handler": name, "message": name + " 尚未通过单步测试"})

        for name, info in manifest.items():
            slot = info.get("credential_slot")
            if slot in credential_slots and not credential_slots[slot]["prod"]:
                issue = {
                    "code": "prod_credential",
                    "handler": name,
                    "slot": slot,
                    "message": f"{name} 尚未配置生产环境安全凭证槽「{slot}」",
                }
                bound_tool = (body.get("forged_handlers") or {}).get(name, {}).get("connector_tool")
                if bound_tool in connector_names:
                    issue["connector_id"] = self.store.get_library_tool(db, bound_tool)["connector_id"]
                    issue.update(system=connector_names[bound_tool], reference=bound_tool)
                prod_issues.append(issue)

        checked = []
        if not issues:
            pack_obj = load_pack(body, handlers=registry)
            from pulla.work.service import WorkService
            labels = pack_obj.labels()
            for slot in pack_obj.slots:
                overlaps = overlapping_file_declarations(slot.expected_files)
                if overlaps:
                    pair_text = "、".join(f"{a} 与 {b}" for a, b in overlaps[:3])
                    warnings.append({
                        "code": "expected_files_overlap",
                        "step": slot.id,
                        "overlaps": [list(pair) for pair in overlaps],
                        "message": (
                            f"「{slot.label}」必交文件声明存在模式重叠（{pair_text}），"
                            "执行期会要求使用不同独立文件分别满足每一项，建议给出明确文件名避免办理人困惑"
                        ),
                    })
                bindings = pack_obj.capture_handlers(slot.id) | pack_obj.action_handlers(slot.id)
                if len(bindings) > 1:
                    names = {name: (getattr(h, "spec", {}) or {}).get("output_file") for name, h in bindings.items()}
                    missing = missing_files(slot.expected_files, [{"filename": v} for v in names.values() if v])
                    if missing:
                        warnings.append({"code": "supplement", "step": slot.id, "outputs": names,
                                         "message": f"「{slot.label}」按各来源的默认输出还需补交 " + "、".join(missing)})
            for route in pack_obj.routes:
                scope = {f["name"]: f["default"] for f in pack_obj.opening_fields if "default" in f}
                scope.update(route=route.id, goal=route.id)
                try:
                    preview = WorkService.preview_pack(pack_obj, "开单体检", scope)
                    if route.id in preview["routes"]:
                        pack_obj.path(scope)
                except ValueError as exc:
                    issues.append({"code": f"route:{route.id}", "message": f"「{route.label}」开单预览失败。{exc}"})
                    continue
                doc = line.new_order(
                    route.steps,
                    route.confirm,
                    pack_obj.action_ids(),
                    optional=[s.id for s in pack_obj.slots if s.optional],
                )
                for step in route.steps:
                    if line.current(doc) != step:
                        raise ValueError("路线中的步骤无法按声明顺序办理")
                    spec_slot = pack_obj.slot(step)
                    synth_files = [{"filename": name, "sha256": "0" * 64}
                                   for name in sample_names(spec_slot.expected_files, step)]
                    value = {"data": {"test": True}, "files": synth_files}
                    if step in doc["actions"]:
                        line.begin(doc, labels, step, "contract-check")
                        line.finish(doc, labels, step, value)
                    else:
                        line.put(doc, labels, step, value)
                    if step in route.confirm:
                        line.confirm(doc, labels, step, "contract-check")
                if line.current(doc):
                    raise ValueError("路线最后一个步骤必须允许完工")
                checked.append(route.id)
        for slot, ready in credential_slots.items():
            if not ready["test"]:
                issues.append({"code":"test_credential", "slot":slot, "message":f"尚未配置测试环境凭证槽「{slot}」"})
        for issue in issues + prod_issues:
            if ref := references.get(issue.get("handler")):
                issue.update(reference=ref, system=connector_names.get(ref, ref.split(".", 1)[0]),
                             capability_title=capability_titles.get(ref) or ref)
        test_ready = all(v["test"] for v in credential_slots.values())
        prod_ready = not prod_issues
        return {
            "ok": not issues,
            "test_ready": not issues and test_ready,
            "prod_ready": not issues and prod_ready,
            "issues": issues,
            "warnings": warnings,
            "prod_issues": prod_issues,
            "runtime_readiness": readiness_summary(prod_issues),
            "handlers": manifest,
            "credential_slots": credential_slots,
            "checked_routes": checked,
            "connector_names": connector_names,
            "capability_titles": capability_titles,
        }
