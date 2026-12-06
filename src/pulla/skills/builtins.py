"""Platform built-in skills (browser, files-and-code, web-research).

These are read-only baseline guidance documents shipped with Pulla. They are
progressively disclosed to chat sessions via ListSkills / ReadSkill and can be
overridden by an enterprise or personal skill or workspace draft of the same
name. Like all skills, they never close work-order slots.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pulla.skills.parse import parse_skill

BUILTIN_ROOT = Path(__file__).with_name("builtin")


@lru_cache(maxsize=1)
def load_builtin_skills() -> tuple[dict, ...]:
    if not BUILTIN_ROOT.is_dir():
        return ()
    items: list[dict] = []
    for child in sorted(BUILTIN_ROOT.iterdir(), key=lambda p: p.name):
        skill_file = child / "SKILL.md"
        if not child.is_dir() or not skill_file.is_file():
            continue
        body = skill_file.read_text(encoding="utf-8")
        parsed = parse_skill(body)
        name = parsed.get("name") or child.name
        items.append(
            {
                "name": name,
                "title": parsed.get("title") or name,
                "description": parsed.get("description") or "",
                "body": body,
                "source": "builtin",
                "enabled": True,
                "version": None,
                "readonly": True,
            }
        )
    return tuple(items)
