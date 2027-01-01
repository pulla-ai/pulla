"""MCP enterprise pool, account subscriptions, and per-turn tool freeze."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, field
import re
import time
from threading import Lock
from uuid import uuid4

from pulla.execution import CURRENT, check_active
from pulla.mcp.client import ConnectorHub, McpConnection, McpError, probe
from pulla.mcp.store import McpStore
from pulla.persist import require_name
from pulla.secrets import SecretBox
from pulla.templates.access import Access
from pulla.work.errors import Conflict, Missing


def tool_name(service: str, tool: str) -> str:
    return f"mcp__{service}__{tool}"


def parse_tool_name(name: str) -> tuple[str, str] | None:
    if not name.startswith("mcp__"):
        return None
    parts = name.split("__")
    if len(parts) < 3:
        return None
    return parts[1], "__".join(parts[2:])


@dataclass
class _TurnService:
    subscribed: bool
    catalogued: bool
    connection: McpConnection | None = None
    live_names: set[str] | None = None
    lock: Lock = field(default_factory=Lock)


class McpService:
    def __init__(self, store: McpStore, access: Access, secrets: SecretBox, *, hub: ConnectorHub | None = None):
        self.store = store
        self.access = access
        self.secrets = secrets
        self.hub = hub or ConnectorHub()

    def require_admin(self, actor: str) -> str:
        return self.access.require_mcp_admin(actor)

    def register(self, actor: str, payload: dict) -> dict:
        self.require_admin(actor)
        record = self._build_service(payload)
        record["tools"] = _normalize_tools(payload.get("tools") or [])
        record["status"] = payload.get("status") or "published"
        return self._public_enterprise(self.store.upsert_enterprise(actor, record))

    def connector_source(self, actor, name):
        self.access.require_connector_admin(actor)
        return self.store.get_connector_source(name)

    def public_source(self, source):
        config = {k: v for k, v in source["config"].items() if k != "source_credential_ref"}
        return {k: source[k] for k in ("name", "title", "description", "transport", "auth_schema", "tools", "updated_at")} | {
            "config": config, "connector_only": True}

    def summarize_connector_source(
        self,
        source: dict,
        *,
        query: str = "",
        tool_name: str = "",
        readonly_only: bool = False,
        offset: int = 0,
        limit: int = 30,
    ) -> dict:
        """Compact bounded representation for agent tools; full schema only when inspecting a single tool."""
        pub = self.public_source(source)
        all_tools = list(pub.get("tools") or [])
        readonly_count = sum(1 for t in all_tools if t.get("readonly"))
        write_count = len(all_tools) - readonly_count
        base = {
            **{k: pub[k] for k in ("name", "title", "description", "transport", "auth_schema", "updated_at", "config", "connector_only")},
            "tool_count": len(all_tools),
            "readonly_count": readonly_count,
            "write_count": write_count,
        }
        target_name = str(tool_name or "").strip()
        if target_name:
            found = next((t for t in all_tools if t.get("name") == target_name), None)
            if not found:
                near = [t["name"] for t in all_tools if target_name.casefold() in str(t.get("name") or "").casefold()][:10]
                raise Missing(
                    f"MCP 源「{pub['name']}」中找不到工具「{target_name}」"
                    + (f"；相近工具：{', '.join(near)}" if near else "")
                )
            return {**base, "tool": found}
        q = str(query or "").strip().casefold()
        filtered = []
        for t in all_tools:
            if readonly_only and not t.get("readonly"):
                continue
            if q:
                hay = f"{t.get('name', '')} {t.get('title', '')} {t.get('description', '')}".casefold()
                if not all(term in hay for term in q.split()):
                    continue
            filtered.append(t)
        start = max(0, int(offset or 0))
        size = max(1, min(60, int(limit or 30)))
        page = filtered[start : start + size]
        compact_tools = []
        for t in page:
            schema = t.get("input_schema") if isinstance(t.get("input_schema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            req = [str(x) for x in (schema.get("required") or []) if isinstance(x, str)]
            desc = str(t.get("description") or "").strip().replace("\n", " ")
            if len(desc) > 120:
                desc = desc[:119] + "…"
            entry = {
                "name": t.get("name"),
                "readonly": bool(t.get("readonly")),
                "readonly_source": t.get("readonly_source") or "default",
                "required_params": req[:12],
                "param_names": list(props.keys())[:16],
            }
            if t.get("title"):
                entry["title"] = t["title"]
            if desc:
                entry["description"] = desc
            compact_tools.append(entry)
        return {
            **base,
            "matched_count": len(filtered),
            "offset": start,
            "has_more": start + len(compact_tools) < len(filtered),
            "tools": compact_tools,
        }

    def publish_connector_source_to_pool(
        self,
        actor: str,
        name: str,
        *,
        pool_name: str = "",
        directory=None,
    ) -> dict:
        """Publish a connector MCP source into the Enterprise MCP Pool for direct everyday chat use."""
        self.access.require_connector_admin(actor)
        self.require_admin(actor)
        source = self.store.get_connector_source(name)
        target_name = require_name(pool_name or f"{source['name']}-chat", label="企业池服务名")
        if source["transport"] == "sse":
            raise Conflict("企业 MCP 池当前仅支持 streamable HTTP 或 stdio，暂不支持旧版 SSE")
        cfg = {k: v for k, v in (source.get("config") or {}).items()
               if k not in {"source_credential_ref", "connector_slug", "connector_transport"}}
        record = {
            "name": target_name,
            "title": source.get("title") or source["name"],
            "description": source.get("description") or f"从连接器专用 MCP 源「{source['name']}」同步，可在日常对话直接订阅调用。",
            "transport": source["transport"],
            "config": cfg,
            "auth_schema": list(source.get("auth_schema") or []),
            "tools": _normalize_tools(source.get("tools") or []),
            "status": "published",
        }
        saved = self.store.upsert_enterprise(actor, record, connector_only=False)
        return self._public_enterprise(saved, show_sealed=True)

    def connector_sources(self, actor):
        self.access.require_connector_admin(actor)
        return [self.public_source(s) for s in self.store.list_connector_sources()]

    def register_connector_source(self, actor: str, payload: dict, *, directory=None, sync=True) -> dict:
        from urllib.parse import urlsplit
        from pulla.work.connector_policy import AUTH_FIELD, AUTH_HEADER, reject_literals, transport_url
        from pulla.work.connector_slots import slot_key

        self.access.require_connector_admin(actor)
        if "credentials" in payload or "env" in payload or (payload.get("config") or {}).get("env"):
            raise ValueError("请在连接器系统的加密凭证表单录入密钥，通过 auth_schema 映射字段")
        name = require_name(payload.get("name") or "", label="服务名")
        try:
            prev = self.connector_source(actor, name)
        except Missing:
            prev = {}
        previous = prev.get("config", {})
        cfg = {**previous, **(payload.get("config") or {}), **payload}
        service = self._build_service({**(prev or {}), **cfg, "name": name, "transport": cfg.get("transport", prev.get("transport", "http")),
                                       "config": {}, "auth_schema": cfg.get("auth_schema", prev.get("auth_schema", []))}, connector=True)
        cfg_new = service["config"]
        cfg_new["connector_transport"] = True
        for flag in ("allow_insecure_http", "skip_tls_verify"):
            cfg_new[flag] = cfg.get(flag, False)
            if type(cfg_new[flag]) is not bool:
                raise ValueError(flag + " 应为布尔值")
        headers = cfg.get("headers") or {}
        header_name = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
        reserved = {"host", "content-length", "transfer-encoding", "connection", "proxy-authorization"}
        if not isinstance(headers, dict) or any(not isinstance(v, str) or not isinstance(k, str) or not header_name.fullmatch(k)
                                               or any(c in v for c in "\r\n")
                                               for k, v in headers.items()):
            raise ValueError("Headers 应为字符串键值对")
        reject_literals(headers, in_headers=True)
        if any(k.lower() in reserved or AUTH_HEADER.fullmatch(k) for k in headers):
            raise ValueError("不可覆盖连接级请求头")
        cfg_new["headers"] = headers
        for field in service["auth_schema"]:
            if not isinstance(field, dict) or not field.get("key") or set(field) - {"key", "header", "prefix", "label", "required", "env"}:
                raise ValueError("auth_schema 仅声明字段名、请求头映射及可选前缀 prefix")
            key, header = field["key"], field.get("header", "")
            prefix = field.get("prefix", "")
            legacy = field in prev.get("auth_schema", []) and isinstance(key, str) and key.startswith("header:")
            if not isinstance(key, str) or (not legacy and not re.fullmatch(r"[\w.-]{1,64}", key)):
                raise ValueError("无效的凭证字段名")
            if not isinstance(header, str) or (header and not header_name.fullmatch(header)) or header.lower() in reserved:
                raise ValueError("无效或保留的请求头名称")
            if not isinstance(prefix, str) or len(prefix) > 64 or any(c in prefix for c in "\r\n"):
                raise ValueError("auth_schema.prefix 应为不超过 64 字符的单行字符串（例如 'Bearer '）")
            if prefix:
                reject_literals({"prefix": prefix})
        target = cfg_new.get("url")
        if target:
            reject_literals({"url": target})
            transport_url(target, [urlsplit(target).hostname], "MCP", allow_http=cfg_new["allow_insecure_http"])
        else:
            from pulla.container.docker import runtime_mode
            if headers or (service["auth_schema"] and runtime_mode(self.hub.environ) != "local"):
                raise ValueError("需要请求头或 Docker stdio 凭据时，请使用 HTTP 或 SSE")
            for field in service["auth_schema"]:
                env_name = field.get("env", field["key"])
                if field.get("header") or not isinstance(env_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name) or env_name.upper() == "PATH":
                    raise ValueError("本地 stdio 凭据需要有效的环境变量名")
            command, args = cfg_new["command"], cfg_new["args"]
            if not isinstance(command, str) or not all(isinstance(arg, str) for arg in args):
                raise ValueError("请填写命令名和参数列表")
            if any(AUTH_FIELD.fullmatch(arg.split("=", 1)[0].lstrip("-")) for arg in args if arg.startswith("-")):
                raise ValueError("stdio 命令参数不能携带凭证")
            reject_literals([command, *args])
        same_target = prev.get("transport") == service["transport"] and target == previous.get("url") and (
            target or (cfg_new.get("command"), cfg_new.get("args")) == (previous.get("command"), previous.get("args")))
        values = {}
        if same_target and previous.get("source_credential_ref"):
            cfg_new["source_credential_ref"] = previous["source_credential_ref"]
            values.update(self.secrets.get_json(previous["source_credential_ref"]))
        slug = cfg.get("connector_slug")
        if slug:
            if directory is None:
                raise ValueError("请通过系统目录选择凭证")
            system = directory.get(directory.resolve(slug=slug))
            if target:
                transport_url(target, system["allowed_hosts"], "凭证所属系统", allow_http=system["allow_insecure_http"])
            cfg_new["connector_slug"] = slug
            fields = system["credential_fields"] + system["personal_credential_fields"]
            if any(f["key"] not in fields and not f["key"].startswith("header:") for f in service["auth_schema"]):
                raise ValueError("auth_schema 只能映射所选系统已声明的凭证字段")
            shared = self.secrets.get_json(slot_key("test", system["credential_slot"]))
            personal = self.secrets.get_json(slot_key("test", system["credential_slot"], actor=actor))
            values.update({k: v for k, v in {**shared, **personal}.items() if k in fields})
        ro_names = payload.get("readonly_tools")
        wr_names = payload.get("write_tools")
        if ro_names is not None and (not isinstance(ro_names, list) or not all(isinstance(x, str) and x.strip() for x in ro_names)):
            raise ValueError("readonly_tools 应为工具名字符串列表")
        if wr_names is not None and (not isinstance(wr_names, list) or not all(isinstance(x, str) and x.strip() for x in wr_names)):
            raise ValueError("write_tools 应为工具名字符串列表")
        ro_set = {x.strip() for x in (ro_names or [])}
        wr_set = {x.strip() for x in (wr_names or [])}
        base_choices = [dict(t) for t in _normalize_tools(payload.get("tools") or prev.get("tools", []))]
        if ro_set or wr_set:
            by_name = {t["name"]: t for t in base_choices}
            for tname in ro_set:
                entry = by_name.get(tname) or {"name": tname}
                entry["readonly"] = True
                entry["readonly_source"] = "admin"
                entry["destructive"] = False
                by_name[tname] = entry
            for tname in wr_set:
                entry = by_name.get(tname) or {"name": tname}
                entry["readonly"] = False
                entry["readonly_source"] = "admin"
                entry["destructive"] = True
                by_name[tname] = entry
            base_choices = list(by_name.values())
        if sync:
            if service["transport"] == "stdio":
                result = probe(self.hub.open_sealed_stdio, service, values)
            else:
                result = self._probe(actor, service, values)
            if not result["ok"]:
                raise Conflict("MCP 源连接失败：" + result["error"])
            service["tools"] = merge_tools(result["tools"], base_choices)
        else:
            existing_tools = prev.get("tools", []) if same_target and cfg_new == previous else []
            if existing_tools and (ro_set or wr_set or payload.get("tools")):
                service["tools"] = merge_tools(existing_tools, base_choices)
            else:
                service["tools"] = existing_tools
        saved = self.store.upsert_enterprise(actor, service, connector_only=True, expected_version=prev.get("updated_at", ""))
        return self.public_source(saved)

    def _build_service(self, payload: dict, *, connector=False) -> dict:
        name = require_name(payload.get("name") or "", label="服务名")
        transport = (payload.get("transport") or "").strip()
        if transport not in ({"stdio", "http", "sse"} if connector else {"stdio", "http"}):
            raise ValueError("第一版只支持 stdio 或 streamable HTTP")
        config = dict(payload.get("config") or {})
        if transport == "stdio":
            command = payload.get("command") or config.get("command")
            args = payload.get("args") or config.get("args") or []
            if not command:
                raise ValueError("stdio 服务需要启动命令")
            config = {"command": command, "args": list(args), "env": dict(config.get("env") or {}), "timeout": min(120, max(1, float(payload.get("timeout") or config.get("timeout") or 30)))}
        else:
            url = payload.get("url") or config.get("url")
            if not url or not (str(url).startswith("http://") or str(url).startswith("https://")):
                raise ValueError("HTTP 服务需要 http 或 https 地址")
            config = {"url": url, "timeout": payload.get("timeout") or config.get("timeout") or 30}
        if transport == "stdio" and (payload.get("framing") or (payload.get("config") or {}).get("framing")):
            config["framing"] = payload.get("framing") or payload["config"]["framing"]
        auth_schema = list(payload.get("auth_schema") or payload.get("auth") or [])
        return {
            "name": name,
            "title": payload.get("title") or name,
            "description": payload.get("description") or "",
            "transport": transport,
            "config": config,
            "auth_schema": auth_schema,
        }

    # ---- discovery & health -------------------------------------------------

    def _probe(self, actor: str, service: dict, credentials: dict) -> dict:
        probe_service = {**service, "_actor": actor}
        config = dict(service.get("config") or {})
        config["timeout"] = min(float(config.get("timeout") or 15), 15)
        probe_service["config"] = config
        return probe(self.hub.open, probe_service, credentials or {})

    def _probe_credentials(self, actor: str, service: dict, supplied) -> dict:
        if supplied is not None and not isinstance(supplied, dict):
            raise ValueError("凭据需要是一组键值")
        credentials = {k: v for k, v in (supplied or {}).items() if v not in (None, "")}
        if not credentials:
            try:
                credentials = self.secrets.get_mcp(actor, service["name"])
            except Exception:
                credentials = {}
        return credentials

    def discover(self, actor: str, payload: dict) -> dict:
        """Test a not-yet-saved registration and pull its tool directory.

        Credentials in the payload are used for this probe only and never stored.
        """
        self.require_admin(actor)
        service = self._build_service(payload)
        credentials = self._probe_credentials(actor, service, payload.get("credentials"))
        result = self._probe(actor, service, credentials)
        existing = None
        try:
            existing = self.store.get_enterprise(service["name"])
        except Missing:
            existing = None
        tools = merge_tools(result["tools"], (existing or {}).get("tools") or payload.get("tools") or [])
        health = None
        if existing:
            health = self.store.put_health(service["name"], {**result, "source": "discover"})
        return {
            "ok": result["ok"],
            "status": result["status"],
            "error": result["error"],
            "elapsed_ms": result["elapsed_ms"],
            "tool_count": len(tools) if result["ok"] else 0,
            "tools": tools if result["ok"] else [],
            "health": _public_health(health),
        }

    def check(self, actor: str, name: str, payload: dict | None = None) -> dict:
        """Health-check a registered service; optionally sync its tool directory."""
        self.require_admin(actor)
        payload = payload or {}
        service = self.store.get_enterprise(name)
        credentials = self._probe_credentials(actor, service, payload.get("credentials"))
        result = self._probe(actor, service, credentials)
        declared = {item["name"] for item in service.get("tools") or []}
        live = {item.get("name") for item in result["tools"] if item.get("name")}
        if result["ok"] and declared and not (declared & live):
            result = {**result, "status": "degraded", "error": "已登记的工具在服务端一个都没找到"}
        elif result["ok"] and declared - live:
            result = {**result, "status": "degraded", "error": "服务端缺少已登记工具：" + "、".join(sorted(declared - live))}
        health = self.store.put_health(name, {**result, "source": "check"})
        out = {
            "ok": result["ok"],
            "status": result["status"],
            "error": result["error"],
            "elapsed_ms": result["elapsed_ms"],
            "health": _public_health(health),
            "added": sorted(live - declared) if result["ok"] else [],
            "missing": sorted(declared - live) if result["ok"] else [],
        }
        if result["ok"] and payload.get("sync"):
            service["tools"] = merge_tools(result["tools"], service.get("tools") or [])
            out["service"] = self._public_enterprise(self.store.upsert_enterprise(actor, service))
        else:
            out["service"] = self._public_enterprise(service)
        return out

    def health(self, actor: str) -> dict:
        self.require_admin(actor)
        return {name: _public_health(item) for name, item in self.store.all_health().items()}

    def set_tools(self, actor: str, name: str, tools: list) -> dict:
        self.require_admin(actor)
        current = self.store.get_enterprise(name)
        previous = {t["name"]: t for t in _normalize_tools(current.get("tools") or [])}
        updated = _normalize_tools(tools)
        for tool in updated:
            if previous.get(tool["name"], {}).get("readonly") != tool["readonly"]:
                tool["readonly_source"] = "admin"
        current["tools"] = updated
        return self._public_enterprise(self.store.upsert_enterprise(actor, current))

    def disable(self, actor: str, name: str) -> dict:
        self.require_admin(actor)
        return self.store.set_status(name, "disabled")

    def enable(self, actor: str, name: str) -> dict:
        self.require_admin(actor)
        return self.store.set_status(name, "published")

    def catalog(self, actor: str, *, include_disabled=False) -> list[dict]:
        if include_disabled:
            self.require_admin(actor)
        health = self.store.all_health()
        return [
            self._public_enterprise(item, health.get(item["name"]) or {}, show_sealed=include_disabled)
            for item in self.store.list_enterprise(include_disabled=include_disabled)
        ]

    def enterprise(self, actor: str, name: str) -> dict:
        item = self.store.get_enterprise(name)
        if item["status"] != "published" and not self.access.can_manage_mcp(actor):
            raise Missing("没有这个 MCP 服务")
        return self._public_enterprise(item,show_sealed=self.access.can_manage_mcp(actor))

    def subscriptions(self, actor: str) -> list[dict]:
        items = []
        for sub in self.store.list_subscriptions(actor):
            items.append(self._public_subscription(actor, sub))
        return items

    def subscribe(self, actor: str, payload: dict) -> dict:
        if payload.get("url") or payload.get("command") or (payload.get("config") or {}).get("url"):
            raise Conflict("不能私自填写未登记的地址，只能从企业池订阅")
        name = require_name(payload.get("service") or payload.get("name") or "", label="服务名")
        service = self.store.get_enterprise(name)
        if service["status"] != "published":
            raise Conflict("这个 MCP 服务已停用，不能订阅")
        tools = payload.get("tools")
        if tools is not None:
            catalog = {item["name"] for item in service["tools"]}
            unknown = [item for item in tools if item not in catalog]
            if unknown and catalog:
                raise ValueError(f"这些工具不在企业目录里：{', '.join(unknown)}")
        credentials = payload.get("credentials")
        if credentials is not None and not isinstance(credentials, dict):
            raise ValueError("凭据需要是一组键值")
        if credentials:
            allowed = {item.get("key") for item in service.get("auth_schema") or [] if item.get("key")}
            if allowed:
                extra = [key for key in credentials if key not in allowed]
                if extra:
                    raise ValueError(f"这些凭据项不在服务声明里：{', '.join(extra)}")
            self.secrets.put_mcp(actor, name, credentials)
        record = self.store.put_subscription(actor, name, tools=tools, enabled=True)
        return self._public_subscription(actor, record)

    def update_subscription(self, actor: str, name: str, payload: dict) -> dict:
        current = self.store.get_subscription(actor, name)
        if payload.get("url") or payload.get("command"):
            raise Conflict("不能私自填写未登记的地址，只能从企业池订阅")
        tools = payload["tools"] if "tools" in payload else current["tools"]
        if "tools" in payload and tools is not None:
            if not isinstance(tools, list):
                raise ValueError("工具需要是名字列表")
            try:
                catalog = {item["name"] for item in self.store.get_enterprise(name)["tools"]}
            except Missing:
                catalog = set()
            unknown = [item for item in tools if catalog and item not in catalog]
            if unknown:
                raise ValueError(f"这些工具不在企业目录里：{', '.join(unknown)}")
        enabled = payload["enabled"] if "enabled" in payload else current["enabled"]
        if payload.get("credentials"):
            service = self.store.get_enterprise(name)
            allowed = {item.get("key") for item in service.get("auth_schema") or [] if item.get("key")}
            extra = [key for key in payload["credentials"] if allowed and key not in allowed]
            if extra:
                raise ValueError(f"这些凭据项不在服务声明里：{', '.join(extra)}")
            self.secrets.put_mcp(actor, name, payload["credentials"])
        record = self.store.put_subscription(actor, name, tools=tools, enabled=enabled)
        return self._public_subscription(actor, record)

    def unsubscribe(self, actor: str, name: str) -> dict:
        self.store.delete_subscription(actor, name)
        self.secrets.delete_mcp(actor, name)
        return {"ok": True, "service": name}

    def freeze(self, actor: str, *, work_tools=(), readonly_only=False) -> dict:
        """Freeze authorized declarations. Only services without a catalogue need live discovery."""
        frozen = {"services": [], "tools": [], "degraded": [], "readonly_only": readonly_only,
                  "_actor": actor, "_connections": {}}
        subscriptions = self.store.list_subscriptions(actor)
        subscribed = {s["service"] for s in subscriptions}
        requested = {}
        for name in work_tools:
            if parsed := parse_tool_name(name):
                requested.setdefault(parsed[0], []).append(parsed[1])
        subscriptions += [{"service": name, "enabled": True, "tools": tools}
                          for name, tools in requested.items() if name not in subscribed]
        subscriptions = [sub for sub in subscriptions if sub["enabled"]]
        if not subscriptions:
            return frozen
        check_active()
        services = self.store.pool_services([sub["service"] for sub in subscriptions])

        def discard(future):
            if not future.cancelled() and future.exception() is None:
                future.result()[0].close()

        # Propagate the turn's cancellation scope to each opener. Don't let one slow
        # service consume the outer run_blocking deadline and lose all ready tools.
        scope = CURRENT.get()
        budget = max(0.0, scope.deadline - time.monotonic()) if scope else 25.0
        pool = ThreadPoolExecutor(max_workers=min(4, len(subscriptions)), thread_name_prefix="pulla-mcp")
        try:
            # No worker, network, credential lookup or child process for a synced catalogue.
            futures = {name: pool.submit(copy_context().run, self._connect, actor, service)
                       for name, service in services.items() if service["status"] == "published" and not service["tools"]}
            ready, pending = wait(futures.values(), timeout=max(0, budget - min(.25, budget / 4)))
            for future in pending:
                future.add_done_callback(discard)
                future.cancel()
            # Preserve catalogue order irrespective of connection completion order.
            for sub in subscriptions:
                name = sub["service"]
                service = services.get(name)
                if not service or service["status"] != "published":
                    reason = "企业服务已停用" if service else "企业池里已经没有这个服务"
                    frozen["degraded"].append({"service": name, "reason": reason})
                    continue
                connection, live = None, []
                if name in futures:
                    if futures[name] not in ready:
                        frozen["degraded"].append({"service": name, "reason": "连接超时"})
                        continue
                    try:
                        connection, live = futures[name].result()
                    except Exception as exc:
                        reason = str(exc) if isinstance(exc, McpError) else "连接失败"
                        frozen["degraded"].append({"service": name, "reason": reason})
                        self._note_health(name, "down", reason)
                        continue
                frozen["_connections"][name] = _TurnService(name in subscribed, bool(service["tools"]), connection)
                specs = self._subscribed_tools(sub, service, live, readonly_only)
                frozen["services"].append({"name": name, "title": service["title"], "tools": [s["tool"] for s in specs]})
                frozen["tools"].extend(specs)
        except Exception:
            self.close_freeze(frozen)
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return frozen

    def _connect(self, actor, service):
        check_active()
        credentials = self.secrets.get_mcp(actor, service["name"])
        connection = self.hub.open({**service, "_actor": actor}, credentials)
        try:
            check_active()
            tools = connection.list_tools()
            check_active()
            self._note_health(service["name"], "ok", "", tool_count=len(tools))
            return connection, tools
        except Exception:
            connection.close()
            raise

    @staticmethod
    def _subscribed_tools(sub, service, live_tools, readonly_only):
        selected = set(sub["tools"]) if sub["tools"] is not None else None
        specs = []
        for meta in _normalize_tools(service["tools"] or live_tools):
            name = meta["name"]
            if selected is not None and name not in selected:
                continue
            if meta.get("seal_for_work") or (readonly_only and not meta.get("readonly")):
                continue
            specs.append({
                "name": tool_name(sub["service"], name),
                "description": meta.get("description") or f"{service['title']} / {name}",
                "input_schema": meta.get("input_schema") or meta.get("inputSchema") or {"type": "object"},
                "service": sub["service"], "tool": name, "readonly": bool(meta.get("readonly")),
            })
        return specs

    def _note_health(self, service: str, status: str, error: str, *, tool_count: int = 0):
        try:
            self.store.put_health(service, {"status": status, "error": error, "tool_count": tool_count, "source": "session"})
        except Exception:
            pass

    def _check_access(self, actor, mount, spec):
        service, tool = spec["service"], spec["tool"]
        changed = "工具权限已更新，请刷新本轮可用工具"
        try:
            live = self.store.get_enterprise(service)
            if mount.subscribed:
                sub = self.store.get_subscription(actor, service)
                if not sub["enabled"] or (sub["tools"] is not None and tool not in sub["tools"]):
                    raise McpError(changed)
        except Missing:
            raise McpError(changed) from None
        if live["status"] != "published":
            raise McpError(changed)
        if live["tools"] or mount.catalogued:
            meta = next((t for t in live["tools"] if t["name"] == tool), None)
            if not meta or (spec["readonly"] and not meta.get("readonly")):
                raise McpError(changed)
            if meta.get("seal_for_work"):
                raise McpError("此工具已封印，仅由工单执行")
        return live

    def call(self, frozen: dict, name: str, arguments: dict | None = None):
        parsed = parse_tool_name(name)
        if not parsed:
            raise ValueError("这不是一个 MCP 工具")
        service, tool = parsed
        spec = next((s for s in frozen.get("tools", ()) if s["name"] == name), None)
        if not spec:
            raise McpError(f"本轮未启用工具「{name}」")
        actor = frozen["_actor"]
        mount = frozen["_connections"][service]
        with mount.lock:
            check_active()
            if frozen.get("_closed"):
                raise McpError("本轮 MCP 已结束")
            live = self._check_access(actor, mount, spec)
            if mount.connection is None:
                try:
                    connection, tools = self._connect(actor, live)
                except (InterruptedError, TimeoutError):
                    raise
                except Exception as exc:
                    reason = str(exc) if isinstance(exc, McpError) else "连接失败"
                    self._note_health(service, "down", reason)
                    raise McpError(reason) from exc
                mount.connection = connection
                if frozen.get("_closed"):
                    mount.connection = None
                    connection.close()
                    raise McpError("本轮 MCP 已结束")
                mount.live_names = {t["name"] for t in _normalize_tools(tools)}
                self._check_access(actor, mount, spec)
            if mount.live_names is not None and tool not in mount.live_names:
                raise McpError(f"服务未提供「{tool}」，请同步工具目录")
            connection = mount.connection
        from pulla.network import HttpReply
        check_active()
        if frozen.get("_closed"):
            raise McpError("本轮 MCP 已结束")
        result = connection.call(tool, arguments or {})
        if isinstance(result, HttpReply):
            return result.raw if getattr(result, "rpc_result", False) else result.as_dict()
        return result

    def close_freeze(self, frozen: dict):
        frozen["_closed"] = True
        for mount in frozen.get("_connections", {}).values():
            # An opener still in flight observes _closed and releases its own connection.
            if mount.connection is None:
                continue
            with mount.lock:
                connection, mount.connection = mount.connection, None
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    continue

    def public_freeze(self, frozen: dict) -> dict:
        return {
            "services": frozen.get("services") or [],
            "tools": [
                {
                    "name": item["name"],
                    "description": item.get("description") or "",
                    "service": item["service"],
                    "tool": item["tool"],
                    "readonly": bool(item.get("readonly")),
                }
                for item in frozen.get("tools") or []
            ],
            "degraded": frozen.get("degraded") or [],
        }

    def _public_enterprise(self, item: dict, health: dict | None = None, *, show_sealed=True) -> dict:
        if health is None:
            health = self.store.get_health(item["name"])
        return {
            "name": item["name"],
            "title": item["title"],
            "description": item["description"],
            "transport": item["transport"],
            "config": item["config"],
            "auth_schema": [
                {"key": entry.get("key"), "label": entry.get("label") or entry.get("key"), "env": entry.get("env"), "header": entry.get("header")}
                for entry in item.get("auth_schema") or []
            ],
            "tools": [t for t in _normalize_tools(item.get("tools") or []) if show_sealed or not t.get("seal_for_work")],
            "status": item["status"],
            "updated_at": item.get("updated_at"),
            "health": _public_health(health),
        }

    def _public_subscription(self, actor: str, sub: dict) -> dict:
        try:
            service = self._public_enterprise(self.store.get_enterprise(sub["service"]),show_sealed=False)
            missing = False
        except Missing:
            service = {"name": sub["service"], "title": sub["service"], "status": "missing"}
            missing = True
        return {
            "service": sub["service"],
            "tools": sub["tools"],
            "enabled": sub["enabled"],
            "credential_keys": self.secrets.mcp_keys(actor, sub["service"]),
            "has_credentials": bool(self.secrets.mcp_keys(actor, sub["service"])),
            "service_missing": missing,
            "catalog": service,
            "updated_at": sub.get("updated_at"),
        }


def _infer_readonly(item: dict) -> bool:
    annotations = item.get("annotations") or {}
    return bool(annotations.get("readOnlyHint")) if isinstance(annotations, dict) else False


def _normalize_tools(tools: list) -> list[dict]:
    """Catalogue entries: name, description, schema, and an access flag.

    ``readonly`` comes from an explicit admin choice, else the MCP
    ``annotations.readOnlyHint``; unknown means write (needs confirmation).
    """
    items = []
    seen = set()
    for item in tools or []:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not item.get("name") or item["name"] in seen:
            continue
        seen.add(item["name"])
        annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
        if "readonly" in item:
            readonly = bool(item["readonly"])
            source = item.get("readonly_source") or "admin"
        elif "readOnlyHint" in annotations:
            readonly = bool(annotations.get("readOnlyHint"))
            source = "annotation"
        else:
            readonly = False
            source = "default"
        if "destructive" in item:
            destructive = bool(item["destructive"])
        elif "destructiveHint" in annotations:
            destructive = bool(annotations.get("destructiveHint")) and not readonly
        else:
            destructive = not readonly
        entry = {
            "name": item["name"],
            "description": item.get("description") or "",
            "input_schema": item.get("input_schema") or item.get("inputSchema") or {"type": "object"},
            "readonly": readonly,
            "seal_for_work": item.get("seal_for_work") is True,
            "readonly_source": source,
            "destructive": destructive,
        }
        title = item.get("title") or annotations.get("title")
        if title:
            entry["title"] = title
        if annotations:
            entry["annotations"] = {
                key: annotations[key]
                for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint", "title")
                if key in annotations
            }
        items.append(entry)
    return items


def merge_tools(live: list, existing: list) -> list[dict]:
    """Live directory wins for names/schemas; admin read/write choices survive a resync."""
    previous = {item["name"]: item for item in _normalize_tools(existing or [])}
    merged = []
    for item in _normalize_tools([{k: v for k, v in tool.items() if k not in {"readonly", "readonly_source"}} for tool in live or [] if isinstance(tool, dict)]):
        old = previous.get(item["name"])
        if old:
            item["seal_for_work"] = old.get("seal_for_work", False)
        if old and old.get("readonly_source") == "admin":
            item["readonly"] = old["readonly"]
            item["readonly_source"] = "admin"
            item["destructive"] = old.get("destructive", not old["readonly"])
        merged.append(item)
    return merged


def _public_health(item: dict | None) -> dict:
    if not item:
        return {"status": "unknown", "error": "", "checked_at": None, "last_ok_at": None, "tool_count": 0, "source": None}
    return {
        "status": item.get("status") or "unknown",
        "error": item.get("error") or "",
        "checked_at": item.get("checked_at"),
        "last_ok_at": item.get("last_ok_at"),
        "tool_count": item.get("tool_count") or 0,
        "elapsed_ms": item.get("elapsed_ms") or 0,
        "source": item.get("source"),
    }
