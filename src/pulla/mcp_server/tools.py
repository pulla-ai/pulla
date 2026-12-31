from dataclasses import dataclass
from urllib.parse import quote

from pulla.mcp_server.catalog import TOOLS, validate
from pulla.mcp_server.management import list_skills, manage, prompt_inventory, read_skill
from pulla.mcp_server.orders import catalogue, handle_order
from pulla.templates.access import Access, Forbidden
from pulla.work.hashing import pack
from pulla.work.ledger import Ledger


@dataclass(frozen=True)
class TokenAccess(Access):
    with_admin: bool = False

    def roles(self, actor):
        return super().roles(actor) if self.with_admin else []


@dataclass
class Context:
    board: object
    token: dict
    base: str
    strict_pairing: bool = False

    def __post_init__(self):
        self.actor = self.token["actor"]
        self.work = self.board.work
        self.access = TokenAccess(
            frozenset(),
            directory=self.board.app.accounts,
            with_admin=bool(self.token["allow_admin"]),
        )
        self.roles = self.access.roles(self.actor)
        self.ledger = Ledger(self.work, self.access)

    def permits(self, role):
        if not role:
            return True
        if role == "admin":
            return any(self.permits(r) for r in ("connector_admin", "skill_admin"))
        return "super_admin" in self.roles or role in self.roles


def descriptions(ctx):
    return [t.public() for t in TOOLS.values() if ctx.permits(t.role)]


PHILOSOPHY = {
    "name": "pulla:template-philosophy",
    "title": "按事实坍缩点设计工单",
    "description": "从业务意图、必交原件、条件分支与需本人确认的外部写入起草模板。",
}


def prompts(ctx):
    return [PHILOSOPHY] + [
        {
            "name": "skill:" + n,
            "title": item.get("title") or n,
            "description": item.get("description") or "",
        }
        for n, (item, _) in prompt_inventory(ctx).items()
    ]


def prompt(ctx, name):
    if name == PHILOSOPHY["name"]:
        text = (
            "先明确业务意图，再问哪些真实原件必须交齐、哪些外部写入须本人核对。"
            "每次聚焦 1–2 个业务问题。每个节点对应可打开的原件或有回执的写入，把调研、计算与排查路径留给办理人和助手。"
            "每项 expected_files 对应一份独立原件，同一份文件的备选格式用 | 写在同一项。保存后查看 warnings。"
            "少数关键分支（如超额需额外说明）用必交说明文件拉回注意力；大量细碎分支说明抽象过碎，合并为单一决策交付物。"
            "配套技能沉淀企业管控口径、核验要点与避坑提醒，不替代交付或确认。对齐后起草、预演，由本人发布。"
        )
        return {"description": PHILOSOPHY["description"], "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    slug = name.removeprefix("skill:")
    if not name.startswith("skill:") or not slug:
        raise KeyError("找不到可见的技能")
    detail = ctx.board.app.skills.resolve_effective(ctx.actor, slug, require_enabled=True)
    return {
        "description": detail.get("description", ""),
        "messages": [
            {"role": "user", "content": {"type": "text", "text": detail["body"]}}
        ],
    }


def card_target(name, a):
    if name in ("app_order_control", "app_confirm_action"):
        return ["工单", a["order_id"]]
    if name == "app_publish_template":
        return ["工单模板", a["template_id"]]
    if a["op"] == "test":
        return ["连接器能力", a["connector_id"], a["name"]]
    return ["技能投稿", a["submission_id"]]


def call(ctx, full_name, args, meta):
    name = full_name.removeprefix("pulla_")
    tool = TOOLS.get(name)
    if not tool or full_name != "pulla_" + name or not ctx.permits(tool.role):
        raise Forbidden("没有此工具的访问权限")
    if name == "open_order" and isinstance(args, dict):
        misplaced = [k for k in ("route", "goal") if k in args]
        if misplaced:
            targets = " / ".join(f"scope.{k}" for k in misplaced)
            raise ValueError(f"{', '.join(misplaced)} 不是 open_order 顶层参数，请放入 {targets}")
    validate(args, tool.schema)
    if name.startswith("app_"):
        if name == "app_admin_action" and not ctx.permits(
            "connector_admin" if args["op"] == "test" else "skill_admin"
        ):
            raise Forbidden("没有此模块的管理权限")
    if name.startswith("app_") and ctx.strict_pairing:
        grant = ctx.board.app.accounts.card_grant(
            ctx.token["id"],
            meta.get("io.pulla/card-key"),
            pack(card_target(name, args)),
        )
        if not grant["approved_at"]:
            return {
                "needs_pairing": True,
                "web_url": ctx.base + "/me/mcp-card/" + quote(grant["id"]),
                "message": "首次使用这张卡片，请用本人的 Pulla 账号授权，然后返回卡片继续。",
            }
    if name == "whoami":
        return {
            "actor": ctx.actor,
            "roles": ctx.board.app.access.roles(ctx.actor),
            "allow_admin": bool(ctx.roles),
            "visible_templates": ctx.work.visible_template_count(ctx.actor, access=ctx.access),
        }
    if name == "list_templates":
        return catalogue(ctx, args)
    if name == "list_skills":
        return list_skills(ctx, args)
    if name == "read_skill":
        return read_skill(ctx, args)
    if name in {
        "open_order",
        "open_sub_order",
        "attach_sub_order",
        "get_order",
        "submit_step",
        "prepare_action",
        "reconcile_action",
        "search_archive",
        "search_orders",
        "app_confirm_action",
        "app_order_control",
    }:
        return handle_order(ctx, name, args)
    return manage(ctx, name, args)
