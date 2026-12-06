"""Provider connections and their models, scoped to enterprise or personal accounts.

Storage lives in secrets/models.json (0600). Keys are write-only: every public
view only reports whether a key is configured. The legacy secrets/model.json is migrated
once into an enterprise preset and left untouched on disk.

Resolution order for a turn: session choice > personal default > environment
variables > enterprise default.
"""

from __future__ import annotations

import json
import re
import secrets as _rand
from functools import wraps
import socket
import threading
import time
import urllib.error
import urllib.request

from pulla.harness.model import _headers

TIERS = ("haiku", "sonnet", "opus", "reasoning", "fast")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
TIER_LABEL = {tier: tier for tier in TIERS}
SCOPES = ("enterprise", "personal")
PROVIDERS = {
    "ark": "火山方舟",
    "openai": "OpenAI（Messages 网关）",
    "siliconflow": "硅基流动（Messages 网关）",
    "ollama": "Ollama",
    "anthropic": "Anthropic",
    "deepseek": "DeepSeek",
    "openrouter": "OpenRouter",
    "custom": "自定义",
}
LEGACY_ID = "e-legacy"
_ID = re.compile(r"^[ep]-[A-Za-z0-9_-]{1,40}$")


def guess_provider(base_url: str) -> str:
    text = (base_url or "").lower()
    if "volces.com" in text:
        return "ark"
    if "anthropic.com" in text:
        return "anthropic"
    if "deepseek" in text:
        return "deepseek"
    if "openrouter" in text:
        return "openrouter"
    return "custom"


def redact(text: str, *keys: str) -> str:
    out = str(text or "")
    for key in keys:
        if key and len(key) >= 4:
            out = out.replace(key, "••••")
    # Generic long token shapes (sk-..., bearer blobs).
    out = re.sub(r"(sk-|Bearer\s+)[A-Za-z0-9._-]{8,}", r"\1••••", out)
    return out




