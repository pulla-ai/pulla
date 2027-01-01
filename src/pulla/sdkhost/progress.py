"""Write a progress file before automatic compaction so the next turn can resume."""

from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone

PROGRESS_REL = Path(".pulla") / "progress.md"


def progress_path(workspace: Path) -> Path:
    path = Path(workspace).absolute() / PROGRESS_REL
    if path.resolve() != path:
        raise ValueError("进度文件不能指向链接")
    return path


def write_progress(workspace: Path, *, text: str = "", work: dict | None = None) -> Path:
    path = progress_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    parts = [
        f"# 会话进度（{stamp}）",
        "",
        "以下为压缩时的历史快照。",
        "",
    ]
    if work:
        parts.append(f"绑定工单：{work.get('kind') or ''} {work.get('order_id') or work.get('id') or ''}".strip())
        if work.get("intent"):
            parts.append(f"意图：{work['intent']}")
        parts.append("")
    body = (text or "").strip() or "（压缩前未留下详细说明，请查看工作目录和最近对话。）"
    parts.append(body)
    parts.append("")
    path.write_text("\n".join(parts), encoding="utf-8")
    return path
