"""Physical input contracts shared by connector trials and published work orders."""

import base64
import binascii
import json
import math
import re

NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
TYPES = {"string": "文本", "number": "数字", "integer": "整数", "boolean": "布尔值", "json": "JSON 对象或数组", "file": "文件"}


def coerce(field, value):
    kind = field["type"]
    try:
        if kind == "string" and isinstance(value, str):
            return value
        if kind in {"number", "integer"} and isinstance(value, (str, int, float)) and not isinstance(value, bool):
            number = json.loads(value.strip()) if isinstance(value, str) else value
            if isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number):
                if kind == "number":
                    return number
                if isinstance(number, int) or number.is_integer():
                    return int(number)
        if kind == "boolean":
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                return value.strip().lower() == "true"
        if kind == "json":
            obj = json.loads(value) if isinstance(value, str) else value
            if isinstance(obj, (list, dict)):
                json.dumps(obj, allow_nan=False)
                return obj
        if kind == "file" and isinstance(value, dict):
            name, content, encoding = value.get("filename"), value.get("content"), value.get("encoding", "utf-8")
            if isinstance(name, str) and name.strip() and isinstance(content, str) and encoding in {"utf-8", "base64"}:
                if encoding == "base64":
                    base64.b64decode(content, validate=True)
                return {"filename": name, "encoding": encoding, "content": content}
    except (ValueError, TypeError, OverflowError, binascii.Error):
        pass
    raise ValueError(f"请按{TYPES[kind]}提供「{field['label']}」（{field['name']}）")


def schema(fields):
    if not isinstance(fields, list):
        raise ValueError("自定义入参应为数组")
    result, names = [], set()
    for item in fields:
        if not isinstance(item, dict):
            raise ValueError("请输入参数名与物理类型")
        name = item.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name == "request" or name in names:
            raise ValueError(f"参数名无效、重复或已保留：{name}")
        kind = item.get("type")
        if kind not in TYPES or not isinstance(item.get("required", False), bool):
            raise ValueError(f"请检查 {name} 的类型与必填标记")
        field = dict(name=name, label=str(item.get("label") or name), description=str(item.get("description") or ""),
                     type=kind, required=item.get("required", False))
        if item.get("unit"):
            field["unit"] = str(item["unit"])
        if isinstance(item.get("options"), list) and item["options"]:
            field["options"] = [str(opt) for opt in item["options"] if opt is not None]
        if item.get("default") is not None:
            field["default"] = coerce(field, item["default"])
        result.append(field)
        names.add(name)
    return result


def normalize(fields, values, *, defaulted: set[str] | None = None):
    result, missing = {}, []
    for field in fields:
        name = field["name"]
        value = values.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            value = None if field["required"] else field.get("default")
            if value is not None and defaulted is not None:
                defaulted.add(name)
        if value is None:
            if field["required"]:
                missing.append(f"{field['label']}（{name}，{TYPES[field['type']]}）")
        else:
            result[name] = coerce(field, value)
    if missing:
        raise ValueError("还缺必填参数：" + "、".join(missing))
    return result


def is_locked_binding(rule: dict | None) -> bool:
    if not isinstance(rule, dict):
        return False
    src = rule.get("from", "proposal")
    if src == "proposal":
        return False
    if src == "const":
        return True
    if src == "scope":
        return bool(rule.get("locked"))
    if src in {"slot_data", "slot_files"}:
        return rule.get("locked") is not False
    return True


def proposal_fields(spec):
    bindings = spec.get("input_bindings") or {}
    out = []
    for field in spec.get("param_schema", []):
        rule = bindings.get(field["name"])
        src = rule.get("from", "proposal") if isinstance(rule, dict) else "proposal"
        if src == "proposal":
            out.append({k: v for k, v in field.items() if k != "default" or not field["required"]})
        elif src == "scope" and not is_locked_binding(rule):
            item = {k: v for k, v in field.items() if k != "default"}
            if "default" in field:
                item["default"] = field["default"]
            item["required"] = False
            item["default_from_scope"] = str(rule.get("key") or field["name"])
            out.append(item)
        elif src in {"slot_data", "slot_files"} and not is_locked_binding(rule):
            item = {k: v for k, v in field.items() if k != "default"}
            if "default" in field:
                item["default"] = field["default"]
            item["required"] = False
            out.append(item)
    return out
