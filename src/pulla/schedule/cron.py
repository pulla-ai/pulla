"""Small schedule expressions: cron, 'every 5m', or a one-shot 'at' time.

Times without a timezone are interpreted in Asia/Shanghai. This is not a
job-bench or company dispatch product — just enough to start a session.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    SHANGHAI = timezone(timedelta(hours=8))
EVERY = re.compile(r"^every\s+(\d+)\s*([mhd]|min|mins|minute|minutes|h|hour|hours|d|day|days)$", re.I)
AT = re.compile(r"^at\s+(.+)$", re.I)


@dataclass(frozen=True)
class Schedule:
    kind: str
    expression: str
    every_seconds: int | None = None
    at: datetime | None = None
    cron: tuple | None = None

    def next_after(self, after: datetime) -> datetime | None:
        after = _utc(after)
        if self.kind == "every":
            assert self.every_seconds
            # Due immediately if we have never run (caller passes last_run or created_at).
            return after + timedelta(seconds=self.every_seconds)
        if self.kind == "at":
            assert self.at
            return self.at if self.at > after else None
        assert self.cron is not None
        return _next_cron(self.cron, after)


def parse_schedule(expression: str) -> Schedule:
    text = (expression or "").strip()
    if not text:
        raise ValueError("请填写时间或周期")
    match = EVERY.match(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if amount <= 0:
            raise ValueError("周期必须大于 0")
        if unit.startswith("m") and not unit.startswith("h"):  # m, min, minutes — not month
            seconds = amount * 60
        elif unit.startswith("h"):
            seconds = amount * 3600
        else:
            seconds = amount * 86400
        if seconds > 90 * 86400:
            raise ValueError("周期太长")
        return Schedule(kind="every", expression=f"every {amount}{unit[0]}", every_seconds=seconds)
    match = AT.match(text)
    if match:
        raw = match.group(1).strip()
        at = _parse_when(raw)
        return Schedule(kind="at", expression=f"at {at.isoformat()}", at=at)
    parts = text.split()
    if len(parts) == 5:
        cron = tuple(_parse_field(part, lo, hi) for part, (lo, hi) in zip(parts, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))))
        return Schedule(kind="cron", expression=text, cron=cron)
    example = (datetime.now(SHANGHAI) + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    raise ValueError(f"时间表达式可以是 cron（五段）、every 5m / every 1h / every 1d，或 at {example}")


def _parse_when(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("无法解析这个时间") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(UTC)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI).astimezone(UTC)
    return value.astimezone(UTC)


def _parse_field(text: str, lo: int, hi: int) -> frozenset[int]:
    values: set[int] = set()
    for chunk in text.split(","):
        chunk = chunk.strip()
        step = 1
        try:
            if "/" in chunk:
                chunk, step_s = chunk.split("/", 1)
                step = int(step_s)
            if chunk in {"*", "?"}:
                start, end = lo, hi
            elif "-" in chunk:
                a, b = chunk.split("-", 1)
                start, end = int(a), int(b)
            else:
                start = end = int(chunk)
        except ValueError as exc:
            raise ValueError(f"cron 字段「{text}」格式不正确，应为数字、范围（a-b）或步长（*/n）") from exc
        if step <= 0:
            raise ValueError("cron 步长必须大于 0")
        if start < lo or end > hi:
            raise ValueError(f"cron 字段数值超出范围（应在 {lo}–{hi} 之间）")
        if start > end:
            raise ValueError("cron 字段范围反了")
        for value in range(start, end + 1, step):
            if lo <= value <= hi:
                values.add(7 if (hi == 7 and value == 0) else value)
            elif hi == 7 and value == 0:
                values.add(7)
    if not values:
        raise ValueError("cron 字段是空的")
    return frozenset(values)


def _next_cron(fields, after: datetime) -> datetime | None:
    minute, hour, day, month, weekday = fields
    cursor = _utc(after).astimezone(SHANGHAI).replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = cursor + timedelta(days=400)
    while cursor <= limit:
        wd = cursor.isoweekday()  # 1-7, Monday-Sunday; cron often 0-7 Sunday
        cron_wd = 7 if cursor.weekday() == 6 else cursor.weekday() + 1
        # Accept both 0/7 Sunday and 1-7 Monday-Sunday if 7 is Sunday in our set.
        sunday = cursor.weekday() == 6
        ok_week = cursor.weekday() + 1 in weekday or (sunday and (0 in weekday or 7 in weekday))
        # We stored Sunday as 7 (and dropped 0 by converting). Also allow weekday 1-7 mon-sun?
        # Standard cron: 0 or 7 Sunday, 1 Monday ... 6 Saturday.
        cron_w = 0 if sunday else cursor.weekday() + 1  # 0 Sun, 1 Mon ... 6 Sat
        ok_week = cron_w in weekday or (sunday and 7 in weekday)
        if (
            cursor.minute in minute
            and cursor.hour in hour
            and cursor.day in day
            and cursor.month in month
            and ok_week
        ):
            return cursor.astimezone(UTC)
        cursor += timedelta(minutes=1)
    return None
