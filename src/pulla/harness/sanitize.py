"""Sanitize tool results and persisted event payloads (strip NUL bytes & huge inline base64 images)."""

from __future__ import annotations

from typing import Any

_NUL_ESCAPE = r"\u0000"


def _decoded_base64_size(data: str) -> int:
    if not data:
        return 0
    padding = int(data.endswith("=")) + int(data.endswith("=="))
    return max(0, (len(data) * 3) // 4 - padding)


def sanitize_json_nul(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", _NUL_ESCAPE)
    if isinstance(value, list):
        return [sanitize_json_nul(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_json_nul(item) for item in value]
    if isinstance(value, dict):
        return {
            (sanitize_json_nul(key) if isinstance(key, str) else key): sanitize_json_nul(item)
            for key, item in value.items()
        }
    return value


def _sanitize_image_block(block: dict[str, Any]) -> dict[str, Any]:
    source = block.get("source")
    source_dict = source if isinstance(source, dict) else {}
    encoded_data = block.get("data")
    if not isinstance(encoded_data, str):
        encoded_data = source_dict.get("data")

    media_type = (
        block.get("mimeType")
        or block.get("mime_type")
        or block.get("media_type")
        or source_dict.get("media_type")
        or source_dict.get("mimeType")
    )
    sanitized: dict[str, Any] = {"type": "image", "data_omitted": True}
    if isinstance(media_type, str) and media_type:
        sanitized["mime_type"] = media_type
    if isinstance(encoded_data, str):
        sanitized["size_bytes"] = _decoded_base64_size(encoded_data)
    else:
        size_bytes = block.get("size_bytes")
        if isinstance(size_bytes, int) and size_bytes >= 0:
            sanitized["size_bytes"] = size_bytes
    annotations = block.get("annotations")
    if isinstance(annotations, dict):
        sanitized["annotations"] = dict(annotations)
    return sanitized


def _sanitize_images(value: Any) -> Any:
    if isinstance(value, list):
        return [_sanitize_images(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_images(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") == "image":
            return _sanitize_image_block(value)
        return {key: _sanitize_images(item) for key, item in value.items()}
    return value


def sanitize_tool_result(value: Any) -> Any:
    """Remove NUL bytes and inline base64 image payloads from persisted tool output."""
    return _sanitize_images(sanitize_json_nul(value))
