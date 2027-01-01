"""Conversation runtime interface shared by ordinary chat and the template assistant.

This module does not import the Claude Agent SDK. Concrete hosts live in
`pulla.sdkhost`; production execution always uses DockerRuntime.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol


@dataclass(frozen=True, slots=True)
class ModelCredential:
    """In-memory model access. The secret is never included in repr()."""

    api_key: str = field(repr=False, default="")
    base_url: str = "https://api.anthropic.com"
    model: str = "claude-sonnet-4-20250514"
    auth: str = "api_key"  # "api_key" or "auth_token"

    effort: str = ""  # Empty delegates the choice to the model.

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def __repr__(self) -> str:
        return (
            f"ModelCredential(configured={self.configured}, model={self.model!r}, "
            f"base_url={self.base_url!r}, auth={self.auth!r})"
        )


@dataclass
class InProcessTool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], Any] = field(repr=False)
    auto_allow: bool = False
    readonly: bool = False


class TurnInputClosed(RuntimeError):
    """The turn definitively rejected a follow-up before queuing or sending it."""


@dataclass
class TurnRequest:
    """One user turn, regardless of which runtime executes it."""

    session_id: str
    actor: str
    text: str
    workspace: Path
    profile: str  # "chat" | "template"
    system_prompt: str
    history: list[dict] = field(default_factory=list)
    tools: list[InProcessTool] = field(default_factory=list)
    allow_bash: bool = False
    allow_fs: bool = False
    credential: ModelCredential | None = None
    permission_level: str = "default"
    current_permission: Callable[[], str] | None = field(default=None, repr=False)
    sdk_session_id: str | None = None
    data_root: Path | None = None
    secrets_root: Path | None = None
    config_root: Path | None = None
    refresh_work: Callable[[], dict] | None = field(default=None, repr=False)
    work: dict | None = None
    notice: str = ""
    preview: bool = False
    tool_policy: dict | None = None
    command_allows: list | None = None
    non_interactive: bool = False
    session_allows: set[str] = field(default_factory=set)
    remember_allow: Callable[[str], None] | None = field(default=None, repr=False)
    file_access: Any = field(default=None, repr=False)
    file_context: Callable[[], str] | None = field(default=None, repr=False)
    turn_id: str = ""
    compact_before: bool = False
    # Optional deadline for bounded operations such as explicit compaction.
    max_seconds: float | None = None
    # The SDK owns normal continuation. Read the saved dialogue only on a fresh start.
    load_history: Callable[[], list[dict]] | None = field(default=None, repr=False)


@dataclass
class TurnEvent:
    type: str
    data: dict = field(default_factory=dict)

    def public(self) -> dict:
        from pulla.harness.sanitize import sanitize_json_nul, sanitize_tool_result

        payload = dict(self.data)
        # Defense in depth: never put credential material on the event bus.
        for key in ("api_key", "auth_token", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "PULLA_API_KEY"):
            payload.pop(key, None)
        payload = sanitize_json_nul(payload)
        if self.type in {"tool", "tool_result"} and isinstance(payload.get("output"), list):
            payload["output"] = sanitize_tool_result(payload["output"])
        return {"type": self.type, "data": payload}


CONFIRMATION_WAIT_SECONDS = 20 * 60


class PermissionDecision:
    ALLOW = "allow"
    ALLOW_SESSION = "allow_session"
    ALLOW_ALWAYS = "allow_always"
    DENY = "deny"


@dataclass(frozen=True)
class PermissionRefusal:
    instruction: str


class PermissionRequired(Exception):
    def __init__(self, request_id: str, tool: str, arguments: dict, reason: str = ""):
        self.request_id = request_id
        self.tool = tool
        self.arguments = arguments
        self.reason = reason
        super().__init__(reason or tool)


@dataclass(frozen=True)
class WorkQuestionClosed:
    """UI invalidation, never an answer or an authorization."""
    message: str
    revision: int
    step: str


class TurnController:
    """Bridge between a runtime and the session/turn service."""

    def __init__(
        self,
        *,
        emit: Callable[[TurnEvent], None],
        decide: Callable[[str, str, dict], str | PermissionRefusal] | None = None,
        ask: Callable[[str, list[dict], dict], dict | WorkQuestionClosed | None] | None = None,
        interact: Callable[[str, dict, dict], dict | WorkQuestionClosed | None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ):
        self._emit = emit
        self._decide = decide
        self._ask = ask
        self._interact = interact
        self._should_stop = should_stop or (lambda: False)

    def emit(self, type: str, **data) -> None:
        self._emit(TurnEvent(type=type, data=data))

    def stopped(self) -> bool:
        return bool(self._should_stop())

    def decide(self, request_id: str, tool: str, arguments: dict) -> str | PermissionRefusal:
        if self._decide is None:
            return PermissionDecision.DENY
        return self._decide(request_id, tool, arguments)

    def ask_question(self, request_id: str, questions: list[dict], arguments: dict) -> dict | WorkQuestionClosed | None:
        if self._ask is None:
            return None
        return self._ask(request_id, questions, arguments)

    def ask_form(self, request_id: str, form: dict, arguments: dict) -> dict | WorkQuestionClosed | None:
        if self._interact is None:
            return None
        return self._interact(request_id, form, arguments)


class ConversationRuntime(Protocol):
    name: str

    def run(self, request: TurnRequest, controller: TurnController) -> dict:
        """Execute one turn and return a summary {text, tool_trace, ...}."""

    def interrupt(self, session_id: str) -> None:
        ...


def history_prelude(history: list[dict]) -> str:
    """Replay dialogue since the last clear/compact when starting a clean SDK session."""
    lines: list[str] = []
    for item in history:
        if item.get("role") not in {"user", "assistant"}:
            continue
        role = "用户" if item.get("role") == "user" else "助手"
        body = item.get("body") or {}
        text = (body.get("text") or body.get("content") or item.get("content") or "").strip()
        if not text:
            continue
        lines.append(f"{role}：{text}")
    if not lines:
        return ""
    return "此前会话记录（工具结果未完整保留，请以工作目录和工单为准）：\n" + "\n".join(lines)


def looks_like_ark_plan(base_url: str) -> bool:
    text = (base_url or "").lower()
    return "volces.com" in text and ("/api/plan" in text or "/api/coding" in text)
