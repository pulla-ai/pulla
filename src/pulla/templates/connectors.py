"""Admin-owned systems and reusable sealed capabilities. Work orders use published snapshots."""

import io
import re
import json
import sqlite3
from copy import deepcopy
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from pulla.templates.forge import trial_passed
from pulla.templates.store import now
from pulla.work import parameters
from pulla.work.connector_policy import reject_literals, transport_url
from pulla.work.connector_slots import checked_values, slot_key, update_values
from pulla.work.errors import Conflict, Missing
from pulla.work.file_contract import require_files
from pulla.work.hashing import fingerprint, pack
from pulla.work.sealed_runner import SLOT_NAME, SealedHandler, validate

FORMAT = "pulla-connector/v1"
META = ("slug", "name", "description", "base_url_test", "base_url_prod", "allowed_hosts", "credential_slot", "credential_fields", "personal_credential_fields",
        "allow_insecure_http", "skip_tls_verify", "common_source")
CAP = ("name", "title", "description", "kind", "driver", "default_output_file", "param_schema", "spec")
IMPLEMENTATION = {"endpoint", "test", "prod", "method", "methods", "headers", "body_template", "credential_headers",
                  "source", "service", "test_service", "capture", "execute", "reconcile", "mcp_arg_map",
                  "sync_receipt", "preview_template", "contract_cases", "transport", "allowed_mcp_tools", "timeout_seconds"}
PACK_LIMIT = 8 * 1024 * 1024


def _db_meta(item):
    def encode(v):
        if isinstance(v, list):
            return pack(v)
        return int(v) if isinstance(v, bool) else v
    return [encode(item[k]) for k in META]


def _names(values, label, *, identifiers=False):
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        hint = '，例如 ["token"]。这里只填字段名，值在系统凭证表单录入' if identifiers else ""
        raise ValueError(label + "应为字符串列表" + hint)
    names = list(dict.fromkeys(v.strip() for v in values))
    if identifiers and not all(SLOT_NAME.fullmatch(v) for v in names):
        raise ValueError(label + "中含无效标识")
    return names


def metadata(data):
    if not isinstance(data, dict):
        raise ValueError("连接器配置应为对象")
    item = {key: str(data.get(key) or "").strip() for key in META if key not in {"allowed_hosts", "credential_fields", "personal_credential_fields"}}
    item["credential_slot"] = item["credential_slot"] or item["slug"]
    if not SLOT_NAME.fullmatch(item["slug"]) or not SLOT_NAME.fullmatch(item["credential_slot"]) or not item["name"]:
        raise ValueError("请填写系统名称、有效的英文标识和凭证槽")
    slot_key("test", item["credential_slot"])
    hosts = [h.lower() for h in _names(data.get("allowed_hosts", []), "白名单")]
    for flag in ("allow_insecure_http", "skip_tls_verify"):
        item[flag] = data.get(flag, False)
        if not isinstance(item[flag], bool):
            raise ValueError(flag + " 应为布尔值")
    item["common_source"] = data.get("common_source") or ""
    if not isinstance(item["common_source"], str):
        raise ValueError("common_source 应为 Python 文本")
    if not hosts:
        hosts = list(dict.fromkeys(p.hostname for env in ("test", "prod")
                                   if (p := urlsplit(item["base_url_" + env])).hostname))
    for host in hosts:
        if urlsplit("https://" + host).hostname != host.strip("[]") or any(c in host for c in "/?#@"):
            raise ValueError("白名单请仅填写主机名")
    item["allowed_hosts"] = hosts
    item["credential_fields"] = _names(data.get("credential_fields", []), "凭证字段", identifiers=True)
    item["personal_credential_fields"] = _names(data.get("personal_credential_fields", []), "个人凭证字段", identifiers=True)
    if set(item["credential_fields"]) & set(item["personal_credential_fields"]):
        raise ValueError("共享与个人凭证字段不能重名")
    for env in ("test", "prod"):
        base = item["base_url_" + env]
        if base:
            parsed = transport_url(base, hosts, "环境基础地址", allow_http=item["allow_insecure_http"])
            if parsed.query:
                raise ValueError("环境基础地址不能包含查询参数")
    reject_literals({key: item[key] for key in ("common_source", "base_url_test", "base_url_prod", "description")}, fields=item["credential_fields"] + item["personal_credential_fields"])
    if item["common_source"]:
        try:
            import ast
            ast.parse(item["common_source"], "common_source")
        except SyntaxError as exc:
            raise ValueError(f"common_source:{exc.lineno} SyntaxError: {exc.msg}") from None
    return item


