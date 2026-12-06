"""Model endpoint settings. Keys are never returned to the frontend.

Process environment variables already present win over the on-disk file.
This module never opens or sources a .env file.
"""

from __future__ import annotations

import os

from pulla.harness.model import BASELINE_URL, AnthropicCompatibleModel, default_model_for
from pulla.harness.runtime import ModelCredential, looks_like_ark_plan
from pulla.secrets import SecretBox
from pulla.settings.presets import EFFORT_LEVELS, PROVIDERS, TIER_LABEL, TIERS, PresetStore, probe

_CRED_ENV = (
    "ANTHROPIC_API_KEY",
    "PULLA_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "PULLA_AUTH_TOKEN",
)


class SettingsService:
    def __init__(self, secrets: SecretBox, *, environ=None):
        self.secrets = secrets
        # When environ is None we are on the real process environment and may
        # snapshot credential values so child processes do not inherit them.
        self._captured: dict[str, str] = {}
        if environ is None:
            for name in _CRED_ENV:
                value = os.environ.get(name)
                if value:
                    self._captured[name] = value
        self.environ = environ
        self.presets = PresetStore(secrets)

    def isolate_process(self) -> None:
        """Drop credential variables from the real process environment.

        The Claude Agent SDK forwards the parent environment to its CLI, and
        options.env can only override names, not delete them. Call this only
        from the server entrypoint after settings have been constructed.
        """
        if self.environ is not None:
            return
        for name in _CRED_ENV:
            value = os.environ.pop(name, None)
            if value and name not in self._captured:
                self._captured[name] = value

    def _env(self):
        if self.environ is not None:
            return self.environ
        merged = dict(os.environ)
        merged.update(self._captured)
        return merged

    # ---- model presets (enterprise default + personal override) ----------
    def _env_key(self) -> str:
        env = self._env()
        return (
            env.get("PULLA_API_KEY")
            or env.get("ANTHROPIC_API_KEY")
            or env.get("PULLA_AUTH_TOKEN")
            or env.get("ANTHROPIC_AUTH_TOKEN")
            or ""
        )

    def _env_entry(self) -> dict | None:
        key = self._env_key()
        if not key:
            return None
        env = self._env()
        base = env.get("ANTHROPIC_BASE_URL") or env.get("PULLA_BASE_URL") or "https://api.anthropic.com"
        return {
            "id": "env",
            "name": "环境变量",
            "base_url": base,
            "model": env.get("PULLA_MODEL") or env.get("ANTHROPIC_MODEL") or default_model_for(base),
            "api_key": key,
        }

    def resolve(self, actor: str | None = None, choice: str | None = None) -> dict:
        """Pick the preset for a turn: session choice > personal > env > enterprise.

        Returns {"source", "scope", "item"} where item may carry the key; never
        hand this dict to the frontend, use public_model() instead.
        """
        fallback = None
        if choice:
            found = None
            if choice.startswith("@") and choice[1:] in TIERS:
                found = self.presets.tier_preset(actor, choice[1:])
            else:
                found = self.presets.find(actor, choice)
            if found and found[1].get("api_key"):
                return {"source": "session", "scope": found[0], "item": found[1], "choice": choice}
            fallback = "会话选择的模型不可用，已改用默认模型"
        enterprise, personal = self.presets.raw_layers(actor)
        chosen = personal.get("default")
        if chosen:
            for scope, layer in (("personal", personal), ("enterprise", enterprise)):
                item = next((p for p in layer["presets"] if p["id"] == chosen), None)
                if item and item.get("api_key"):
                    return {"source": "personal", "scope": scope, "item": item, "fallback": fallback}
        env_item = self._env_entry()
        if env_item:
            return {"source": "env", "scope": "env", "item": env_item, "fallback": fallback}
        chosen = enterprise.get("default")
        item = next((p for p in enterprise["presets"] if p.get("id") == chosen), None) if chosen else None
        if item is None:
            item = next((p for p in enterprise["presets"] if p.get("api_key")), None)
        if item and item.get("api_key"):
            return {"source": "enterprise", "scope": "enterprise", "item": item, "fallback": fallback}
        return {"source": "none", "scope": None, "item": item or {}, "fallback": fallback}

    def public_model(self, actor: str | None = None, choice: str | None = None) -> dict:
        picked = self.resolve(actor, choice)
        item = picked["item"] or {}
        configured = bool(item.get("api_key"))
        source = picked["source"]
        base = item.get("base_url") or BASELINE_URL
        legacy_source = {"env": "env", "none": "none"}.get(source, "file")
        out = {
            "configured": configured,
            "model": item.get("model") or default_model_for(base),
            "base_url": base,
            "source": legacy_source,
            "layer": source,
            "preset_id": item.get("id") if configured else None,
            "preset_name": item.get("name") or "",
            "connection_name": item.get("connection_name") or "",
        }
        if picked.get("fallback"):
            out["fallback"] = picked["fallback"]
        return out

    def update_model(self, payload: dict, actor: str | None = None, is_admin: bool = True) -> dict:
        """Legacy single-form save: admins edit the enterprise default preset,
        everyone else edits their personal default preset."""
        scope = "enterprise" if (is_admin or not actor) else "personal"
        owner = actor or ""
        layer = self.presets.layer_view(scope, owner)
        target = layer.get("default")
        fields = {k: payload[k] for k in ("model", "base_url", "api_key") if k in payload}
        if target and any(p["id"] == target for p in layer["presets"]):
            self.presets.update(scope, owner, target, fields)
        else:
            base = fields.get("base_url") or "https://api.anthropic.com"
            created = self.presets.create(
                scope,
                owner,
                {
                    "name": "个人默认" if scope == "personal" else "企业默认",
                    "model": fields.get("model") or default_model_for(base),
                    "base_url": base,
                    "api_key": fields.get("api_key") or "",
                },
            )
            self.presets.set_slots(scope, owner, {"default": created["id"]})
        return self.public_model(actor)

    def models_overview(self, actor: str, is_admin: bool) -> dict:
        env_item = self._env_entry()
        return {
            "enterprise": self.presets.layer_view("enterprise", actor),
            "personal": self.presets.layer_view("personal", actor),
            "resolved": self.public_model(actor),
            "env": (
                {"model": env_item["model"], "base_url": env_item["base_url"]} if env_item else None
            ),
            "can_edit_enterprise": bool(is_admin),
            "tiers": list(TIERS),
            "effort_levels": list(EFFORT_LEVELS),
            "providers": [{"id": k, "label": v} for k, v in PROVIDERS.items()],
        }

    def session_choices(self, actor: str) -> list[dict]:
        """Usable presets for the in-session switcher (no keys)."""
        enterprise, personal = self.presets.raw_layers(actor)
        out = []
        for tier in TIERS:
            found = self.presets.tier_preset(actor, tier)
            if found:
                out.append({"id": "@" + tier, "label": TIER_LABEL[tier], "model": found[1].get("model") or "", "scope": found[0], "tier": tier})
        for scope, layer in (("personal", personal), ("enterprise", enterprise)):
            for item in layer["presets"]:
                if item.get("api_key"):
                    out.append({"id": item["id"], "label": item.get("name") or item.get("model"), "model": item.get("model") or "", "scope": scope, "tier": item.get("tier") or "", "connection_id": item.get("connection_id"), "connection_name": item.get("connection_name") or ""})
        return out

    def test_preset(self, actor: str, is_admin: bool, payload: dict, *, discover=False) -> dict:
        preset_id = (payload.get("preset_id") or "").strip()
        base_url = (payload.get("base_url") or "").strip()
        model = (payload.get("model") or "").strip()
        key = (payload.get("api_key") or "").strip()
        scope = None
        effort = ""
        if preset_id:
            found = self.presets.find(actor, preset_id)
            if not found:
                from pulla.work.errors import Missing

                raise Missing("找不到这个模型预设")
            scope, item = found
            effort = item.get("effort") or ""
            if scope == "enterprise" and not is_admin and (base_url or model or key):
                raise ValueError("只有管理员可以改企业预设")
            base_url = base_url or item.get("base_url") or ""
            model = model or item.get("model") or ""
            key = key or item.get("api_key") or ""
        if discover:
            from pulla.settings.presets import discover_models
            return discover_models(base_url, key)
        result = probe(base_url, model, key, effort=effort)
        if preset_id and scope and not (payload.get("base_url") or payload.get("model") or payload.get("api_key")):
            self.presets.record_test(scope, actor, preset_id, result)
        return result

    def tool_policy(self, actor: str) -> dict:
        data = self.secrets.get_json("tool-policy") or {}
        raw = data.get(actor) if isinstance(data, dict) else None
        return dict(raw) if isinstance(raw, dict) else {}

    def update_tool_policy(self, actor: str, payload: dict) -> dict:
        from pulla.harness.tools_catalog import ALLOWED, CATALOG

        current = self.tool_policy(actor)
        incoming = payload.get("policies") if isinstance(payload.get("policies"), dict) else payload
        known = {item["id"] for item in CATALOG}
        for key, value in (incoming or {}).items():
            if key not in known:
                continue
            if value not in ALLOWED:
                raise ValueError("工具权限只能是默认允许、每次确认或禁用")
            current[key] = value
        data = self.secrets.get_json("tool-policy") or {}
        data[actor] = current
        self.secrets.put_json("tool-policy", data)
        return current

    def command_allows(self, actor: str) -> list[dict]:
        data = self.secrets.get_json("command-allows") or {}
        raw = data.get(actor) if isinstance(data, dict) else None
        return list(raw) if isinstance(raw, list) else []

    def add_command_allow(self, actor: str, tool: str, arguments: dict | None) -> list[dict]:
        from pulla.harness.tools_catalog import command_pattern, tool_title

        pattern = command_pattern(tool, arguments or {})
        if not pattern:
            return self.command_allows(actor)
        current = self.command_allows(actor)
        if any(item.get("tool") == tool and item.get("pattern") == pattern for item in current):
            return current
        current.append({
            "id": f"{tool}:{pattern}",
            "tool": tool,
            "pattern": pattern,
            "label": f"{tool_title(tool)}：{pattern} …",
        })
        data = self.secrets.get_json("command-allows") or {}
        data[actor] = current
        self.secrets.put_json("command-allows", data)
        return current

    def remove_command_allow(self, actor: str, allow_id: str) -> list[dict]:
        current = [item for item in self.command_allows(actor) if item.get("id") != allow_id]
        data = self.secrets.get_json("command-allows") or {}
        data[actor] = current
        self.secrets.put_json("command-allows", data)
        return current

    def credential(self, actor: str | None = None, choice: str | None = None) -> ModelCredential | None:
        picked = self.resolve(actor, choice)
        item = picked["item"] or {}
        key = item.get("api_key") or ""
        if not key:
            return None
        base = item.get("base_url") or "https://api.anthropic.com"
        model = item.get("model") or default_model_for(base)
        auth = "auth_token" if looks_like_ark_plan(base) or "/api/coding" in (base or "").lower() else "api_key"
        if picked["source"] == "env":
            env = self._env()
            if (env.get("PULLA_AUTH_TOKEN") or env.get("ANTHROPIC_AUTH_TOKEN")) and not (
                env.get("PULLA_API_KEY") or env.get("ANTHROPIC_API_KEY")
            ):
                auth = "auth_token"
        return ModelCredential(api_key=key, base_url=base, model=model, auth=auth, effort=item.get("effort") or "")

    def build_model(self, override=None, actor: str | None = None, choice: str | None = None):
        if override is not None:
            return override
        cred = self.credential(actor, choice)
        if cred is None:
            return None
        return AnthropicCompatibleModel(api_key=cred.api_key, base_url=cred.base_url, model=cred.model)
