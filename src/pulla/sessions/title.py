"""Turn the first exchange into a short, human title."""

from __future__ import annotations

import re

GREET = re.compile(r"^(你好|您好|嗨|哈喽|在吗|早上好|晚上好|hello|hi|hey)[。.!！？?\s]*$", re.I)
SPLIT = re.compile(r"[。！？\n]")


def suggest_title(user: str, assistant: str = "") -> str:
    text = re.sub(r"\s+", " ", (user or "").strip())
    if not text or GREET.match(text) or len(text) <= 4:
        first = ""
        for part in SPLIT.split((assistant or "").strip()):
            part = re.sub(r"[\U0001F300-\U0001FAFF😊🙂😄👍]", "", part).strip()
            part = re.sub(r"\s+", " ", part)
            if len(part) >= 4:
                first = part
                break
        if 4 <= len(first) <= 28:
            return first
        return "问候"
    if len(text) <= 24:
        return text
    cut = text[:24]
    for sep in ("，", ",", "、", " ", "：", ":"):
        at = cut.rfind(sep)
        if at >= 10:
            return cut[:at].strip()
    return cut.strip()