def compile_spec(system, cap, bindings=None, *, allow_unconfigured=False):
    spec = deepcopy(cap["spec"])
    spec.update(output_file=cap["default_output_file"], kind=cap["kind"], driver=cap["driver"], connector_tool=cap["name"],
                param_schema=cap["param_schema"], allowed_hosts=list(system["allowed_hosts"]),
                credential_slot=system["credential_slot"], credential_fields=system["credential_fields"],
                personal_credential_fields=system.get("personal_credential_fields", []), input_bindings=bindings or {})
    for key in ("allow_insecure_http", "skip_tls_verify", "common_source"):
        if system.get(key):
            spec[key] = system[key]
    bases = {env: system["base_url_" + env] for env in ("test", "prod")}
    spec["base_urls"] = bases
    if "transport" in spec:
        if not isinstance(spec["transport"], dict):
            raise ValueError("transport 应为对象")
        spec["transport"]["allowed_hosts"] = spec["allowed_hosts"]
    endpoint = spec.pop("endpoint", "")
    pending_base = False
    if spec["driver"] == "http_declarative" and endpoint:
        if not isinstance(endpoint, str):
            raise ValueError("请填写接口路径")
        phase = "capture" if spec["kind"] == "capture" else "execute"
        absolute = bool(urlsplit(endpoint).scheme)
        if not absolute:
            spec["relative_endpoint"] = endpoint
        for env, base in bases.items():
            url = endpoint if absolute else ""
            if not absolute and base:
                url = urljoin(base.rstrip("/") + "/", endpoint.lstrip("/"))
            spec[env] = {**spec.get(env, {}), phase: url}
        pending_base = allow_unconfigured and not absolute and not bases["test"]
        if not spec["test"][phase] and not pending_base:
            raise ValueError("请先在连接器配置测试环境地址")
    if spec["driver"] == "http_declarative" and spec["kind"] == "action":
        for env, base in bases.items():
            block = spec.get(env) or {}
            if not isinstance(block, dict):
                raise ValueError(f"{env} 应为阶段 URL 映射对象")
            path = block.get("reconcile")
            if env == "test" and spec.get("sync_receipt") is False and not path:
                raise ValueError("异步执行需要测试环境的只读对账地址")
            if path is not None and not isinstance(path, str):
                raise ValueError("只读对账地址应为字符串")
            if path and not urlsplit(path).scheme:
                if env == "prod":
                    spec["relative_reconcile_endpoint"] = path
                spec[env] = {**block, "reconcile": urljoin(base.rstrip("/") + "/", path.lstrip("/")) if base else ""}
                pending_base |= allow_unconfigured and env == "test" and not base
    return validate(spec, pending_base=pending_base)


def capability(system, body):
    local = str(body.get("name") or "").removeprefix(system["slug"] + ".")
    if not SLOT_NAME.fullmatch(local):
        raise ValueError("请填写系统内唯一的英文能力标识")
    output = require_files([body.get("default_output_file") or "any_file"], body.get("title") or local)[0]
    raw = body.get("spec")
    if not isinstance(raw, dict):
        raise ValueError("请填写能力实现")
    spec = {key: deepcopy(v) for key, v in raw.items() if key in IMPLEMENTATION}
    if "timeout_seconds" in spec:
        seconds = spec["timeout_seconds"]
        if not isinstance(seconds, (int, float)) or not 5 <= seconds <= 120 or seconds != int(seconds):
            raise ValueError("超时需在 5–120 秒范围内（整数秒）")
        spec["timeout_seconds"] = int(seconds)
    fields = set(system["credential_fields"] + system.get("personal_credential_fields", []))
    for config in (spec, spec.get("transport") or {}):
        mappings = config.get("credential_headers", {}) if isinstance(config, dict) else {}
        if not isinstance(mappings, dict) or any(
            not (
                (isinstance(v, str) and v in fields)
                or (
                    isinstance(v, dict)
                    and set(v) <= {"field", "prefix"}
                    and isinstance(v.get("field"), str)
                    and v["field"] in fields
                    and isinstance(v.get("prefix", ""), str)
                    and len(v.get("prefix", "")) <= 64
                    and not any(c in v.get("prefix", "") for c in "\r\n")
                )
            )
            for v in mappings.values()
        ):
            raise ValueError("credential_headers 应映射至系统已声明的凭证字段（可写字段名或 {field, prefix}）")
    reject_literals(spec,
                    fields=system["credential_fields"] + system.get("personal_credential_fields", []))
    item = dict(name=system["slug"] + "." + local, title=str(body.get("title") or local).strip(),
                description=str(body.get("description") or ""), kind=body.get("kind") or raw.get("kind"),
                driver=body.get("driver") or raw.get("driver"), param_schema=parameters.schema(body.get("param_schema", [])),
                default_output_file=output, spec=spec)
    compile_spec(system, item, allow_unconfigured=True)
    return item


