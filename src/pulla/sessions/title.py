"""Turn the first user message into a short, human title."""

from __future__ import annotations

import re


def suggest_title(user: str, assistant: str = "") -> str:
    text = re.sub(r"\s+", " ", (user or "").strip())
    if not text:
        return "新对话"
    if len(text) <= 24:
        return text
    cut = text[:24]
    for sep in ("，", ",", "、", " ", "：", ":"):
        at = cut.rfind(sep)
        if at >= 10:
            return cut[:at].strip()
    return cut.strip()
