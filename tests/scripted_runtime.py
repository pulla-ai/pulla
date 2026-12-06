"""Offline scripted runtime for product tests only. Never shipped as a production fallback."""

from __future__ import annotations

from pulla.harness.runtime import ConversationRuntime, TurnController, TurnRequest
from pulla.harness.session import Session, SessionProfile, ToolDenied


class ScriptedRuntime:
    name = "test-scripted"

    def __init__(self, *, model=None, notice: str = ""):
        self.model = model
        self.notice = notice
        self._interrupted: set[str] = set()

    def interrupt(self, session_id: str) -> None:
        self._interrupted.add(session_id)

    def run(self, request: TurnRequest, controller: TurnController) -> dict:
        if request.session_id in self._interrupted:
            self._interrupted.discard(request.session_id)
            controller.emit("error", message="已停止")
            return {"text": "已停止", "tool_trace": [], "model_configured": bool(self.model), "runtime": self.name}

        if self.model is None:
            text = request.notice or "尚未配置对话模型。请先在个人设置里配置模型。"
            controller.emit("notice", text=text)
            controller.emit("text", text=text)
            controller.emit("done", text=text, model_configured=False)
            return {"text": text, "tool_trace": [], "model_configured": False, "runtime": self.name}

        allowed = {tool.name for tool in request.tools}
        profile = SessionProfile(
            name=request.profile,
            prompt=request.system_prompt,
            allowed_tools=frozenset(allowed),
            tool_specs=tuple(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                }
                for tool in request.tools
            ),
            unconfigured_notice=request.notice,
        )
        handlers = {tool.name: tool.handler for tool in request.tools}

        def handle(name: str, arguments: dict):
            if name not in handlers:
                raise ToolDenied(name)
            return handlers[name](arguments or {})

        session = Session(profile, handle, model=self.model, workspace=str(request.workspace))
        for item in request.history:
            role = item.get("role")
            body = item.get("body") or {}
            if role in {"user", "assistant", "tool"}:
                entry = {"role": role, "content": body.get("text") or body.get("content") or item.get("content") or ""}
                if body.get("tool_calls"):
                    entry["tool_calls"] = body["tool_calls"]
                if body.get("tool_call_id") or item.get("tool_call_id"):
                    entry["tool_call_id"] = body.get("tool_call_id") or item.get("tool_call_id")
                if body.get("name") or item.get("name"):
                    entry["name"] = body.get("name") or item.get("name")
                if role == "tool" and "content" not in body and "output" in body:
                    entry["content"] = body["output"]
                session.messages.append(entry)

        controller.emit("status", phase="running", runtime=self.name)
        result = session.turn(request.text)
        for item in result.get("tool_trace") or []:
            controller.emit(
                "tool",
                name=item.get("name"),
                arguments=item.get("arguments") or {},
                ok=item.get("ok"),
                output=item.get("output"),
                error=item.get("error"),
            )
        text = result.get("text") or ""
        controller.emit("text", text=text)
        controller.emit(
            "done",
            text=text,
            model_configured=result.get("model_configured"),
            runtime=self.name,
        )
        result["runtime"] = self.name
        return result
