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
            "平台内置浏览器（真实 Chrome + Playwright）。同一账号的登录状态跨会话保留，标签页跨轮次保持。"
            "open(params.url) 复用当前标签页，params.new_tab=true 另开（最多 8 个）；返回页面观察结果。"
            "observe/read/screenshot/act 支持 tab、scope、frame；act 用观察到的 ref 或 role/name、label、selector，"
            "kind=click/double_click/right_click/hover/wheel/drag/zoom/fill/type/check/select/press/scroll/upload/wait，"
            "params.actions 可批量并在最后 observe 一次。等待可见元素、网址、文字或 load/domcontentloaded，不要用 networkidle。"
            "下载后调用 downloads({wait:true})，文件在本会话目录 download/ 下。"
            "遇到登录、验证码或需要本人确认时调用 handoff(params.reason)：右侧窗格会打开真实页面让用户操作，handoff 立即返回，不占着对话等待。observe/read/screenshot 可在人工操作时查看页面；用户说明完成或页面明确显示操作已完成后，下一次操作自动接回控制，不要求点交还。不要打断正在输入的用户，也不要循环等待。"
            "复杂操作用 BrowserExecute。不能代替工单去写回或关单，也不经 MCP 订阅。timeout_s 默认 120，最大 900。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(BROWSER_ACTIONS)},
                "timeout_s": {"type": "number", "minimum": 1, "maximum": 900},
                "params": {
                    "type": "object",
                    "description": "url, new_tab, tab, scope, frame, ref, kind, value, role/name, selector, actions[], key, wait_for, observe, reason 等。",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "BrowserExecute",
        "description": (
            "在同一个内置浏览器里运行 JavaScript（支持顶层 await，变量跨调用保留）。"
            "全局：browser、page（Playwright Page）、workspace（本会话目录）。"
            "例：var p = await browser.open('https://example.com'); await p.getByRole('link').first().click(); "
            "await browser.observe()  ← 最后一个表达式的值就是结果，顶层不要写 return。"
            "不要等待 networkidle。page.evaluate 最长 15 秒，超时关闭该标签页停止脚本。页面 fetch 必须设置 AbortSignal.timeout(5000)，跨站 no-cors 返回 opaque 不能证明服务正常。诊断网络先用 pulla-netcheck。先用 Browser(help) 看辅助方法。"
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