def _directory_rows(db, where="", args=()):
    rows = db.execute("SELECT id,slug,name FROM enterprise_connector" + where + " ORDER BY name,id", args)
    return [dict(row) for row in rows]


class Connectors:
    def __init__(self, templates):
        self.store = templates.store
        self.forge = templates.forge
        self.work_service = templates.work_service

    @staticmethod
    def _system(db, cid):
        row = db.execute("SELECT * FROM enterprise_connector WHERE id=?", (cid,)).fetchone()
        if not row:
            raise Missing("找不到企业连接器")
        item = dict(row)
        for key in ("allowed_hosts", "credential_fields", "personal_credential_fields"):
            item[key] = json.loads(item[key])
        for key in ("allow_insecure_http", "skip_tls_verify"):
            item[key] = bool(item[key])
        return item

    def _guard_definition(self, system, definition, actor=""):
        known = []
        for env in ("test", "prod"):
            for owner in ([None, actor] if actor else [None]):
                values = self.forge.secrets.get_json(slot_key(env, system["credential_slot"], actor=owner))
                known.extend(str(v) for v in values.values() if v)
        reject_literals(definition, known=known)

    def _status(self, system, *, actor=None):
        fields = system["credential_fields" if actor is None else "personal_credential_fields"]
        status = {}
        for env in ("test", "prod"):
            values = self.forge.secrets.get_json(slot_key(env, system["credential_slot"], actor=actor))
            keys = sorted(k for k in fields if values.get(k))
            status[env] = {"keys": keys, "configured": bool(keys) and len(keys) == len(fields)}
        return status

    def tools(self, db, *, connector_id=None, kind=None):
        tools = self.store.list_library_tools(db, connector_id=connector_id, kind=kind)
        for tool in tools:
            if tool["connector_id"] and not self.forge.verified_connector(tool):
                tool["verified_at"] = ""
        return tools

    def list(self, offset=0, limit=100, q="", *, design=False):
        with self.store.tx(False) as db:
            systems = []
            where = """ WHERE LOWER(name) LIKE ? OR LOWER(slug) LIKE ? OR LOWER(description) LIKE ?
                       OR EXISTS (SELECT 1 FROM sealed_library t WHERE t.connector_id=enterprise_connector.id
                       AND (LOWER(t.name) LIKE ? OR LOWER(t.title) LIKE ? OR LOWER(t.description) LIKE ?))"""
            args = ("%" + q.lower() + "%",) * 6
            rows = _directory_rows(db, where, args)
            total = len(rows)
            for row in rows[offset:offset + limit]:
                cid = row["id"]
                item = self._system(db, cid)
                tools = self.tools(db, connector_id=cid)
                systems.append({**item, "capability_count": len(tools), "verified_count": sum(bool(t["verified_at"]) for t in tools),
                                "matches": [t["title"] or t["name"] for t in tools if q and q.lower() in
                                            " ".join((t["name"], t["title"], t["description"])).lower()],
                                **({} if design else {"credentials": self._status(item)})})
            if design:
                fields = ("id", "name", "slug", "description", "matches", "capability_count", "verified_count")
                return {"total": total, "offset": offset, "has_more": offset + limit < total,
                        "connectors": [{k: item[k] for k in fields} for item in systems]}
            return {"personal_credentials": True, "total": total, "more": offset + limit < total, "connectors": systems, "ungrouped": self.store.list_library_tools(db, connector_id="")}

    @staticmethod
    def public_tool(item):
        return {k: item[k] for k in ("name", "title", "description", "kind", "param_schema", "default_output_file", "verified_at", "http_status", "ignored_fields", "warning", "clone_from", "changed_fields", "needs_test") if k in item}

    def public_system(self, system, actor):
        """Connector metadata shared by the built-in assistant and external MCP clients."""
        return {k: system[k] for k in ("id", "slug", "name", "description", "allowed_hosts", "base_url_test", "base_url_prod",
                                      "allow_insecure_http", "skip_tls_verify", "credential_fields", "personal_credential_fields",
                                      "credentials", "updated_at")} | {
            "personal_credentials": self._status(system, actor=actor),
            "common_source": {"lines": len(system["common_source"].splitlines())},
        }

    def verified_tool_name(self, cid, name):
        system = self.get(cid)
        prefix = system["slug"] + "."
        full_name = prefix + name.removeprefix(prefix)
        if not any(t["name"] == full_name and t["verified_at"] for t in system["capabilities"]):
            raise ValueError("请先试跑目标能力")
        return full_name

    def design_tools(self):
        with self.store.tx(False) as db:
            return [self.public_tool(t) for t in self.tools(db) if t["connector_id"]]

    def design_page(self, query="", offset=0, limit=40):
        offset, limit = max(0, offset), max(1, min(100, limit))
        return self.list(offset=offset, limit=limit, q=query, design=True)

    def design_catalogue(self, cid=None):
        with self.store.tx(False) as db:
            if cid is None:
                return {"connectors": _directory_rows(db)}
            system = self._system(db, cid)
            return {**{k: system[k] for k in ("id", "slug", "name")},
                    "capabilities": [self.public_tool(t) for t in self.tools(db, connector_id=cid)]}

    def get(self, cid):
        with self.store.tx(False) as db:
            item = self._system(db, cid)
            return {**item, "credentials": self._status(item), "capabilities": self.tools(db, connector_id=cid)}

    def resolve(self, *, cid=None, slug=None):
        if cid and not slug:
            with self.store.tx(False) as db:
                row = db.execute("SELECT id FROM enterprise_connector WHERE id=? OR slug=? ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END LIMIT 1",
                                 (cid, cid, cid)).fetchone()
        else:
            with self.store.tx(False) as db:
                row = db.execute("SELECT id FROM enterprise_connector WHERE slug=?", (slug,)).fetchone()
            if row and cid and cid != row[0]:
                raise ValueError("系统 ID 和标识不匹配")
        if not row:
            raise Missing("找不到企业连接器")
        return row[0]

    def _personal(self, system, actor):
        return {**{k: system[k] for k in ("id", "name", "slug", "personal_credential_fields")},
                "credentials": self._status(system, actor=actor)}

    def personal(self, actor):
        with self.store.tx(False) as db:
            rows = db.execute("SELECT id FROM enterprise_connector WHERE personal_credential_fields <> '[]' ORDER BY name,id")
            return [self._personal(self._system(db, row[0]), actor) for row in rows]

    def set_personal(self, actor, cid, env, values, *, clear=False):
        with self.store.tx() as db:
            system = self._system(db, cid)
            fields = system["personal_credential_fields"]
            if not fields:
                raise Missing("此系统没有个人凭证字段")
            key = slot_key(env, system["credential_slot"], actor=actor)
            if clear:
                update_values(self.forge.secrets, key, dict.fromkeys(fields, ""))
            else:
                update_values(self.forge.secrets, key, checked_values(values, fields))
            return self._personal(system, actor)

    def _insert(self, db, actor, item):
        cid, stamp = str(uuid4()), now()
        values = _db_meta(item)
        placeholders = ",".join("?" for _ in range(len(META) + 4))
        try:
            db.execute(f"INSERT INTO enterprise_connector(id,{','.join(META)},created_at,updated_at,created_by) VALUES({placeholders})",
                       (cid, *values, stamp, stamp, actor))
        except sqlite3.IntegrityError as exc:
            raise Conflict("连接器标识已存在：" + item["slug"]) from exc
        self.forge.secrets.seal_existing_work_slot(item["credential_slot"])
        return cid

    @staticmethod
    def recheck_credentials(db, slot, keys):
        # Some systems share a credential slot but declare different fields.
        affected = []
        for cid, raw in db.execute("SELECT id,credential_fields FROM enterprise_connector WHERE credential_slot=?", (slot,)).fetchall():
            fields = json.loads(raw)
            if not set(fields).intersection(keys):
                continue
            affected.extend(row[0] for row in db.execute(
                "SELECT name FROM sealed_library WHERE connector_id=? AND verified_at<>'' ORDER BY name", (cid,)))
            db.execute("UPDATE sealed_library SET verified_at='', verified_snapshot='', http_status=NULL WHERE connector_id=?", (cid,))
        return affected

    def save_system(self, actor, body, cid=None):
        with self.store.tx() as db:
            old = self._system(db, cid) if cid else {}
            item = metadata({**old, **body})
            credentials = body.get("credentials", {})
            if not isinstance(credentials, dict) or set(credentials) - {"test", "prod"}:
                raise ValueError("共享凭证请按 test 或 prod 环境填写")
            self._guard_definition(item, {k: item[k] for k in ("common_source", "description", "base_url_test", "base_url_prod")}, actor)
            for fields in credentials.values():
                checked_values(fields, item["credential_fields"])
                reject_literals({k: item[k] for k in ("common_source", "description", "base_url_test", "base_url_prod")},
                                known=fields.values())
            if cid:
                expected_updated = body.get("expected_updated_at")
                if expected_updated is not None and str(old.get("updated_at") or "") != str(expected_updated):
                    raise Conflict("连接器配置已被其他窗口更新，请重新加载后再保存")
                if old["slug"] != item["slug"]:
                    raise ValueError("系统标识已用于能力引用，请保留原标识")
                values = _db_meta(item)
                db.execute(f"UPDATE enterprise_connector SET {','.join(k+'=?' for k in META)}, updated_at=? WHERE id=?",
                           (*values, now(), cid))
                self.forge.secrets.seal_existing_work_slot(item["credential_slot"])
                prod_retargeted = bool(old["base_url_prod"]) and old["base_url_prod"] != item["base_url_prod"]
                if prod_retargeted or any(old[k] != item[k] for k in META if k not in {"name", "description", "base_url_prod"}):
                    db.execute("UPDATE sealed_library SET verified_at='', http_status=NULL WHERE connector_id=?", (cid,))
            else:
                cid = self._insert(db, actor, item)
            for env, fields in credentials.items():
                key = slot_key(env, item["credential_slot"])
                previous = self.forge.secrets.get_json(key) or {}
                if update_values(self.forge.secrets, key, fields) and env == "test":
                    self.recheck_credentials(db, item["credential_slot"], [k for k, v in fields.items() if previous.get(k) != v])
        return self.get(cid)

    def delete(self, cid, name=None):
        with self.store.tx() as db:
            system = self._system(db, cid)
            if name is not None:
                item = self._tool(db, system, name)
                self.store.delete_library_tool(db, item["name"])
                db.execute("DELETE FROM latest_trial WHERE resource_id=? AND name=?", (cid, item["name"]))
            else:
                db.execute("DELETE FROM latest_trial WHERE resource_id=?", (cid,))
                db.execute("DELETE FROM sealed_library WHERE connector_id=?", (cid,))
                db.execute("DELETE FROM enterprise_connector WHERE id=?", (cid,))
                slot = system["credential_slot"]
                if not db.execute("SELECT 1 FROM enterprise_connector WHERE credential_slot=?", (slot,)).fetchone():
                    self.forge.secrets.delete_work_slot(slot)

    def _tool(self, db, system, name):
        local = name.removeprefix(system["slug"] + ".")
        item = self.store.get_library_tool(db, system["slug"] + "." + local)
        if item["connector_id"] != system["id"]:
            raise Missing("该系统下没有这条能力")
        return item

    def _save(self, db, actor, system, cap, move_from=None, *, create_only=False, expected_updated_at=None):
        spec = {**cap["spec"], "kind": cap["kind"], "driver": cap["driver"]}
        existing = db.execute("SELECT connector_id FROM sealed_library WHERE name=?", (cap["name"],)).fetchone()
        if existing and existing[0] != system["id"] and move_from != cap["name"]:
            raise Conflict("能力标识已被占用")
        if existing and not move_from:
            current = self.store.get_library_tool(db, cap["name"])
            if expected_updated_at is not None and str(current.get("updated_at") or "") != str(expected_updated_at):
                raise Conflict("能力配置已被其他窗口更新，请重新加载后再保存")
            if current["spec"] == spec and all(current[k] == cap[k] for k in CAP if k != "spec"):
                return current
            if create_only:
                raise Conflict("该标识已有能力，请更换标识或打开已有能力编辑")
        if move_from:
            original = self.store.get_library_tool(db, move_from)
            if original["connector_id"] or (existing and move_from != cap["name"]):
                raise Conflict("仅可移入未分组能力，且不能覆盖已有能力")
            self.store.delete_library_tool(db, move_from)
        self.store.upsert_library_tool(db, actor, cap["name"], title=cap["title"], description=cap["description"],
                                       spec=spec)
        db.execute("""UPDATE sealed_library SET connector_id=?, param_schema=?, default_output_file=?, verified_at='', verified_snapshot='', http_status=NULL
                      WHERE name=?""", (system["id"], pack(cap["param_schema"]), cap["default_output_file"], cap["name"]))
        return self.store.get_library_tool(db, cap["name"])

    def save_cap(self, actor, cid, body):
        with self.store.tx() as db:
            system = self._system(db, cid)
            original = None
            if body.get("clone_from"):
                original = self._tool(db, system, body["clone_from"])
                if not body.get("name") or body.get("move_from"):
                    raise ValueError("请为副本填写新的能力标识")
                if not isinstance(body.get("spec", {}), dict):
                    raise ValueError("spec 应为能力配置对象")
                body = {**{k: original[k] for k in CAP}, **body, "create_only": True,
                        "spec": {**original["spec"], **body.get("spec", {})}}
            self._guard_definition(system, {k: body.get(k) for k in CAP if k != "spec"} | {k: v for k, v in (body.get("spec") or {}).items() if k != "credential_headers"}, actor)
            cap = capability(system, body)
            if original and db.execute("SELECT 1 FROM sealed_library WHERE name=?", (cap["name"],)).fetchone():
                raise Conflict("副本请使用新标识，原能力保持不变")
            ignored = sorted(set(body["spec"]) - IMPLEMENTATION - {"driver", "kind"})
            saved = self._save(
                db,
                actor,
                system,
                cap,
                body.get("move_from"),
                create_only=body.get("create_only") is True,
                expected_updated_at=body.get("expected_updated_at"),
            )
            if original:
                keys = [k for k in CAP if k != "spec" and cap[k] != original[k]]
                keys += ["spec." + k for k in sorted(cap["spec"]) if cap["spec"][k] != original["spec"].get(k)]
                saved.update(clone_from=original["name"], changed_fields=keys, needs_test=True)
            if ignored:
                saved.update(ignored_fields=ignored, warning="以下配置未参与实际请求，请核对映射：" + "、".join(ignored))
            return saved

    def _compiled(self, db, cid, name, bindings=None):
        system = self._system(db, cid)
        tool = self._tool(db, system, name)
        return compile_spec(system, tool, bindings), tool

    def binding(self, cid, name, bindings):
        with self.store.tx(False) as db:
            spec, tool = self._compiled(db, cid, name, bindings)
            return {"spec": spec, "default_output_file": tool["default_output_file"]}

    def last_trial(self, actor, cid, name):
        with self.store.tx(False) as db:
            system = self._system(db, cid)
            tool = self._tool(db, system, name)
        return self.store.last_trial(actor, cid, tool["name"])

    def test(self, cid, name, values, *, actor="", requests=None, diagnostics=None, expected_digest=None):
        with self.store.tx(False) as db:
            spec, tool = self._compiled(db, cid, name)
            if expected_digest is not None and expected_digest != fingerprint([cid, name, tool["updated_at"], self._system(db, cid)["updated_at"]]):
                raise Conflict("能力配置已更新，请重新核对")
            handler = self.forge._handler(spec, environment="test", secrets=self.forge.secrets, mcp=self.forge.mcp)
            credentials = handler.credentials(actor=actor)
        snapshots = self.forge.trial_snapshots(spec, actor, cid, tool["name"], values)
        requests = [] if requests is None else requests
        diagnostics = {} if diagnostics is None else diagnostics
        try:
            result = self.forge.run_sample(spec, {"proposal": values}, snapshots, request_log=requests,
                                           diagnostics=diagnostics, actor=actor, trial=(cid, tool["name"], fingerprint([spec, snapshots])))
        except ValueError:
            # A slow failing trial must not clear a newer successful verification.
            with self.store.tx() as db:
                db.execute("""UPDATE sealed_library SET verified_at='', verified_snapshot='', http_status=NULL
                              WHERE connector_id=? AND name=? AND updated_at=? AND verified_at=?""",
                           (cid, tool["name"], tool["updated_at"], tool["verified_at"]))
            raise
        with self.store.tx() as db:
            current, row = self._compiled(db, cid, name)
            if (current != spec or row["updated_at"] != tool["updated_at"] or self.forge.snapshots(spec) != snapshots
                    or credentials != handler.credentials(actor=actor)):
                raise Conflict("能力已更新，请重新试跑")
            status = diagnostics.get("http_status")
            reusable = trial_passed(spec, result, diagnostics)
            stamp = now() if reusable else ""
            db.execute("UPDATE sealed_library SET verified_at=?, verified_snapshot=?, http_status=? WHERE name=?",
                       (stamp, fingerprint(snapshots) if reusable else "", status, row["name"]))
        bindings = []
        if reusable and self.work_service and actor:
            visible = self.work_service.catalogue_page(actor=actor, summary=True, query=tool["name"])
            bindings = [{"title": t["title"], "step": c["step_label"], "kind": t["kind"]}
                        for t in visible["templates"] for c in t["capability_sources"]
                        if c["connector_tool"] == tool["name"]]
        return {"ok": True, "passed": reusable, "verified_at": stamp, "visible_bindings": bindings,
                "request_preview": requests, **diagnostics, "result": result}

    def batch_save_caps(self, actor, cid, items, *, test_readonly=False):
        """Save multiple capabilities for one connector in a single call, optionally testing no-required-param captures."""
        if not isinstance(items, list) or not items:
            raise ValueError("capabilities 应为非空能力列表")
        if len(items) > 30:
            raise ValueError("单次批量封装最多 30 项能力")
        saved_items = []
        failed_items = []
        for entry in items:
            if not isinstance(entry, dict):
                failed_items.append({"name": "", "error": "能力项应为对象"})
                continue
            body = dict(entry)
            if "timeout_seconds" in body:
                body["spec"] = {**(body.get("spec") or {}), "timeout_seconds": body["timeout_seconds"]}
            local_name = str(body.get("name") or "")
            try:
                saved = self.save_cap(actor, cid, body)
                pub = self.public_tool(saved)
                trial = None
                if test_readonly and pub["kind"] == "capture":
                    has_req = any(f.get("required") for f in (pub.get("param_schema") or []))
                    if not has_req:
                        try:
                            trial = self.test(cid, pub["name"], {}, actor=actor, requests=[], diagnostics={})
                            pub["verified_at"] = trial.get("verified_at", "")
                        except ValueError as exc:
                            trial = {"ok": False, "error": str(exc)}
                saved_items.append({"name": pub["name"], "title": pub["title"], "kind": pub["kind"],
                                    "driver": pub.get("driver") or saved.get("driver") or "",
                                    "verified_at": pub.get("verified_at") or "",
                                    **({k: pub[k] for k in ("warning", "ignored_fields", "clone_from", "changed_fields", "needs_test") if k in pub}),
                                    **({"test": trial} if trial is not None else {})})
            except ValueError as exc:
                failed_items.append({"name": local_name, "error": str(exc)})
        return {
            "ok": not failed_items,
            "saved_count": len(saved_items),
            "failed_count": len(failed_items),
            "saved": saved_items,
            "failed": failed_items,
        }

    def probe(self, actor, cid, payload):
        """Run a non-persistent, strictly read-only test-environment probe without polluting sealed_library."""
        if not isinstance(payload, dict):
            raise ValueError("探针参数应为对象")
        mode = str(payload.get("mode") or "http").strip().lower()
        if mode not in {"http", "mcp", "python"}:
            raise ValueError("mode 仅支持 http / mcp / python")
        with self.store.tx(False) as db:
            system = self._system(db, cid)
        timeout = int(payload.get("timeout_seconds") or 25)
        timeout = max(5, min(60, timeout))
        requests, diagnostics = [], {}

        def _probe_param_schema(values: dict) -> list[dict]:
            fields = []
            for key, val in (values or {}).items():
                if not isinstance(key, str) or not SLOT_NAME.fullmatch(key) or key == "request":
                    continue
                if isinstance(val, bool):
                    ptype = "boolean"
                elif isinstance(val, int):
                    ptype = "integer"
                elif isinstance(val, float):
                    ptype = "number"
                elif isinstance(val, (dict, list)):
                    ptype = "json"
                else:
                    ptype = "string"
                fields.append({"name": key, "label": key, "type": ptype, "required": False})
            return fields

        if mode == "http":
            method = str(payload.get("method") or "GET").upper()
            if method not in {"GET", "HEAD", "OPTIONS", "POST"}:
                raise ValueError("只读探针 HTTP 方法仅支持 GET / HEAD / OPTIONS / 查询用 POST")
            endpoint = str(payload.get("endpoint") or payload.get("url") or "").strip()
            if not endpoint:
                raise ValueError("HTTP 探针需要提供 endpoint 或 url")
            params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
            spec = {
                "kind": "capture",
                "driver": "http_declarative",
                "endpoint": endpoint,
                "method": method,
                "timeout_seconds": timeout,
                **({"headers": payload["headers"]} if isinstance(payload.get("headers"), dict) else {}),
                **({"credential_headers": payload["credential_headers"]} if isinstance(payload.get("credential_headers"), dict) else {}),
                **({"body_template": payload["body"]} if "body" in payload else {}),
                **({"body_template": payload["json"]} if "json" in payload else {}),
            }
            temp_cap = {
                "name": system["slug"] + ".__probe__",
                "title": "Probe",
                "description": "",
                "kind": "capture",
                "driver": "http_declarative",
                "default_output_file": "probe.json",
                "param_schema": _probe_param_schema(params),
                "spec": spec,
            }
            compiled = compile_spec(system, temp_cap)
            result = self.forge.run_sample(compiled, {"proposal": params}, {}, request_log=requests, diagnostics=diagnostics, actor=actor)
        elif mode == "mcp":
            service = str(payload.get("service") or "").strip()
            tool_name = str(payload.get("tool") or "").strip()
            if not service or not tool_name:
                raise ValueError("MCP 探针需要提供 service 和 tool")
            args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
            temp_cap = {
                "name": system["slug"] + ".__probe__",
                "title": "Probe",
                "description": "",
                "kind": "capture",
                "driver": "mcp_sealed",
                "default_output_file": "probe.json",
                "param_schema": _probe_param_schema(args),
                "spec": {"service": service, "capture": tool_name, "timeout_seconds": timeout},
            }
            compiled = compile_spec(system, temp_cap)
            snapshots = self.forge.snapshots(compiled)
            result = self.forge.run_sample(compiled, {"proposal": args}, snapshots, request_log=requests, diagnostics=diagnostics, actor=actor)
        else:
            source = str(payload.get("source") or "")
            if not source.strip():
                raise ValueError("Python 探针需要提供包含 def capture(payload, ctx) 的 source 代码")
            reject_literals({"source": source}, fields=system["credential_fields"] + system.get("personal_credential_fields", []))
            args = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            temp_cap = {
                "name": system["slug"] + ".__probe__",
                "title": "Probe",
                "description": "",
                "kind": "capture",
                "driver": "python_isolated",
                "default_output_file": "probe.json",
                "param_schema": _probe_param_schema(args),
                "spec": {"source": source, "timeout_seconds": timeout},
            }
            compiled = compile_spec(system, temp_cap)
            result = self.forge.run_sample(compiled, {"proposal": args}, {}, request_log=requests, diagnostics=diagnostics, actor=actor)
        return {
            "ok": True,
            "mode": mode,
            "ephemeral": True,
            "request_preview": requests,
            **diagnostics,
            "result": result,
        }

    def export(self, cid):
        data = self.get(cid)
        caps = []
        for tool in sorted(data["capabilities"], key=lambda item: item["name"]):
            item = {k: tool[k] for k in CAP}
            item.update(name=item["name"].removeprefix(data["slug"] + "."), spec={k: v for k, v in item["spec"].items() if k in IMPLEMENTATION})
            caps.append(item)
        bundle = {"format": FORMAT, "connector": {k: data[k] for k in META}, "capabilities": caps}
        self._guard_definition(data, bundle)
        return bundle

    def import_pack(self, actor, bundle, confirm):
        if not isinstance(bundle, dict) or bundle.get("format") != FORMAT or not isinstance(bundle.get("connector"), dict):
            raise ValueError("请选择 pulla-connector/v1 连接器包")
        system = metadata(bundle["connector"])
        if not isinstance(bundle.get("capabilities"), list):
            raise ValueError("缺少能力清单")
        caps = [capability(system, entry) for entry in bundle["capabilities"] if isinstance(entry, dict)]
        if len(caps) != len(bundle["capabilities"]) or len({c["name"] for c in caps}) != len(caps):
            raise ValueError("能力清单无效或标识重复")
        self._guard_definition(system, bundle, actor)
        if not confirm:
            preview = []
            for cap in caps:
                spec = compile_spec(system, cap, allow_unconfigured=True)
                targets = []
                phases = ("capture",) if cap["kind"] == "capture" else ("execute", "reconcile")
                for env in ("test", "prod"):
                    for phase in phases:
                        if cap["driver"] == "mcp_sealed" and spec.get(phase):
                            service = (spec.get("test_service") or spec["service"]) if env == "test" else spec["service"]
                            target = service + "." + spec[phase]
                        else:
                            config = spec.get("transport") or spec
                            raw = cap["spec"]
                            pending = raw.get(env, {}).get("reconcile") if phase == "reconcile" else raw.get("endpoint")
                            endpoint = (config.get(env) or {}).get(phase) or pending
                            if not endpoint:
                                continue
                            target = f"{SealedHandler.http_method(config, phase)} {endpoint}"
                        targets.append({"environment": env, "phase": phase, "target": target})
                preview.append({**{k: cap[k] for k in CAP if k != "spec"}, "targets": targets})
            return {"connector": system, "capabilities": preview}
        with self.store.tx() as db:
            cid = self._insert(db, actor, system)
            for cap in caps:
                self._save(db, actor, {**system, "id": cid}, cap)
        return self.get(cid)


