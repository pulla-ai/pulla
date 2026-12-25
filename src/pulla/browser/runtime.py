"""Built-in browser runtime boundary.

The tool names and actions match the browser tool interface (Browser,
BrowserExecute). The live implementation is ``pulla.browser.local.LocalBrowser``
(node worker + desktop Chrome over CDP, one profile per account); hosts
without node / Chrome / playwright-core get ``UnavailableBrowser``.
The browser is a platform capability, not an MCP subscription.
"""

from __future__ import annotations

from typing import Any, Protocol

BROWSER_ACTIONS = (
    "open",
    "status",
    "observe",
    "read",
    "act",
    "screenshot",
    "tabs",
    "select",
    "close_tab",
    "downloads",
    "network",
    "console",
    "response",
    "dialog",
    "upload",
    "wait",
    "drag",
    "zoom",
    "pip",
    "handoff",
    "help",
)

BROWSER_TOOLS = (
    {
        "name": "Browser",
        "description": (
            "内置 Chrome 浏览器（账号登录态与标签页跨轮保留，最多 8 个标签页）。"
            "open(params.url) 默认复用当前页（new_tab=true 另开）并返回观察结果；"
            "act 支持按 ref/role+name/label/selector 批量传 params.actions 并在末尾 observe 一次，等待元素/网址/load（勿等 networkidle）。"
            "下载后调 downloads({wait:true})（落在 download/）；遇登录/验证码/人工确认调 handoff(params.reason) 后停手等待。"
            "不能代替工单写回或关单。细节查 Browser(help) 或 browser 技能；timeout_s 默认 120（上限 900）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(BROWSER_ACTIONS)},
                "timeout_s": {"type": "number", "minimum": 1, "maximum": 900},
                "params": {
                    "type": "object",
                    "description": "按 action 传 url, new_tab, tab, scope, frame, ref, kind, value, role/name（默认精确，明确传 exact=false 可模糊查找）, selector, actions[], key, wait_for, observe, reason 等。",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "BrowserExecute",
        "description": (
            "在内置浏览器执行 JS（顶层 await，var 变量跨调用保留；最后一个表达式即返回值，勿写顶层 return）。"
            "全局：browser、page（Playwright Page）、workspace（本会话目录）。"
            "勿等 networkidle；page.evaluate 上限 15 秒；页面 fetch 须带 AbortSignal.timeout(5000)。辅助方法先查 Browser(help)。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "timeout_s": {"type": "number", "minimum": 1, "maximum": 900},
            },
            "required": ["code"],
        },
    },
)


class BrowserNotReady(RuntimeError):
    def __init__(self, message: str = "内置浏览器暂时不可用，不能打开网页或执行页面脚本。"):
        super().__init__(message)


class BrowserRuntime(Protocol):
    def available(self) -> bool: ...
    def status(self, actor: str | None = None) -> dict: ...
    def call(self, name: str, arguments: dict | None = None) -> Any: ...


def bind_browser(browser, *, actor: str, workspace):
    """The runtime as one conversation sees it. Runtimes that keep per-account
    state (LocalBrowser) expose ``for_session``; others are used as-is."""
    bind = getattr(browser, "for_session", None)
    return bind(actor=actor, workspace=workspace) if callable(bind) else browser


class UnavailableBrowser:
    """Fallback runtime: the contract is present, the host lacks node/Chrome."""

    missing: list = []

    def available(self) -> bool:
        return False

    def status(self, actor: str | None = None) -> dict:
        return {
            "available": False,
            "tools": [item["name"] for item in BROWSER_TOOLS],
            "actions": list(BROWSER_ACTIONS),
            "reason": "浏览器暂时不可用。" + ("缺少 " + "、".join(self.missing) + "。" if self.missing else ""),
            "runtime": "unavailable",
        }

    def call(self, name: str, arguments: dict | None = None) -> dict:
        raise BrowserNotReady()


class FakeBrowser:
    """Injectable runtime for tests."""

    def __init__(self, *, calls=None):
        self.calls = list(calls or [])
        self.pages: list[str] = []

    def available(self) -> bool:
        return True

    def status(self, actor: str | None = None) -> dict:
        return {"available": True, "tools": ["Browser", "BrowserExecute"], "pages": list(self.pages)}

    def call(self, name: str, arguments: dict | None = None) -> dict:
        arguments = dict(arguments or {})
        self.calls.append((name, arguments))
        if name == "Browser" and arguments.get("action") == "open":
            url = (arguments.get("params") or {}).get("url") or ""
            if url:
                self.pages.append(url)
            return {"ok": True, "url": url, "pages": list(self.pages)}
        if name == "Browser" and arguments.get("action") == "status":
            return self.status()
        if name == "BrowserExecute":
            return {"ok": True, "executed": True}
        return {"ok": True, "name": name, "arguments": arguments}