def _serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class PresetStore:
    """Connections own credentials; stable model IDs remain session choices."""

    def __init__(self, secrets):
        self.secrets = secrets
        self._lock = threading.RLock()

    @_serialized
    def _load(self) -> dict:
        data = self.secrets.get_json("models")
        if not data:
            data = {"version": 1, "enterprise": {"presets": []}, "personal": {}}
            legacy = self.secrets.get_model()
            if any(legacy.get(k) for k in ("api_key", "model", "base_url")):
                data["enterprise"] = {
                    "presets": [{"id": LEGACY_ID, "name": "企业默认", "tier": "fast",
                                 "provider": guess_provider(legacy.get("base_url") or ""), **legacy}],
                    "default": LEGACY_ID, "fast": LEGACY_ID,
                }
        data.setdefault("enterprise", {}).setdefault("presets", [])
        data.setdefault("personal", {})
        if data.get("version", 1) < 2:
            for layer in [data["enterprise"], *data["personal"].values()]:
                connections = []
                for item in layer.get("presets", []):
                    identity = (item.get("provider") or "custom", (item.get("base_url") or "").rstrip("/"), item.get("api_key") or "")
                    conn = next((c for c in connections if (c["provider"], c["base_url"], c["api_key"]) == identity), None)
                    if conn is None:
                        conn = {"id": "c-" + _rand.token_hex(6), "name": item.get("name") or PROVIDERS.get(identity[0], "自定义"),
                                "provider": identity[0], "base_url": identity[1], "api_key": identity[2]}
                        connections.append(conn)
                    item["connection_id"] = conn["id"]
                    for field in ("provider", "base_url", "api_key"):
                        item.pop(field, None)
                layer["connections"] = connections
            data["version"] = 2
            self._save(data)
        return data

    def _save(self, data: dict) -> None:
        self.secrets.put_json("models", data)

    def _layer(self, data: dict, scope: str, actor: str, create: bool = False) -> dict:
        if scope == "enterprise":
            return data["enterprise"]
        if scope != "personal":
            raise ValueError("范围只能是企业或个人")
        layer = data["personal"].get(actor)
        if layer is None:
            layer = {"presets": [], "connections": []}
            if create:
                data["personal"][actor] = layer
        return layer

    @staticmethod
    def _expanded(layer: dict) -> dict:
        connections = {c["id"]: c for c in layer.get("connections", [])}
        items = []
        for model in layer.get("presets", []):
            conn = connections.get(model.get("connection_id"), {})
            items.append({**conn, **model, "connection_name": conn.get("name", "")})
        return {**layer, "presets": items}

    @staticmethod
    def public_preset(item: dict, scope: str) -> dict:
        return {
            "id": item.get("id"), "scope": scope,
            "name": item.get("name") or item.get("model") or item.get("id"),
            "provider": item.get("provider") or "custom",
            "provider_label": PROVIDERS.get(item.get("provider") or "custom", "自定义"),
            "base_url": item.get("base_url") or "", "model": item.get("model") or "",
            "tier": item.get("tier") or "", "effort": item.get("effort") or "", "has_key": bool(item.get("api_key")),
            "connection_id": item.get("connection_id"), "connection_name": item.get("connection_name") or "",
            "last_test": item.get("last_test"),
        }

    def layer_view(self, scope: str, actor: str) -> dict:
        layer = self._expanded(self._layer(self._load(), scope, actor))
        presets = [self.public_preset(p, scope) for p in layer["presets"]]
        connections = [{"id": c["id"], "scope": scope, "name": c["name"], "provider": c["provider"],
                        "base_url": c["base_url"], "has_key": bool(c.get("api_key")),
                        "models": [p for p in presets if p["connection_id"] == c["id"]]}
                       for c in layer.get("connections", [])]
        return {"presets": presets, "connections": connections,
                **{slot: layer.get(slot) or None for slot in ("default", *TIERS)}}

    def _clean_fields(self, payload: dict, partial: bool) -> dict:
        fields = {}
        for name in ("name", "base_url", "model", "provider"):
            if name in payload or not partial:
                fields[name] = str(payload.get(name) or "").strip()
        if "base_url" in fields and fields["base_url"]:
            if not re.match(r"^https?://", fields["base_url"]):
                raise ValueError("接口地址需要以 http:// 或 https:// 开头")
            fields["base_url"] = fields["base_url"].rstrip("/")
        if "provider" in fields:
            fields["provider"] = fields["provider"] or guess_provider(fields.get("base_url") or "")
            if fields["provider"] not in PROVIDERS:
                raise ValueError("不认识的供应商")
        if "tier" in payload or not partial:
            tier = str(payload.get("tier") or "").strip()
            if tier and tier not in TIERS:
                raise ValueError("未知模型快捷方式")
            fields["tier"] = tier
        if "effort" in payload or not partial:
            effort = str(payload.get("effort") or "").strip()
            if effort and effort not in EFFORT_LEVELS:
                raise ValueError("effort 必须是 low、medium、high、xhigh 或 max")
            fields["effort"] = effort
        if payload.get("api_key"):
            fields["api_key"] = str(payload["api_key"]).strip()
        if payload.get("clear_key"):
            fields["api_key"] = ""
        return fields

    @staticmethod
    def _repair_slots(layer: dict, scope: str, data: dict) -> None:
        ids = {p["id"] for p in layer["presets"]}
        enterprise_ids = {p["id"] for p in data["enterprise"]["presets"]}
        if scope == "enterprise":
            for member in data["personal"].values():
                default = member.get("default")
                if default and default not in enterprise_ids and not any(p["id"] == default for p in member["presets"]):
                    member["default"] = None
        for slot in ("default", *TIERS):
            allowed = ids | enterprise_ids if scope == "personal" and slot == "default" else ids
            if layer.get(slot) not in allowed:
                layer[slot] = None
        if scope == "enterprise" and not layer.get("default") and layer["presets"]:
            layer["default"] = layer["presets"][0]["id"]

    @_serialized
    def save_connection(self, scope: str, actor: str, payload: dict, connection_id: str | None = None) -> dict:
        from pulla.work.errors import Missing

        data = self._load()
        layer = self._layer(data, scope, actor, create=True)
        connections = layer.setdefault("connections", [])
        original = next((c for c in connections if c["id"] == connection_id), None)
        if connection_id and original is None:
            raise Missing("找不到这个供应商预设")
        if not connection_id and len(connections) >= 30:
            raise ValueError("供应商预设最多 30 个")
        fields = self._clean_fields(payload, partial=bool(original))
        conn = {**(original or {"id": "c-" + _rand.token_hex(6)}),
                **{k: v for k, v in fields.items() if k in ("name", "provider", "base_url", "api_key")}}
        if not conn.get("base_url"):
            raise ValueError("请填写接口地址")
        conn["name"] = conn.get("name") or PROVIDERS.get(conn.get("provider"), "自定义")
        old_models = {p["id"]: p for p in layer["presets"] if p.get("connection_id") == conn["id"]}
        rows = payload.get("models", list(old_models.values()))
        if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError("每个供应商预设需要 1–100 个模型")
        models, seen_ids, seen_names = [], set(), set()
        changed_connection = any(conn.get(k) != (original or {}).get(k) for k in ("base_url", "api_key"))
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("模型配置格式不正确")
            cleaned = self._clean_fields(row, partial=False)
            if not cleaned.get("model"):
                raise ValueError("请填写模型 ID")
            model_id = row.get("id") or ("e-" if scope == "enterprise" else "p-") + _rand.token_hex(6)
            if row.get("id") and model_id not in old_models:
                raise ValueError("只能修改此供应商预设中的模型")
            if model_id in seen_ids or cleaned["model"] in seen_names:
                raise ValueError("同一个供应商预设中不能重复添加模型")
            seen_ids.add(model_id)
            seen_names.add(cleaned["model"])
            model = {"id": model_id, "connection_id": conn["id"], "model": cleaned["model"],
                     "name": cleaned["name"] or cleaned["model"], "tier": cleaned["tier"], "effort": cleaned["effort"]}
            old = old_models.get(model_id, {})
            if not changed_connection and old.get("model") == model["model"] and (old.get("effort") or "") == model["effort"] and old.get("last_test"):
                model["last_test"] = old["last_test"]
            models.append(model)
        layer["connections"] = [conn if c["id"] == conn["id"] else c for c in connections] if original else [*connections, conn]
        # Keep existing ordering (including defaults) stable while replacing this connection's models.
        remaining = [p for p in layer["presets"] if p.get("connection_id") != conn["id"]]
        insertion = next((i for i, p in enumerate(layer["presets"]) if p.get("connection_id") == conn["id"]), len(remaining))
        layer["presets"] = remaining[:insertion] + models + remaining[insertion:]
        self._repair_slots(layer, scope, data)
        for model in models:
            if model.get("tier") and not layer.get(model["tier"]):
                layer[model["tier"]] = model["id"]
        self._save(data)
        return next(c for c in self.layer_view(scope, actor)["connections"] if c["id"] == conn["id"])

    @_serialized
    def delete_connection(self, scope: str, actor: str, connection_id: str) -> None:
        from pulla.work.errors import Missing

        data = self._load()
        layer = self._layer(data, scope, actor)
        if not any(c["id"] == connection_id for c in layer.get("connections", [])):
            raise Missing("找不到这个供应商预设")
        layer["connections"] = [c for c in layer["connections"] if c["id"] != connection_id]
        layer["presets"] = [p for p in layer["presets"] if p.get("connection_id") != connection_id]
        self._repair_slots(layer, scope, data)
        self._save(data)

    # Compatibility for existing callers; connection fields remain shared.
    @_serialized
    def create(self, scope: str, actor: str, payload: dict) -> dict:
        conn = self.save_connection(scope, actor, {**payload, "models": [payload]})
        return conn["models"][0]

    @_serialized
    def update(self, scope: str, actor: str, preset_id: str, payload: dict) -> dict:
        from pulla.work.errors import Missing

        layer = self._layer(self._load(), scope, actor)
        item = next((p for p in layer["presets"] if p["id"] == preset_id), None)
        if not item:
            raise Missing("找不到这个模型预设")
        fields = self._clean_fields(payload, partial=True)
        models = [{**p, **{k: v for k, v in fields.items() if k in ("name", "model", "tier", "effort")}} if p["id"] == preset_id else p
                  for p in layer["presets"] if p.get("connection_id") == item["connection_id"]]
        conn = self.save_connection(scope, actor, {**{k: v for k, v in payload.items() if k in ("base_url", "provider", "api_key", "clear_key")}, "models": models}, item["connection_id"])
        return next(p for p in conn["models"] if p["id"] == preset_id)

    @_serialized
    def delete(self, scope: str, actor: str, preset_id: str) -> None:
        from pulla.work.errors import Missing

        data = self._load()
        layer = self._layer(data, scope, actor)
        if not any(p["id"] == preset_id for p in layer["presets"]):
            raise Missing("找不到这个模型预设")
        layer["presets"] = [p for p in layer["presets"] if p["id"] != preset_id]
        used = {p["connection_id"] for p in layer["presets"]}
        layer["connections"] = [c for c in layer["connections"] if c["id"] in used]
        self._repair_slots(layer, scope, data)
        self._save(data)

    @_serialized
    def set_slots(self, scope: str, actor: str, payload: dict) -> dict:
        data = self._load()
        layer = self._layer(data, scope, actor, create=True)
        ids = {p.get("id") for p in layer["presets"]}
        for slot in ("default", *TIERS):
            if slot in payload:
                value = payload.get(slot) or None
                allowed = ids
                if scope == "personal" and slot == "default":
                    allowed = ids | {p["id"] for p in self._expanded(data["enterprise"])["presets"] if p.get("api_key")}
                if value is not None and value not in allowed:
                    raise ValueError("请选择当前可用的模型")
                layer[slot] = value
        self._save(data)
        return self.layer_view(scope, actor)

    @_serialized
    def record_test(self, scope: str, actor: str, preset_id: str, result: dict) -> None:
        data = self._load()
        for item in self._layer(data, scope, actor)["presets"]:
            if item["id"] == preset_id:
                item["last_test"] = {k: result.get(k) for k in ("ok", "latency_ms", "message", "tested_at")}
                self._save(data)
                return

    def find(self, actor: str | None, preset_id: str | None) -> tuple[str, dict] | None:
        enterprise, personal = self.raw_layers(actor)
        for scope, layer in (("personal", personal), ("enterprise", enterprise)):
            for item in layer["presets"]:
                if preset_id and item["id"] == preset_id:
                    return scope, item
        return None

    def raw_layers(self, actor: str | None) -> tuple[dict, dict]:
        data = self._load()
        return self._expanded(data["enterprise"]), self._expanded(self._layer(data, "personal", actor) if actor else {"presets": []})

    def tier_preset(self, actor: str | None, tier: str) -> tuple[str, dict] | None:
        enterprise, personal = self.raw_layers(actor)
        for scope, layer in (("personal", personal), ("enterprise", enterprise)):
            chosen = layer.get(tier) or next((p["id"] for p in layer["presets"] if p.get("tier") == tier and p.get("api_key")), None)
            found = next((p for p in layer["presets"] if p["id"] == chosen and p.get("api_key")), None)
            if found:
                return scope, found
        return None


