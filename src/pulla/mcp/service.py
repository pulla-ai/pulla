"""MCP enterprise pool, account subscriptions, and per-turn tool freeze."""

from __future__ import annotations

from uuid import uuid4

from pulla.mcp.client import ConnectorHub, McpError, probe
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

    def register_connector_source(self, actor: str, payload: dict) -> dict:
        self.access.require_connector_admin(actor)
        service = self._build_service({"transport": "http", **payload})
        if service["transport"] != "http":
            raise ValueError("连接器专用 MCP 源需要 HTTP 地址")
        name = service["name"]
        try:
            previous = self.store.get_enterprise(name, include_connector_sources=True)
        except Missing:
            previous = {}
        if previous and not previous["connector_only"]:
            raise Conflict("该标识已用于企业对话 MCP 池，请使用独立标识")
        old_config = previous.get("config") or {}
        same_target = service["config"]["url"] == old_config.get("url")
        old_ref = old_config.get("source_credential_ref") if same_target else None
        stored = self.secrets.get_json(old_ref) if old_ref else {}
        # Keep the target and its write-only credentials together when a template is published.
        if same_target and "auth_schema" not in payload and "auth" not in payload:
            service["auth_schema"] = previous["auth_schema"]
        schema = [dict(item) for item in service["auth_schema"] if isinstance(item, dict)]
        headers = payload.get("headers", (payload.get("config") or {}).get("headers", {}))
        supplied = payload.get("credentials", {})
        if not isinstance(headers, dict) or not isinstance(supplied, dict):
            raise ValueError("请求头与鉴权字段应为键值对象")
        fields = {item.get("key") for item in schema if item.get("key")}
        if any(k not in fields or k.startswith("header:") or not isinstance(v, str) for k, v in supplied.items()):
            raise ValueError("请先在 auth_schema 声明鉴权字段")
        values = {**stored, **supplied}
        for header, value in headers.items():
            if not isinstance(value, str) or not header.strip() or any(c in header + value for c in "\r\n"):
                raise ValueError("请求头名称或值无效")
            key = "header:" + header.lower()
            schema = [item for item in schema if item.get("key") != key]
            if value:
                schema.append({"key": key, "header": header})
            values[key] = value
        # A personal field mapped to the same header takes precedence over the source default.
        service["auth_schema"] = sorted(schema, key=lambda item: not str(item.get("key", "")).startswith("header:"))
        values = {item["key"]: values[item["key"]] for item in schema if values.get(item.get("key"))}
        result = self._probe(actor, service, values)
        if not result["ok"]:
            raise Conflict("MCP 源连接失败：" + result["error"])
        choices = list(payload.get("tools") or []) + previous.get("tools", [])
        service["tools"] = merge_tools(result["tools"], choices)
        if values:
            ref = old_ref if stored == values else "connector-source-" + uuid4().hex
            if ref != old_ref:
                self.secrets.put_json(ref, values)
            service["config"]["source_credential_ref"] = ref
        saved = self.store.upsert_enterprise(actor, service, connector_only=True, expected_version=previous.get("updated_at", ""))
        return {"name": name, "title": saved["title"], "connector_only": True, "tools": saved["tools"]}

    def _build_service(self, payload: dict) -> dict:
        name = require_name(payload.get("name") or "", label="服务名")
        transport = (payload.get("transport") or "").strip()
        if transport not in {"stdio", "http"}:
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
        """Open enabled subscriptions for this turn. Failures degrade instead of aborting the session."""
        frozen = {"services": [], "tools": [], "degraded": [], "readonly_only":readonly_only}
        from pulla.execution import check_active

        connections = {}
        subscriptions = self.store.list_subscriptions(actor)
        subscribed = {s["service"] for s in subscriptions}
        requested = {}
        for name in work_tools:
            if parsed := parse_tool_name(name):
                requested.setdefault(parsed[0], []).append(parsed[1])
        subscriptions += [{"service":name, "enabled":True, "tools":tools} for name,tools in requested.items() if name not in subscribed]
        for sub in subscriptions:
            try:
                check_active()
            except (TimeoutError, InterruptedError):
                break
            if not sub["enabled"]:
                continue
            try:
                service = self.store.get_enterprise(sub["service"])
            except Missing:
                frozen["degraded"].append({"service": sub["service"], "reason": "企业池里已经没有这个服务"})
                continue
            if service["status"] != "published":
                frozen["degraded"].append({"service": sub["service"], "reason": "企业服务已停用"})
                continue
            credentials = self.secrets.get_mcp(actor, sub["service"])
            try:
                connection = self.hub.open({**service, "_actor": actor}, credentials)
                try:
                    live_tools = connection.list_tools()
                except Exception:
                    connection.close()
                    raise
            except McpError as exc:
                frozen["degraded"].append({"service": sub["service"], "reason": str(exc)})
                self._note_health(sub["service"], "down", str(exc))
                continue
            except Exception as exc:  # noqa: BLE001 — degrade, do not crash the turn
                frozen["degraded"].append({"service": sub["service"], "reason": "连接失败"})
                self._note_health(sub["service"], "down", f"连接失败（{exc.__class__.__name__}）")
                continue
            self._note_health(sub["service"], "ok", "", tool_count=len(live_tools))
            catalog = {item["name"]: item for item in _normalize_tools(service["tools"] or live_tools)}
            # Prefer the live list, but stay within the enterprise catalogue when one was declared.
            declared = {item["name"] for item in service["tools"]} if service["tools"] else set(catalog)
            live_names = [item.get("name") for item in live_tools if item.get("name")]
            if live_names:
                names = [name for name in live_names if not declared or name in declared]
            else:
                names = list(declared)
            if sub["tools"] is not None:
                names = [name for name in names if name in set(sub["tools"])]
            specs = []
            for name in names:
                meta = catalog.get(name) or next((item for item in live_tools if item.get("name") == name), {"name": name})
                if meta.get("seal_for_work") or (readonly_only and not meta.get("readonly")):
                    continue
                public_name = tool_name(sub["service"], name)
                specs.append(
                    {
                        "name": public_name,
                        "description": meta.get("description") or f"{service['title']} / {name}",
                        "input_schema": meta.get("input_schema") or meta.get("inputSchema") or {"type": "object"},
                        "service": sub["service"],
                        "tool": name,
                        # Read-only tools auto-allow; everything else goes through confirm.
                        "readonly": bool(meta.get("readonly")) if name in catalog else _infer_readonly(meta),
                    }
                )
            frozen["services"].append({"name": sub["service"], "title": service["title"], "tools": [s["tool"] for s in specs]})
            frozen["tools"].extend(specs)
            connections[sub["service"]] = connection
        frozen["_connections"] = connections
        return frozen

    def _note_health(self, service: str, status: str, error: str, *, tool_count: int = 0):
        try:
            self.store.put_health(service, {"status": status, "error": error, "tool_count": tool_count, "source": "session"})
        except Exception:
            pass

    def call(self, frozen: dict, name: str, arguments: dict | None = None):
        parsed = parse_tool_name(name)
        if not parsed:
            raise ValueError("这不是一个 MCP 工具")
        service, tool = parsed
        connections = frozen.get("_connections") or {}
        if service not in connections:
            raise McpError(f"本轮没有挂上服务「{service}」")
        allowed = {item["name"] for item in frozen.get("tools") or []}
        if name not in allowed:
            raise McpError(f"本轮未启用工具「{name}」")
        live = self.store.get_enterprise(service)
        live_tool = next((t for t in live["tools"] if t["name"]==tool),{})
        if live["status"]!="published" or (frozen.get("readonly_only") and live["tools"] and not live_tool.get("readonly")):
            raise McpError("工具权限已更新，请刷新本轮可用工具")
        if live_tool.get("seal_for_work"):
            raise McpError("此工具已封印，仅由工单执行")
        return connections[service].call(tool, arguments or {})

    def close_freeze(self, frozen: dict):
        for connection in (frozen.get("_connections") or {}).values():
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
