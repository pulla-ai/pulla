"""Objective file declarations; content and format choices belong to the author."""
from pathlib import PurePosixPath


def valid_declaration(value):
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not value or value in {"*", "*.*", ".*", ".", ".."} or any(c in value for c in "/\\"):
        return False
    suffix = value[2:] if value.startswith("*.") else value[1:] if value.startswith(".") else value
    return bool(suffix.strip(".")) and not any(c in suffix for c in "*?[]")


def require_files(values, label):
    if not isinstance(values, (list, tuple)) or not values or not all(valid_declaration(v) for v in values):
        raise ValueError(f"节点「{label}」必须指定至少一个合法文件名或文件格式后缀，如 report、report.json 或 *.md")
    return tuple(v.strip() for v in values)


def missing_files(expected, files):
    names = [PurePosixPath(str(f.get("filename") or "")).name.lower() for f in files]
    missing = []
    for pattern in expected:
        pat = pattern.strip().lower()
        if pat.startswith("*.") or pat.startswith("."):
            suffix = pat[1:] if pat.startswith("*") else pat
            match = any(name.endswith(suffix) for name in names)
        elif PurePosixPath(pat).suffix:
            match = pat in names
        else:
            match = any(name == pat or PurePosixPath(name).stem == pat for name in names)
        if not match:
            missing.append(pattern)
    return missing


def output_filename(pattern, slot):
    if pattern.startswith("*."):
        return slot + pattern[1:]
    if pattern.startswith("."):
        return slot + pattern
    return pattern if PurePosixPath(pattern).suffix else pattern + ".json"


def require_capture_data(value):
    """Ignore only transport envelopes and structurally empty containers."""
    def present(item):
        if isinstance(item, dict):
            if {"ok", "status", "data", "text"} <= item.keys() and isinstance(item["status"], int):
                if not 200 <= item["status"] < 300:
                    raise ValueError(f"外部接口返回 HTTP {item['status']}，请检查单号或入参映射")
                if item["data"] is not None:
                    return present(item["data"])
                return present(item["text"]) and str(item["text"]).strip() != "null"
            if "data" in item and set(item) <= {"data", "ok", "status", "http_status", "total", "code", "message"}:
                return present(item["data"])
            return any(present(v) for k, v in item.items() if k != "http_status")
        if isinstance(item, list):
            return any(present(v) for v in item)
        return item is not None and (not isinstance(item, str) or bool(item.strip()))

    if not present(value):
        raise ValueError("外部接口返回空数据，请检查单号或入参映射")
