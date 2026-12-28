"""Physical input contracts shared by connector trials and published work orders."""

import base64
import binascii
import json
import math
import re
from collections import Counter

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
        raise ValueError('自定义入参应为数组，例如 [{"name":"order_id","label":"业务单号","type":"string","required":true}]')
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


def slot_data(doc, slot_id, handler=None):
    """Use the most recently recorded adopted reply from one source."""
    slot = doc.get("slots", {}).get(slot_id) or {}
    ids = set(slot.get("receipt_ids", ()))
    if not ids and not handler:
        return slot.get("data") or {}
    receipts = [r for r in doc.get("receipts", {}).get(slot_id, ())
                if r["receipt_id"] in ids and (not handler or r["handler"] == handler)]
    if not receipts:
        raise ValueError(f"前序步骤「{slot_id}」没有采纳来源能力「{handler}」的回执")
    if len({r["handler"] for r in receipts}) > 1:
        raise ValueError(f"前序步骤「{slot_id}」已采纳多个能力的回执，请在 slot_data 绑定中指定 handler")
    raw = receipts[-1]["raw_body"]
    # An explicit source addresses the actual response, including arrays and scalars.
    # Older unqualified bindings use the slot's "result" wrapper for these values.
    return raw if handler or isinstance(raw, dict) else {"result": raw}


def slot_files(doc, slot_id, filename=None, handler=None, *, inline=()):
    """Match original names only. A collision suffix is never a source ID."""
    files = list((doc.get("slots", {}).get(slot_id) or {}).get("files", ()))
    if not files and inline:
        # Explicit trial samples are supplied by name, without a real upstream step.
        files = [{"filename": name, "handler": handler} for name in inline]
    if handler:
        files = [f for f in files if f.get("handler") == handler]

    def original(f):
        return f.get("original_filename", f["filename"])

    counts = Counter(original(f) for f in files)
    if filename:
        matches = [f for f in files if original(f) == filename]
        if not matches and any(f["filename"] == filename for f in files):
            raise ValueError(f"前序步骤「{slot_id}」的「{filename}」是同名文件的下载名，请指定唯一的 handler 和原始文件名")
        files = matches
    if any(counts[original(f)] > 1 for f in files):
        raise ValueError(f"前序步骤「{slot_id}」有同名原件，请确保 handler 和原始文件名能唯一确定一份文件")
    if handler and len(files) > 1:
        raise ValueError(f"前序步骤「{slot_id}」的能力「{handler}」包含多份文件，请指定 filename")
    if not files and (filename or handler):
        raise ValueError(f"前序步骤「{slot_id}」中找不到来源「{handler or '全部'}」的文件「{filename or ''}」")
    return files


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
