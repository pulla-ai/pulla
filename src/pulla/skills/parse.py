"""SKILL.md is a folder's instruction file. First version is documentation only."""

from __future__ import annotations

import re
import json

FRONT = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)


def plain_description(value, title=""):
    fallback = f"办理「{title}」同类任务时使用。" if title else "办理同类任务时使用。"
    if isinstance(value, str):
        text = " ".join(value.split())
        if not text.startswith(("{", "[", '"')):
            return text[:200]
        try:
            value = json.loads(text)
        except ValueError:
            return fallback
    if isinstance(value, dict):
        value = next((value[k] for k in ("description", "适用场景", "when_to_use", "说明") if k in value), None)
    if isinstance(value, list):
        value = next((item for item in value if isinstance(item, (dict, str)) and item), None)
    return plain_description(value, title) if isinstance(value, (dict, list, str)) else fallback


def parse_skill(text: str) -> dict:
    raw = text or ""
    title = ""
    description = ""
    name = ""
    work_kinds, source_order_id = [], ""
    body = raw
    match = FRONT.match(raw)
    if match:
        in_kinds = False
        for line in match.group(1).splitlines():
            if in_kinds and line.lstrip().startswith("- "):
                item = line.lstrip()[2:].strip().strip("\"'")
                if item:
                    work_kinds.append(item)
                continue
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key = key.strip().lower()
            value = value.strip().strip("\"'")
            in_kinds = key == "work_kinds" and not value
            if key == "work_kinds":
                try:
                    items = json.loads(value)
                    if isinstance(items, list):
                        work_kinds = [str(k) for k in items]
                except ValueError:
                    work_kinds = [k.strip() for k in value.strip("[]").split(",") if k.strip()]
            elif key == "source_order_id":
                source_order_id = value
            elif key == "name":
                name = value
            elif key in {"title", "description"}:
                if key == "title":
                    title = value
                else:
                    raw_description = line.split(":", 1)[1].strip()
                    description = raw_description if raw_description.startswith('"') else value
        body = raw[match.end():]
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    if not description:
        for line in body.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                description = stripped[:200]
                break
    description = plain_description(description, title)
    return {"name": name, "title": title, "description": description, "body": raw, "markdown": body, "work_kinds": work_kinds, "source_order_id": source_order_id}


def compose_skill(*, name: str, title: str = "", description: str = "", body: str = "") -> str:
    front = FRONT.match(body or "")
    if front:
        # Preserve version-specific frontmatter, including work_kinds and provenance.
        line = "description: " + plain_description(description, title)
        header, count = re.subn(r"(?im)^description\s*:.*$", lambda _: line, front[1])
        if not count and description:
            header += "\n" + line
        return body[:front.start(1)] + header + body[front.end(1):]
    text = (body or "").strip()
    lines = ["---", f"name: {name}"]
    if title:
        lines.append(f"title: {title}")
    if description:
        lines.append(f"description: {plain_description(description, title)}")
    lines.append("---")
    lines.append("")
    if text:
        lines.append(text)
        if not text.endswith("\n"):
            lines.append("")
    return "\n".join(lines)