def probe(base_url: str, model: str, api_key: str, *, timeout: float = 20.0, effort: str = "") -> dict:
    """Send one minimal Anthropic-compatible request. Never returns the key."""
    from pulla.persist import now as stamp_now

    started = time.monotonic()
    result = {"ok": False, "latency_ms": None, "status": None, "message": "", "tested_at": stamp_now(), "model": model}
    if not api_key:
        result["message"] = "还没有填写密钥"
        return result
    if not base_url or not model:
        result["message"] = "接口地址和模型名都要填写"
        return result
    payload = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]}
    if effort:
        payload["output_config"] = {"effort": effort}
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/messages",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=_headers(base_url, api_key),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["status"] = response.status
            try:
                reply = json.loads(response.read(256 * 1024))
            except (ValueError, UnicodeDecodeError):
                reply = None
            valid = isinstance(reply, dict) and isinstance(reply.get("content"), list) and bool(reply.get("stop_reason"))
            result["ok"] = valid
            result["message"] = "Messages 请求成功" if valid else "接口未返回 Anthropic Messages 响应，请检查网关协议"
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("type") or "")
            elif isinstance(err, str):
                detail = err
            elif isinstance(body, dict):
                detail = str(body.get("message") or "")
        except Exception:
            detail = ""
        hint = {
            400: "请求被拒绝，多半是模型名不对或该端点不支持",
            401: "密钥无效或已过期",
            403: "没有权限使用这个模型",
            404: "接口地址或模型名不对",
            429: "被限流或额度用完",
        }.get(exc.code, "模型接口返回错误" if exc.code < 500 else "模型服务暂时不可用")
        detail = redact(detail, api_key)[:200]
        result["message"] = f"{hint}（HTTP {exc.code}）" + (f"：{detail}" if detail else "")
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.timeout) or "timed out" in str(reason):
            result["message"] = f"连接超时（{int(timeout)} 秒内没有响应）"
        elif isinstance(reason, socket.gaierror):
            result["message"] = "域名解析失败，请检查接口地址"
        elif isinstance(reason, ConnectionRefusedError):
            result["message"] = "连接被拒绝，请检查接口地址和端口"
        else:
            result["message"] = "连不上接口：" + redact(str(reason), api_key)[:160]
    except (TimeoutError, socket.timeout):
        result["message"] = f"连接超时（{int(timeout)} 秒内没有响应）"
    except Exception as exc:  # pragma: no cover - defensive
        result["message"] = "测试失败：" + redact(type(exc).__name__, api_key)
    result["latency_ms"] = int((time.monotonic() - started) * 1000)
    return result


