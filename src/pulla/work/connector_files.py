"""Binary originals cross connector transports as base64 and become content-addressed files."""

import base64
import hashlib
import mimetypes
from pathlib import PurePosixPath, PureWindowsPath
import re
from urllib.parse import unquote, urlsplit

from pulla.work.file_contract import ANY_FILE, alternatives, missing_files, output_filename

MAX_FILE_BYTES = 16 * 1024**2
MAX_FILES = 20
MAX_TOTAL_BYTES = 64 * 1024**2


def mcp_error(raw):
    return isinstance(raw, dict) and (raw.get("isError") is True
                                     or (raw.get("jsonrpc") == "2.0" and "error" in raw))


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


def download_name(declarations, step, content_type, index=1):
    """One payload has one name. A declaration cannot change its format."""
    mime_type = content_type.partition(";")[0].strip().lower()
    ext = ".json" if mime_type.endswith("+json") else mimetypes.guess_extension(mime_type) or ".bin"
    for group in declarations:
        for pattern in alternatives(group):
            if pattern.lower() == ANY_FILE:
                continue
            candidate = output_filename(pattern, step) if "." in pattern else pattern + ext
            if mimetypes.guess_type(candidate)[0] == mime_type:
                return candidate
    return f"{step}{ext}" if index == 1 else f"{step}-{index}{ext}"


def resolve_download_name(header_name, declarations, step, content_type):
    if isinstance(header_name, str) and header_name.strip():
        try:
            return filename(PurePosixPath(header_name.replace("\\", "/")).name.strip())
        except ValueError:
            pass
    return download_name(declarations, step, content_type)


def mcp_files(result, declarations, step):
    """Extract additional downloadable resources without rewriting the MCP response."""
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return []
    files = []
    for block in result["content"]:
        if not isinstance(block, dict):
            raise ValueError("无效的 MCP 内容块")
        kind = block.get("type")
        if kind not in {"resource", "image"}:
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
        if not name:
            name = download_name(expected, step, content_type, len(files) + 1)
        item = {"filename": name, "content_type": content_type}
        if kind == "resource" and isinstance(res.get("text"), str):
            item = encoded_file(name, res["text"].encode(), content_type)
        else:
            item["content_base64"] = res.get("data" if kind == "image" else "blob")
        files.append(item)
    return files
