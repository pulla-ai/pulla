"""Built-in tools as the person sees them — Chinese names, no raw CLI jargon."""

from __future__ import annotations

# id is the short tool name the runtime uses. aliases cover MCP-prefixed forms.
CATALOG = [
    {"id": "Read", "group": "文件", "title": "阅读文件", "blurb": "查看这场对话工作目录里的文件内容。", "default": "allow"},
    {"id": "Write", "group": "文件", "title": "写入文件", "blurb": "在工作目录里新建或覆盖一个文件。", "default": "allow"},
    {"id": "Edit", "group": "文件", "title": "修改文件", "blurb": "改工作目录里已有文件的一小段内容。", "default": "allow"},
    {"id": "Glob", "group": "文件", "title": "按名称查找文件", "blurb": "按文件名或后缀找出工作目录里的文件。", "default": "allow"},
    {"id": "Grep", "group": "文件", "title": "搜索内容", "blurb": "在工作目录的文件里搜索一段文字。", "default": "allow"},
    {"id": "LS", "group": "文件", "title": "列出文件", "blurb": "浏览工作目录里有哪些文件和文件夹。", "default": "allow", "aliases": ["ListWorkspace"]},
    {"id": "RequestFileAccess", "group": "文件", "title": "申请会话外文件访问", "blurb": "访问当前会话目录之外的个人文件前，申请指定文件或目录的读取、修改权限；可仅本轮或本会话允许。", "default": "confirm", "sensitive": True},
    {"id": "InspectGrantedFiles", "group": "文件", "title": "浏览已授权文件", "blurb": "在你已批准的范围内翻看目录或读取文本。", "default": "allow"},
    {"id": "CopyGrantedFile", "group": "文件", "title": "导入已授权文件", "blurb": "把你已批准的文件复制到当前会话的 imports/ 目录（不改原件）。", "default": "allow"},
    {"id": "RequestUserInteraction", "group": "交互", "title": "弹出结构化表单卡片", "blurb": "在需要收集多字段参数或确认清单时弹出交互表单，等待你填写提交。", "default": "allow"},
    {"id": "Bash", "group": "命令", "title": "运行命令", "blurb": "在工作目录里执行命令。涉及系统操作时默认每次都要你确认。", "default": "confirm", "sensitive": True},
    {"id": "BashOutput", "group": "命令", "title": "查看命令输出", "blurb": "查看一条正在运行或刚结束的命令输出。", "default": "confirm", "sensitive": True},
    {"id": "KillShell", "group": "命令", "title": "停止命令", "blurb": "中止一条正在运行的命令。", "default": "confirm", "sensitive": True},
    {"id": "Agent", "group": "任务", "title": "子任务与并行调研", "blurb": "拆分并行的子任务或后台任务来加快复杂工作。", "default": "allow", "aliases": ["Task"]},
    {"id": "ListSkills", "group": "技能", "title": "查看可用技能", "blurb": "列出这场对话里可以用的技能。", "default": "allow"},
    {"id": "ReadSkill", "group": "技能", "title": "阅读技能说明", "blurb": "打开一份技能的说明，按说明做事。", "default": "allow"},
    {"id": "CheckoutPersonalSkill", "group": "技能", "title": "读取技能草稿", "blurb": "读取已有技能内容以便在个人技能池里修改。", "default": "allow"},
    {"id": "SavePersonalSkill", "group": "技能", "title": "保存个人技能", "blurb": "把整理好的做法保存到当前账号的个人技能池（不会改动企业池）。", "default": "allow"},
    {"id": "Browser", "group": "浏览器", "title": "使用浏览器", "blurb": "打开网页查看或操作（浏览器运行时就绪后可用），不用逐次确认。", "default": "allow", "aliases": ["BrowserExecute"]},
    {"id": "SearchWeb", "group": "联网", "title": "联网搜索", "blurb": "搜索公开网页，返回标题、网址和摘要。", "default": "allow"},
    {"id": "FetchWeb", "group": "联网", "title": "读取网页", "blurb": "读取一个公开网址的正文，不带登录态，不能访问内网。", "default": "allow"},
]

ALLOWED = {"allow", "confirm", "deny"}


def public_catalog(policies: dict | None = None) -> list[dict]:
    policies = policies or {}
    out = []
    for item in CATALOG:
        entry = dict(item)
        names = [item["id"], *(item.get("aliases") or [])]
        policy = "allow"
        for name in names:
            if name in policies:
                policy = policies[name]
                break
        else:
            policy = item["default"]
        entry["policy"] = policy
        entry.pop("aliases", None)
        out.append(entry)
    return out


def short_name(name: str) -> str:
    text = name or ""
    if text.startswith("mcp__"):
        text = text.split("__")[-1]
    return text


def policy_for(name: str, policies: dict | None) -> str | None:
    if not policies:
        return None
    short = short_name(name)
    if name in policies:
        return policies[name]
    if short in policies:
        return policies[short]
    for item in CATALOG:
        names = {item["id"], *(item.get("aliases") or [])}
        if short in names or name in names:
            for alias in names:
                if alias in policies:
                    return policies[alias]
    return None


def tool_title(name: str) -> str:
    short = short_name(name)
    for item in CATALOG:
        names = {item["id"], *(item.get("aliases") or [])}
        if short in names or name in names:
            return item["title"]
    return short or name


def command_pattern(name: str, arguments: dict | None) -> str:
    import re
    import shlex

    args = arguments or {}
    command = args.get("command") or args.get("cmd") or args.get("script") or ""
    if isinstance(command, str) and command.strip():
        first = re.split(r"\s*(?:&&|\|\||;|\n|\|)\s*", command.strip(), maxsplit=1)[0].strip()
        try:
            tokens = shlex.split(first, posix=True)
        except ValueError:
            tokens = first.split()
        idx = 0
        # Skip leading environment assignments (e.g. `PYTHONPATH=. python3 ...`)
        # so session/account command allowances match the actual executable.
        while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]):
            idx += 1
        token = tokens[idx] if idx < len(tokens) else (tokens[0] if tokens else "")
        if token:
            return token.rsplit("/", 1)[-1]
    path = args.get("path") or args.get("file_path") or args.get("filePath") or ""
    if isinstance(path, str) and path.strip():
        return short_name(name) + ":" + path.strip()
    return short_name(name)
