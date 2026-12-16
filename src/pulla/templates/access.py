"""Account capabilities for enterprise management modules."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Iterable


class Forbidden(PermissionError):
    def __init__(self, message: str = "只有管理员可以执行此操作"):
        super().__init__(message)


@dataclass(frozen=True)
class Access:
    admins: frozenset[str]
    extra: Callable[[], Iterable[str]] | None = field(default=None, compare=False, hash=False)

    designers: frozenset[str] = frozenset()
    designer_override: Callable[[str], bool | None] | None = field(default=None, compare=False, hash=False)

    directory: object | None = field(default=None, compare=False, hash=False)

    def roles(self, actor):
        if not actor:
            return []
        if self.directory:
            return self.directory.roles_for(actor)
        result = []
        if actor in self.admins or (self.extra and actor in self.extra()):
            result.append("super_admin")
        override = self.designer_override(actor) if self.designer_override else None
        if override or (override is None and actor in self.designers):
            result.append("template_admin")
        return result

    def permits(self, actor, role):
        roles = self.roles(actor)
        return "super_admin" in roles or role in roles

    def require(self, actor, role):
        if not self.permits(actor, role):
            raise Forbidden("没有此模块的管理权限")
        return actor

    def is_super_admin(self, actor):
        return self.permits(actor, "super_admin")

    def require_super_admin(self, actor):
        return self.require(actor, "super_admin")

    def can_manage_templates(self, actor):
        return self.permits(actor, "template_admin")

    def require_template_admin(self, actor):
        return self.require(actor, "template_admin")

    def can_manage_connectors(self, actor):
        return self.permits(actor, "connector_admin")

    def require_connector_admin(self, actor):
        return self.require(actor, "connector_admin")

    def can_manage_skills(self, actor):
        return self.permits(actor, "skill_admin")

    def require_skill_admin(self, actor):
        return self.require(actor, "skill_admin")

    def can_manage_mcp(self, actor):
        return self.permits(actor, "mcp_admin")

    def require_mcp_admin(self, actor):
        return self.require(actor, "mcp_admin")

    is_admin = is_super_admin
    require_admin = require_super_admin
    can_design_templates = can_manage_templates
    require_designer = require_template_admin

    def template_scope(self, actor, kinds):
        """Batch lookup for catalogues only. Writes and original reads still authorize live."""
        keys = tuple(kinds)
        if not self.directory:
            return {k: {} for k in keys}
        if not hasattr(self.directory, "template_rules"):
            return {k: self.directory.template_policy(k) for k in keys if self.can_access_template(actor, k)}
        rules = self.directory.template_rules(actor, keys)
        manage = actor is None or self.can_manage_templates(actor)
        return {k: rules.get(k, {}) for k in keys if manage or k not in rules or rules[k]["included"]}

    def can_access_template(self, actor, kind):
        return self.directory is None or self.directory.includes(actor, kind) or self.can_manage_templates(actor)

    def require_template_use(self, actor, kind):
        if not self.can_access_template(actor, kind):
            raise Forbidden("你没有该工单模板的使用权限")

    def capabilities(self, actor):
        roles = self.roles(actor)
        superuser = "super_admin" in roles
        return {"roles": roles, "is_super_admin": superuser, "is_admin": superuser,
                "can_design_templates": superuser or "template_admin" in roles,
                **{"can_manage_" + module: superuser or role in roles for module, role in
                   (("templates","template_admin"), ("connectors","connector_admin"), ("skills","skill_admin"), ("mcp","mcp_admin"))}}


def load_access(*, admins=None, environ=None) -> Access:
    """Build access from an explicit list or the PULLA_ADMINS environment variable.

    The environment is read as already-set process variables. This function
    never opens or sources a .env file.
    """
    env = environ if environ is not None else os.environ
    if admins is not None:
        names = admins
    else:
        raw = env.get("PULLA_ADMINS") or ""
        names = [item.strip() for item in raw.split(",")]
    return Access(admins=frozenset(name for name in names if name),
                  designers=frozenset(n.strip() for n in env.get("PULLA_DESIGNERS", "").split(",") if n.strip()))
