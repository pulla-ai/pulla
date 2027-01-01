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


def adopted_replies(doc, slot_id, handler=None):
    ids = set(doc.get("slots", {}).get(slot_id, {}).get("receipt_ids", ()))
    return [r for r in doc.get("receipts", {}).get(slot_id, ())
            if r["receipt_id"] in ids and (not handler or r["handler"] == handler)]


def slot_data(doc, slot_id, handler=None, receipt_id=None):
    """A binding must identify one adopted original, independent of arrival order."""
    slot = doc.get("slots", {}).get(slot_id) or {}
    if not slot.get("receipt_ids") and not handler and not receipt_id:
        return slot.get("data") or {}
    receipts = adopted_replies(doc, slot_id, handler)
    if receipt_id is not None:
        receipts = [r for r in receipts if r["receipt_id"] == receipt_id]
    if not receipts:
        raise ValueError(f"前序步骤「{slot_id}」没有匹配的已采纳回执（handler={handler}）")
    if len(receipts) > 1:
        raise ValueError(f"前序步骤「{slot_id}」有多份已采纳回执，请用 handler 限定来源或按参数表指定 receipt_id")
    raw = receipts[0]["raw_body"]
    # An explicit source addresses the actual response, including arrays and scalars.
    # Older unqualified bindings use the slot's "result" wrapper for these values.
    return raw if handler or isinstance(raw, dict) else {"result": raw}


def slot_files(doc, slot_id, filename=None, handler=None, *, receipt_id=None, inline=()):
    """Match original names only. A collision suffix is never a source ID."""
    files = list((doc.get("slots", {}).get(slot_id) or {}).get("files", ()))
    if not files and inline:
        # Explicit trial samples are supplied by name, without a real upstream step.
        files = [{"filename": name, "handler": handler} for name in inline]
    if handler:
        files = [f for f in files if f.get("handler") == handler]

    if receipt_id is not None:
        files = [f for f in files if f.get("receipt_id") == receipt_id]
        if not files or not any(r["receipt_id"] == receipt_id for r in adopted_replies(doc, slot_id, handler)):
            raise ValueError(f"前序步骤「{slot_id}」没有匹配的已采纳文件回执")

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
    if (handler or receipt_id is not None) and len(files) > 1:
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


def source_choices(doc, spec):
    """Offer original IDs, never let a selector supply or override locked content."""
    choices = []
    for name, rule in (spec.get("input_bindings") or {}).items():
        if not isinstance(rule, dict) or rule.get("from") not in {"slot_data", "slot_files"}:
            continue
        replies = adopted_replies(doc, rule.get("slot"), rule.get("handler"))
        if rule["from"] == "slot_files":
            # Preserve explicit bulk bindings to distinct files. Disambiguate
            # duplicate originals or a binding to a single file.
            files = doc.get("slots", {}).get(rule.get("slot"), {}).get("files", ())
            matches = [f for f in files if (not rule.get("handler") or f.get("handler") == rule["handler"])
                       and (not rule.get("filename") or f.get("original_filename", f["filename"]) == rule["filename"])]
            if not rule.get("handler") and "param_schema" not in spec and len(matches) == len({
                    f.get("original_filename", f["filename"]) for f in matches}):
                continue
            ids = {f.get("receipt_id") for f in matches}
            replies = [r for r in replies if r["receipt_id"] in ids]
        if len(replies) > 1:
            choices.append({"name": f"{name}.receipt_id", "type": "string", "required": is_locked_binding(rule),
                            "label": f"{name} 来源回执（{rule['slot']}）",
                            "options": [r["receipt_id"] for r in replies]})
    return choices


def replay_proposal(spec, original):
    """Reapply only the recorded choices. Fixed fields still resolve from the order."""
    inputs = original.get("effective_inputs")
    sources = original.get("field_sources") or {}
    file_fields = {f["name"] for f in spec.get("param_schema", ()) if f["type"] == "file"}
    if inputs is None and (proposal_fields(spec) or spec.get("parameters")):
        raise ValueError("原回执未记录查询条件，无法复查")
    proposal = {}
    for name, source in sources.items():
        if source.get("receipt_id"):
            proposal[f"{name}.receipt_id"] = source["receipt_id"]
        if source.get("origin") == "proposal":
            if name in file_fields or name not in (inputs or {}):
                raise ValueError(f"原回执未保留参数 {name} 的完整内容，无法复查")
            rule = (spec.get("input_bindings") or {}).get(name, {})
            key = rule.get("key") if rule.get("from") == "proposal" else None
            proposal[key or name] = inputs[name]
    return proposal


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
