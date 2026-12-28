"""Decode original files supplied in a JSON operation or a test run."""
import base64
import binascii

FILE_LIMIT = 64 * 1024 * 1024


def uploads(files):
    result = {}
    for f in files:
        name = f["filename"]
        if (
            not name.strip()
            or name in (".", "..")
            or any(ch in name for ch in ("/", "\\", "\0"))
            or name in result
        ):
            raise ValueError("文件名必须有效且不重复")
        if ("content_text" in f) == ("content_base64" in f):
            raise ValueError("请为每个文件选择文本或 Base64 内容")
        if "content_text" in f:
            raw = f["content_text"].encode()
        else:
            try:
                raw = base64.b64decode(f["content_base64"], validate=True)
            except (ValueError, binascii.Error):
                raise ValueError("文件的 Base64 内容无效") from None
        if len(raw) > FILE_LIMIT:
            raise ValueError(f"单份文件最多 {FILE_LIMIT // (1024 * 1024)} MiB")
        result[name] = raw
    return result