def zip_pack(bundle):
    buffer = io.BytesIO()
    bundle = deepcopy(bundle)
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for tool in bundle["capabilities"]:
            if tool["driver"] == "python_isolated":
                spec = tool["spec"]
                path = f"scripts/{tool['name']}.py"
                archive.writestr(path, spec.pop("source"))
                spec["source_file"] = path
        archive.writestr(bundle["connector"]["slug"] + ".connector.json", json.dumps(bundle, ensure_ascii=False, indent=2))
    return buffer.getvalue()


def read_pack(raw):
    if len(raw) > PACK_LIMIT:
        raise ValueError("连接器包超过 8 MiB")
    if not raw.startswith(b"PK"):
        return json.loads(raw)
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            manifests = [e.filename for e in entries if e.filename.endswith(".connector.json")]
            if len(manifests) != 1 or sum(e.file_size for e in entries) > PACK_LIMIT:
                raise ValueError("ZIP 需包含一份连接器清单，解包大小上限为 8 MiB")
            bundle = json.loads(archive.read(manifests[0]))
            for cap in bundle["capabilities"]:
                spec = cap["spec"]
                if "source_file" in spec:
                    spec["source"] = archive.read(spec.pop("source_file")).decode("utf-8")
            return bundle
    except (BadZipFile, KeyError, TypeError, UnicodeError, RuntimeError) as exc:
        raise ValueError("连接器 ZIP 或脚本文件无效") from exc
