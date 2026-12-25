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
        "压缩后请先阅读本文件，再继续未完成的事项。如果本会话绑定了工单，先调用 ReadWork。",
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


def after_compact_hint(workspace: Path, *, has_work: bool) -> str:
    path = progress_path(workspace)
    hint = f"上下文刚刚压缩，请先阅读 {PROGRESS_REL.as_posix()}。"
    if has_work:
        hint += " 本会话已绑定工单，继续前先调 ReadWork 对齐当前修订与待办。"
    if path.is_file():
        try:
            excerpt = path.read_text(encoding="utf-8")[:2000]
        except OSError:
            excerpt = ""
        if excerpt:
            hint += "\n\n" + excerpt
    return hint
