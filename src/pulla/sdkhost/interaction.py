"""Validation and normalization for RequestUserInteraction dynamic form cards."""

from __future__ import annotations

from typing import Any

INTERACTION_TOOL_NAME = "RequestUserInteraction"
ALLOWED_FIELD_TYPES = frozenset({"text", "textarea", "number", "date", "select", "checkbox"})
MAX_FIELDS = 12
MAX_OPTIONS = 30
MAX_VALUE_CHARS = 4000


def parse_interaction_form(tool_input: dict[str, Any]) -> dict[str, Any]:
    """Validate RequestUserInteraction input and return a normalized UI schema."""
    if not isinstance(tool_input, dict):
        raise ValueError("RequestUserInteraction 参数必须是对象")
    title = str(tool_input.get("title") or "").strip()
    if not title:
        raise ValueError("RequestUserInteraction 需要非空的 title")
    description = str(tool_input.get("description") or "").strip()[:600]
    confirm_label = str(tool_input.get("confirm_label") or "提交").strip()[:32] or "提交"
    cancel_label = str(tool_input.get("cancel_label") or "取消").strip()[:32] or "取消"
    raw_fields = tool_input.get("fields")
    if not isinstance(raw_fields, list) or not 1 <= len(raw_fields) <= MAX_FIELDS:
        raise ValueError(f"RequestUserInteraction 需要 1-{MAX_FIELDS} 个字段")
    seen: set[str] = set()
    fields: list[dict[str, Any]] = []
    for raw in raw_fields:
        if not isinstance(raw, dict):
            raise ValueError("每个字段必须是对象")
        name = str(raw.get("name") or "").strip()
        if not name or len(name) > 64:
            raise ValueError("每个字段需要有效的 name")
        if name in seen:
            raise ValueError(f"字段名重复：{name}")
        seen.add(name)
        label = str(raw.get("label") or name).strip()[:120]
        ftype = str(raw.get("type") or "text").strip().lower()
        if ftype not in ALLOWED_FIELD_TYPES:
            raise ValueError(f"不支持的字段类型：{ftype}")
        item: dict[str, Any] = {
            "name": name,
            "label": label,
            "type": ftype,
            "required": bool(raw.get("required")),
            "placeholder": str(raw.get("placeholder") or "").strip()[:200],
        }
        if "default" in raw and raw["default"] is not None:
            item["default"] = bool(raw["default"]) if ftype == "checkbox" else str(raw["default"])[:MAX_VALUE_CHARS]
        if ftype == "select":
            raw_opts = raw.get("options")
            if not isinstance(raw_opts, list) or not 1 <= len(raw_opts) <= MAX_OPTIONS:
                raise ValueError(f"下拉字段「{label}」需要 1-{MAX_OPTIONS} 个选项")
            opts: list[dict[str, str]] = []
            for opt in raw_opts:
                if isinstance(opt, str) and opt.strip():
                    val = opt.strip()[:200]
                    opts.append({"label": val, "value": val})
                elif isinstance(opt, dict):
                    val = str(opt.get("value") if opt.get("value") is not None else opt.get("label") or "").strip()[:200]
                    lbl = str(opt.get("label") or val).strip()[:200]
                    if val:
                        opts.append({"label": lbl, "value": val})
            if not opts:
                raise ValueError(f"下拉字段「{label}」缺少有效选项")
            item["options"] = opts
        fields.append(item)
    return {
        "title": title[:160],
        "description": description,
        "confirm_label": confirm_label,
        "cancel_label": cancel_label,
        "fields": fields,
    }


def normalize_form_values(form: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Extract and coerce user-submitted values according to the form schema."""
    source = raw.get("values") if isinstance(raw.get("values"), dict) else raw
    if not isinstance(source, dict):
        source = {}
    values: dict[str, Any] = {}
    for field in form.get("fields") or []:
        name = field["name"]
        ftype = field["type"]
        val = source.get(name)
        if ftype == "checkbox":
            if isinstance(val, bool):
                values[name] = val
            elif isinstance(val, str):
                values[name] = val.strip().lower() in {"1", "true", "yes", "on"}
            else:
                values[name] = bool(val)
        elif ftype == "number":
            if val is None or val == "":
                values[name] = ""
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                values[name] = val
            else:
                text = str(val).strip()[:64]
                try:
                    num = float(text)
                    values[name] = int(num) if num.is_integer() and "." not in text else num
                except ValueError:
                    values[name] = text
        else:
            if val is None:
                values[name] = ""
            else:
                values[name] = str(val).strip()[:MAX_VALUE_CHARS]
    return values


def interaction_updated_input(tool_input: dict[str, Any], form: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Attach coerced submitted values onto tool_input for the in-process handler."""
    updated = dict(tool_input)
    updated["_submitted_values"] = normalize_form_values(form, raw)
    return updated