def discover_models(base_url: str, api_key: str, *, timeout=12) -> dict:
    import urllib.request
    import urllib.error
    import json
    base_url = base_url.rstrip("/")
    if not base_url.startswith(("https://", "http://")) or not api_key:
        raise ValueError("请先填写接口地址和密钥")
    url = base_url + ("/models" if base_url.endswith("/v1") else "/v1/models")
    req = urllib.request.Request(url, headers={"x-api-key": api_key, "Authorization": f"Bearer {api_key}", "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read(512 * 1024 + 1)
            if len(raw) > 512 * 1024: raise ValueError("模型目录过大，请手动填写")
            body = json.loads(raw)
        items = body.get("data", [])
        models = [{"id": str(x["id"]), "name": str(x.get("display_name") or x["id"])}
                  for x in items if isinstance(x, dict) and x.get("id")][:500]
        return {"models": models, "message": f"已读取 {len(models)} 个模型" if models else "供应商没有返回模型目录，可直接填写模型名。"}
    except urllib.error.HTTPError as exc:
        if exc.code in {401,403}: raise ValueError("密钥无效或没有读取模型目录的权限") from None
        return {"models": [], "message": f"此接口未提供可用模型目录（HTTP {exc.code}），请手动填写模型名。"}
    except (TimeoutError, OSError):
        raise ValueError("读取模型目录超时或连接失败，可以手动填写模型名后测试连接") from None
