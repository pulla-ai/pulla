"""Session profiles and a thin tool loop.

The work-order executor and the template assistant share this container:
a profile (prompt + allowed tools), a tool handler, and an injectable model.
No Agent SDK is imported here.
"""

from __future__ import annotations
from pulla.execution import ToolFailure


from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class SessionProfile:
    name: str
    prompt: str
    allowed_tools: frozenset[str]
    tool_specs: tuple[dict, ...] = ()
    unconfigured_notice: str = "尚未配置对话模型。你可以继续查看历史，或先配置模型后再聊。"
    workspace_hint: str = "当前工作目录为 .，所有读写均使用相对路径。"


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    id: str = ""


@dataclass
class ModelTurn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class ChatModel(Protocol):
    def complete(self, messages: list[dict], *, system: str, tools: list[dict]) -> ModelTurn: ...


ToolHandler = Callable[[str, dict], Any]


class ToolDenied(PermissionError):
    def __init__(self, name: str, reason: str = ""):
        self.name = name
        self.reason = reason or f"当前会话无权使用「{name}」"
        super().__init__(self.reason)


class Session:
    """A single conversation bound to one profile. Tools outside the allow-list never run."""

    def __init__(
        self,
        profile: SessionProfile,
        handler: ToolHandler,
        *,
        model: ChatModel | None = None,
        workspace: str = "",
        denied_tools: frozenset[str] = frozenset(),
        max_tool_rounds: int = 8,
    ):
        self.profile = profile
        self._handler = handler
        self.model = model
        self.workspace = workspace
        self.denied_tools = frozenset(denied_tools)
        self.max_tool_rounds = max_tool_rounds
        self.messages: list[dict] = []
        self.dynamic_tools: list[dict] = []

    def allowed(self, name: str) -> bool:
        if name in self.denied_tools:
            return False
        if name in self.profile.allowed_tools:
            return True
        return any(item.get("name") == name for item in self.dynamic_tools)

    def invoke(self, name: str, arguments: dict | None = None):
        if not self.allowed(name):
            raise ToolDenied(name)
        return self._handler(name, dict(arguments or {}))

    def system_prompt(self) -> str:
        parts = [self.profile.prompt]
        if self.workspace:
            parts.append(self.profile.workspace_hint.format(workspace=self.workspace))
        return "\n\n".join(parts)

    def add_user(self, text: str, *, extras: dict | None = None):
        message = {"role": "user", "content": text}
        if extras:
            message.update(extras)
        self.messages.append(message)

    def turn(self, text: str, *, extras: dict | None = None) -> dict:
        """Run one user turn. Without a model, only records the message and returns a notice."""
        self.add_user(text, extras=extras)
        if self.model is None:
            notice = self.profile.unconfigured_notice
            self.messages.append({"role": "assistant", "content": notice})
            return {"text": notice, "tool_trace": [], "model_configured": False}
        tool_trace = []
        rounds = 0
        final_text = ""
        while rounds < self.max_tool_rounds:
            rounds += 1
            result = self.model.complete(
                list(self.messages),
                system=self.system_prompt(),
                tools=self.tool_specs(),
            )
            if result.tool_calls:
                self.messages.append(
                    {
                        "role": "assistant",
                        "content": result.text or "",
                        "tool_calls": [
                            {"id": call.id, "name": call.name, "arguments": call.arguments}
                            for call in result.tool_calls
                        ],
                    }
                )
                for call in result.tool_calls:
                    try:
                        output = self.invoke(call.name, call.arguments)
                        ok = not isinstance(output, ToolFailure)
                        error = None if ok else output.get("message") or output.get("error")
                    except ToolDenied as exc:
                        output = {"denied": True, "tool": exc.name, "reason": exc.reason}
                        ok, error = False, exc.reason
                    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
                        output = {"error": str(exc)}
                        ok, error = False, str(exc)
                    tool_trace.append(
                        {"name": call.name, "arguments": call.arguments, "ok": ok, "error": error, "output": output}
                    )
                    self.messages.append(
                        {
                            "role": "tool",
                            "name": call.name,
                            "tool_call_id": call.id,
                            "content": output,
                        }
                    )
                continue
            final_text = result.text or ""
            self.messages.append({"role": "assistant", "content": final_text})
            break
        else:
            final_text = "这一轮工具调用太多，先停在这里。请继续从还缺的那一项往下问。"
            self.messages.append({"role": "assistant", "content": final_text})
        return {"text": final_text, "tool_trace": tool_trace, "model_configured": True}

    def tool_specs(self) -> list[dict]:
        catalog = {item["name"]: dict(item) for item in self.profile.tool_specs}
        for item in self.dynamic_tools:
            if item.get("name"):
                catalog[item["name"]] = dict(item)
        names = []
        for name in sorted(self.profile.allowed_tools):
            if self.allowed(name):
                names.append(name)
        for item in self.dynamic_tools:
            name = item.get("name")
            if name and name not in names and self.allowed(name):
                names.append(name)
        return [catalog.get(name, {"name": name}) for name in names]


class ScriptedModel:
    """Deterministic model for tests. Each complete() call pops the next scripted turn."""

    def __init__(self, script: list[ModelTurn]):
        self.script = list(script)

    def complete(self, messages, *, system, tools) -> ModelTurn:
        if not self.script:
            return ModelTurn(text="")
        return self.script.pop(0)
