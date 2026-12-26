from functools import lru_cache
from importlib.resources import files

from pulla import __version__

MIME = "text/html;profile=mcp-app"
CARDS = {
    "order-card": "工单进度与原件",
    "confirm-action": "核对外部写入",
    "template-card": "模板预演与发布",
    "admin-card": "连接器试跑与技能审核",
}


def uri(card):
    return f"ui://pulla/{card}.html"


SKILL = {"uri": "pulla://skill/SKILL.md", "name": "Pulla Skill", "mimeType": "text/markdown"}


def resources():
    return [
        {
            "uri": uri(key),
            "name": name,
            "mimeType": MIME,
            "_meta": {"ui": {"prefersBorder": False}},
        }
        for key, name in CARDS.items()
    ] + [SKILL]


@lru_cache(maxsize=5)
def resource(address):
    if address == SKILL["uri"]:
        return {"uri": address, "mimeType": SKILL["mimeType"], "text": files(__package__).joinpath("assets", "SKILL.md").read_text("utf-8")}
    for key in CARDS:
        if address == uri(key):
            return {
                "uri": address,
                "mimeType": MIME,
                "text": files(__package__)
                .joinpath("assets", key + ".html")
                .read_text("utf-8")
                .replace("__PULLA_VERSION__", __version__),
                "_meta": {
                    "ui": {
                        "prefersBorder": False,
                        "csp": {"connectDomains": [], "resourceDomains": []},
                    }
                },
            }
    raise KeyError("找不到此交互卡")
