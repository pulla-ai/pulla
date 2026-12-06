"""Merge a streamed text chunk into the visible prefix without overlapping."""

from __future__ import annotations

import re

# Short "what I am about to do" lines a model sometimes writes before a tool call.
_NARRATION = re.compile(
    r"^\s*(?:"
    r"(?:I'?ll|I will|I'?m going to|I am going to|Let me|Let's|First,?|Now,?\s*I|Next,?\s*I|Okay,?|OK,?|Sure,?)\b"
    r"|(?:我先|让我|我来|我会先|我将|我现在|先来|首先，?我|好的，?我先|稍等)"
    r")",
    re.IGNORECASE,
)
_NARRATION_MAX = 160


def is_process_narration(segment: str) -> bool:
    """True for a short preamble before a tool call that narrates the next step.

    Only short segments qualify, so a real answer written before a tool call
    (for example a full draft followed by "save it") is never dropped.
    """
    text = (segment or "").strip()
    if not text:
        return True
    if len(text) > _NARRATION_MAX:
        return False
    if _NARRATION.match(text):
        return True
    # A short line with no CJK at all in a Chinese product is an internal note.
    if not re.search(r"[\u4e00-\u9fff]", text) and re.search(r"[A-Za-z]{3,}", text):
        return True
    return False


def _common_prefix_len(left: str, right: str) -> int:
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index


def _common_suffix_len(left: str, right: str) -> int:
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[-1 - index] == right[-1 - index]:
        index += 1
    return index


def _edit_distance_at_most(left: str, right: str, cap: int) -> int:
    if abs(len(left) - len(right)) > cap:
        return cap + 1
    previous = list(range(len(right) + 1))
    for i, char in enumerate(left, 1):
        current = [i] + [cap + 1] * len(right)
        start = max(1, i - cap)
        end = min(len(right), i + cap)
        for j in range(start, end + 1):
            cost = 0 if char == right[j - 1] else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
        previous = current
        if min(previous) > cap:
            return cap + 1
    return previous[len(right)]


def is_near_revision(current: str, chunk: str) -> bool:
    """True when two strings are the same reply with a small mid-string edit."""
    if not current or not chunk:
        return False
    prefix = _common_prefix_len(current, chunk)
    left = current[prefix:]
    right = chunk[prefix:]
    suffix = _common_suffix_len(left, right)
    mid_left = left[: len(left) - suffix] if suffix else left
    mid_right = right[: len(right) - suffix] if suffix else right
    shared = prefix + suffix
    mid = max(len(mid_left), len(mid_right))
    longer = max(len(current), len(chunk))
    if shared >= 4 and mid <= 4 and mid < shared and shared >= 0.55 * longer:
        return True
    shorter = min(len(current), len(chunk))
    if shorter >= 8 and abs(len(current) - len(chunk)) <= 3:
        distance = _edit_distance_at_most(current, chunk, 3)
        if distance <= 3 and distance <= max(1, longer // 8):
            return True
    return False


def merge_text_delta(current: str, chunk: str) -> str:
    """Return the visible text after one chunk arrives.

    A chunk may be a true increment, a snapshot of the text so far, a
    shorter stale snapshot, an increment that overlaps the tail, or a
    near-duplicate snapshot that differs by a character or two in the
    middle. The result is a single intended reply — never a
    concatenation of two almost-identical sentences.
    """
    if not chunk:
        return current
    if not current:
        return chunk
    if chunk == current:
        return current
    if chunk.startswith(current):
        return chunk
    if current.startswith(chunk):
        return current
    if is_near_revision(current, chunk):
        return chunk if len(chunk) >= len(current) else current
    overlap = 0
    limit = min(len(current), len(chunk))
    for size in range(limit, 0, -1):
        if current.endswith(chunk[:size]):
            overlap = size
            break
    return current + chunk[overlap:]
