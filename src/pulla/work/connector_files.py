"""Binary originals cross connector transports as base64 and become content-addressed files."""

import base64
import hashlib
import json
import mimetypes
from pathlib import PurePosixPath, PureWindowsPath
import re
from urllib.parse import unquote, urlsplit

from pulla.work.file_contract import ANY_FILE, alternatives, describe_files, missing_files, output_filename

MAX_FILE_BYTES = 16 * 1024**2
MAX_FILES = 20
MAX_TOTAL_BYTES = 64 * 1024**2


def filename(value):
    if (not isinstance(value, str) or not value.strip() or value.strip() != value or value == "."
            or PureWindowsPath(value).drive or ".." in value or any(ch in "/\\" or ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise ValueError("原件须使用纯文件名")
    return value


def check_size(raw):
    if not 0 < len(raw) <= MAX_FILE_BYTES:
        raise ValueError("单份连接器原件必须在 1 字节至 16 MiB 之间")
    return raw


def decode(value):
    if not isinstance(value, str) or len(value) > 4 * ((MAX_FILE_BYTES + 2) // 3):
        raise ValueError("原件 base64 无效或超过 16 MiB")
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("原件 content_base64 无效") from None
    return check_size(raw)


def mime(value, name):
    value = value or mimetypes.guess_type(name)[0] or "application/octet-stream"
    if not isinstance(value, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("原件 MIME 类型无效")
    media_type = value.partition(";")[0].strip()
    if not re.fullmatch(r"[\w!#$&^.+-]+/[\w!#$&^.+-]+", media_type, flags=re.ASCII):
        raise ValueError("原件 MIME 类型无效")
    return value.strip()


def encoded_file(name, body, content_type):
    return {"filename": filename(name), "content_type": mime(content_type, name),
            "content_base64": base64.b64encode(check_size(body)).decode("ascii")}


def collect_files(data, store=None):
    """Validate before publication. Return receipt metadata and optionally persist each decoded blob."""
    items = data.get("_files", [])
    if not isinstance(items, list) or len(items) > MAX_FILES:
        raise ValueError("连接器 _files 应为最多 20 份原件的列表")
    files, seen, total = [], set(), 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("无效的连接器原件")
        name = filename(item.get("filename"))
        if name.casefold() in seen:
            raise ValueError("连接器原件文件名重复")
        seen.add(name.casefold())
        body = decode(item.get("content_base64"))
        total += len(body)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("连接器原件合计超过 64 MiB")
        files.append({"filename": name, "type": mime(item.get("content_type"), name), "size": len(body),
                      "sha256": store(body) if store else hashlib.sha256(body).hexdigest()})
    return files


def slim_receipt(data, files):
    if "_files" not in data:
        return dict(data)

    def omit_bytes(value):
        if isinstance(value, dict):
            return {k: omit_bytes(v) for k, v in value.items() if k != "content_base64"}
        if isinstance(value, list):
            return [omit_bytes(v) for v in value]
        return value

    # Scripts may also return the original HTTP response in their receipt.
    result = omit_bytes({k: v for k, v in data.items() if k != "_files"})
    return {**result, "_files": list(files)}


def json_names(expected, files, step):
    missing = missing_files(expected, files)
    names = []
    for pattern in missing:
        choices = alternatives(pattern)
        selected = next((p for p in choices if p.lower().endswith(".json")), None)
        if selected or not files:
            target = selected or choices[0]
            names.append(f"{step}.json" if target.lower() == ANY_FILE else output_filename(target, step))
    unmatched = missing_files(expected, [*files, *({"filename": n} for n in names)])
    if unmatched:
        raise ValueError("连接器缺少节点约定的原件：" + describe_files(unmatched))
    return list(dict.fromkeys(names))


def download_name(declarations, step, content_type, index=1):
    content_type = content_type.partition(";")[0].strip().lower()
    ext = mimetypes.guess_extension(content_type) or ".bin"
    choices = []
    for pattern in (part for group in declarations for part in alternatives(group)):
        if pattern.lower().endswith(".json"):
            continue
        if pattern.lower() == ANY_FILE:
            name = f"{step}{ext}"
        else:
            name = output_filename(pattern, step) if "." in pattern else pattern + ext
        choices.append(name)
    matching = [n for n in choices if mimetypes.guess_type(n)[0] == content_type]
    if matching or choices:
        return (matching or choices)[0]
    return f"file-{index}{ext}"


def resolve_download_name(header_name, declarations, step, content_type):
    if isinstance(header_name, str) and header_name.strip():
        candidate = PurePosixPath(header_name.replace("\\", "/")).name.strip()
        try:
            clean = filename(candidate)
        except ValueError:
            clean = None
        if clean:
            non_json = [p for group in declarations for p in alternatives(group) if not p.lower().endswith(".json")]
            if not non_json or any(not missing_files([p], [{"filename": clean}]) for p in non_json):
                return clean
    return download_name(declarations, step, content_type)


def mcp_result(result, declarations, step, *, allow_text):
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return result.get("structuredContent", result) if isinstance(result, dict) else result
    parts, files = [], []
    for block in result["content"]:
        if not isinstance(block, dict):
            raise ValueError("无效的 MCP 内容块")
        kind = block.get("type")
        if kind not in {"resource", "image"}:
            parts.append(block)
            continue
        res = block.get("resource") if kind == "resource" else block
        if not isinstance(res, dict):
            raise ValueError("无效的 MCP 原件")
        path = urlsplit(str(res.get("uri") or "")).path
        name = unquote(PurePosixPath(path).name) if path else ""
        content_type = mime(res.get("mimeType"), name)
        expected = missing_files(declarations, files)
        if name:
            filename(name)
        if not name or (expected and not PurePosixPath(name).suffix and name not in expected):
            name = download_name(expected, step, content_type, len(files) + 1)
        item = {"filename": name, "content_type": content_type}
        if kind == "resource" and isinstance(res.get("text"), str):
            item = encoded_file(name, res["text"].encode(), content_type)
        else:
            item["content_base64"] = res.get("data" if kind == "image" else "blob")
        files.append(item)
    if "structuredContent" in result:
        data = result["structuredContent"]
        if files and parts:
            data = {**data, "content": parts} if isinstance(data, dict) and "content" not in data else {"result": data, "content": parts}
    elif len(parts) == 1 and parts[0].get("type") == "text":
        try:
            data = json.loads(parts[0]["text"])
        except ValueError:
            if not allow_text and not files:
                raise
            data = {"text": parts[0]["text"]}
    elif parts or not files:
        if not allow_text and not files:
            raise ValueError("企业连接器能力应返回结构化 JSON 回执")
        data = {"content": parts}
    else:
        data = {}
    if not files:
        return data
    if not isinstance(data, dict):
        data = {"result": data}
    return {**data, "_files": [*data.get("_files", []), *files]}
