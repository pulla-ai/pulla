"""Claude Agent SDK conversation runtime.

Ordinary chat and the template assistant share this class. Each session
starts in its own directory within the current account's file space.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pulla.harness.adapter import TOOL_SPECS
from pulla.harness.runtime import (
    ModelCredential,
    PermissionDecision,
    PermissionRefusal,
    TurnController,
    WorkQuestionClosed,
    TurnInputClosed,
    TurnRequest,
    history_prelude,
)
from pulla.sdkhost.env import redact
from pulla.sdkhost.native_session import NativeSession, TASK_SUBTYPES
from pulla.sdkhost.options import build_options, workspace_roots
from pulla.sdkhost.progress import write_progress
from pulla.harness.stream import update_text
from pulla.sdkhost.sandbox import decide_tool
from pulla.sdkhost.tools import build_mcp_servers


from pulla.harness.failures import classify as classify_failure, message_for as failure_message



def windows_sandbox_spec_in_env(env: dict) -> bool:
    from pulla.container.windows_sandbox import _SDK_SPEC

    return _SDK_SPEC in env

LOGGER = logging.getLogger("pulla.sdkhost")

FIRST_RESPONSE_SECONDS = int(os.environ.get("PULLA_FIRST_RESPONSE_SECONDS") or 300)
STREAM_IDLE_SECONDS = int(os.environ.get("PULLA_STREAM_IDLE_SECONDS") or 300)
_NATIVE_READONLY = frozenset({"Read", "Glob", "Grep", "LS"})
_PULLA_READONLY = frozenset({
    "ListWorkspace",
    "ReadSpreadsheet", "ReadWorkspaceFile", "ReadWorkFile",
    "ReadWork",
    "QueryWorkSource",
    "ListWorkTemplates",
    "ListAvailableActions",
    "SearchWorkLedger",
    "ListSkills",
    "ReadSkill",
    "CheckCredentialSlot",
    "ReadLampBoard",
    "ReadBoardMaterial",
    "ListSealedLibrary",
    "ListEnterpriseConnectors",
})
USER_ERROR = "这一轮没能完成，模型没有给出回复。可以点「重试」。"
_LOOP_JOBS_LOCK = threading.Lock()
_LOOP_JOBS: ThreadPoolExecutor | None = None


def _shared_loop_jobs() -> ThreadPoolExecutor:
    global _LOOP_JOBS
    with _LOOP_JOBS_LOCK:
        if _LOOP_JOBS is None:
            _LOOP_JOBS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pulla-sdk")
        return _LOOP_JOBS


class SdkRuntime:
    name = "sdk"
    container_envelope = False

    def __init__(self, *, credential: ModelCredential, client_factory=None):
        self.credential = credential
        self._client_factory = client_factory
        self._clients: dict[str, Any] = {}
        self._active_sessions: dict[str, tuple[asyncio.AbstractEventLoop, NativeSession]] = {}
        self._early_supplements: dict[str, list[tuple[str, str]]] = {}
        self._session_phase: dict[str, str] = {}
        self._lock = threading.Lock()
        self._stop = set()

    def _workspace_roots(self, request: TurnRequest):
        """Sandbox roots for one turn. DockerRuntime overrides to map /pulla/* virtual paths."""
        return workspace_roots(request)

    def _build_options(self, request: TurnRequest, **kwargs):
        """Options for one turn. DockerRuntime overrides this to move the CLI."""
        options = build_options(request, **kwargs)
        extra = _account_env(request) if self.container_envelope else {}
        if extra:
            env = dict(getattr(options, "env", {}) or {})
            for key, value in extra.items():
                env.setdefault(key, value)
            options.env = env
        return options

    def interrupt(self, session_id: str) -> None:
        # The turn loop watches this flag every 0.2s and interrupts the CLI on
        # its own event loop; the client must not be touched from this thread.
        with self._lock:
            self._stop.add(session_id)

    def supplement(self, session_id: str, text: str, *, input_id: str = "") -> dict:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("补充内容不能为空")
        with self._lock:
            entry = self._active_sessions.get(session_id)
            if not entry:
                phase = self._session_phase.get(session_id)
                if phase == "closing":
                    raise TurnInputClosed("本轮正在收尾，补充未发送；请作为下一条消息发送")
                # Container boot or SDK connect is still in progress: buffer cleanly
                # so the turn merges or flushes it once the CLI is ready.
                queue = self._early_supplements.setdefault(session_id, [])
                sid_input = input_id or str(uuid.uuid4())
                queue.append((sid_input, cleaned))
                return {"input_id": sid_input, "state": "queued"}
        loop, native = entry
        fut = asyncio.run_coroutine_threadsafe(native.supplement(cleaned, input_id=input_id), loop)
        return fut.result(timeout=5)

    def cancel_supplement(self, session_id: str, input_id: str) -> bool:
        with self._lock:
            early = self._early_supplements.get(session_id)
            if early:
                hit = next((item for item in early if item[0] == input_id), None)
                if hit is not None:
                    early.remove(hit)
                    return True
            entry = self._active_sessions.get(session_id)
        if not entry:
            return False
        loop, native = entry
        return asyncio.run_coroutine_threadsafe(native.cancel_supplement(input_id), loop).result(timeout=5)

    def stop_task(self, session_id: str, task_id: str) -> dict:
        with self._lock:
            entry = self._active_sessions.get(session_id)
        if not entry:
            raise ValueError("当前没有正在运行的后台任务")
        loop, native = entry
        fut = asyncio.run_coroutine_threadsafe(native.stop_task(task_id), loop)
        return fut.result(timeout=5)

    def active_tasks(self, session_id: str) -> list[dict]:
        with self._lock:
            entry = self._active_sessions.get(session_id)
        if not entry:
            return []
        return entry[1].active_tasks

    def run(self, request: TurnRequest, controller: TurnController) -> dict:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(request, controller))
        future = _shared_loop_jobs().submit(lambda: asyncio.run(self.arun(request, controller)))
        return future.result()

    async def arun(self, request: TurnRequest, controller: TurnController) -> dict:
        from dataclasses import replace
        import random
        if request.data_root is not None or not self._client_factory:
            if request.data_root is None:
                raise ValueError("缺少账号文件空间")
            if not self.container_envelope:
                from pulla.container.local_sandbox import sandbox_status
                state, reason = sandbox_status()
                if state != "ok":
                    message = "本地执行暂不可用。" + reason
                    controller.emit("error", code="sandbox", message=message)
                    return {"status": "error", "text": message, "error_code": "sandbox", "runtime": self.name}
            from pulla.accounts.file_access import FileAccess
            access = FileAccess(request.data_root, request.actor, request.session_id,
                                request.workspace, docker=self.container_envelope)
            request = replace(request, file_access=access)
            if request.allow_bash and not self.container_envelope:
                from pulla.container.local_sandbox import run_shell
                from pulla.harness.runtime import InProcessTool
                shell = InProcessTool("Bash", "mcp__pulla__Bash 在本人账号内执行命令，默认在当前会话目录。超时单位为毫秒。",
                    {"type": "object", "properties": {"command": {"type": "string", "description": "在账号沙箱运行的命令"},
                     "timeout": {"type": "integer"}}, "required": ["command"]},
                    lambda args: run_shell(access, args))
                request = replace(request, tools=[*request.tools, shell])
        pending = []
        def emit(event):
            if event.type in {"error", "done"}: pending.append(event)
            else: controller._emit(event)
        proxy = TurnController(emit=emit, decide=controller.decide, ask=controller.ask_question,
                               interact=controller.ask_form, should_stop=controller.stopped)
        # Startup input belongs to the user turn, not to a single SDK connection.
        # Keep the merged prompt for a safe retry without changing the caller's request.
        request = replace(request)
        startup: list[tuple[str, str]] = []
        result = await self._arun_once(request, proxy, startup, allow_retry=True)
        fresh = result.get("_retry_fresh")
        transient = result.get("retry_safe") and result.get("error_code") in {"rate_limit", "upstream", "network", "timeout"}
        if (fresh or transient) and not controller.stopped():
            pending.clear()
            err_code = result.get("error_code") or "transient"
            reason_labels = {
                "rate_limit": "模型限流",
                "upstream": "上游服务暂时异常",
                "network": "网络波动",
                "timeout": "模型响应超时",
            }
            retry_reason = (
                "恢复会话上下文后自动重试（第 1 次）"
                if fresh
                else f"{reason_labels.get(err_code, '模型暂时繁忙')}，自动重试（第 1 次）"
            )
            controller.emit(
                "status",
                phase="recovering" if fresh else "retrying",
                message="正在恢复会话…" if fresh else "模型暂时繁忙，正在重试一次…",
                retry_reason=retry_reason,
                retry_count=1,
            )
            until = time.monotonic() + random.uniform(0.4, 1.0)
            while time.monotonic() < until:
                if controller.stopped():
                    return {"text":"已停止", "status":"stopped", "runtime":self.name}
                await asyncio.sleep(0.1)
            result = await self._arun_once(replace(request, sdk_session_id=None) if fresh else request,
                                           proxy, startup, allow_retry=False)
            if fresh and not result.get("sdk_session_id"):
                result["reset_sdk_session"] = True
        for input_id, _ in startup:
            controller.emit("supplement", input_id=input_id, state="rejected")
        for event in pending: controller._emit(event)
        return result

    async def _arun_once(self, request: TurnRequest, controller: TurnController, startup, *, allow_retry: bool) -> dict:
        from claude_agent_sdk import ClaudeSDKClient

        text_parts: list[str] = []
        tool_trace: list[dict] = []
        sdk_session_id = request.sdk_session_id
        roots = self._workspace_roots(request)
        session_allows = request.session_allows
        host_ws_str = str(request.workspace.resolve()) if request.workspace else ""
        host_data_str = str(request.data_root.resolve()) if request.data_root else ""

        def _scrub_host(val: str) -> str:
            out = val
            if host_ws_str and host_ws_str in out:
                out = out.replace(host_ws_str, ".")
            if host_data_str and host_data_str in out:
                out = out.replace(host_data_str, "/pulla")
            return out

        received_response = False
        last_activity = time.monotonic()
        waiting_for_user = 0

        with self._lock:
            self._session_phase[request.session_id] = "starting"

        def emit_safe(type: str, **data):
            nonlocal received_response, last_activity
            last_activity = time.monotonic()
            if type in {"text", "text_delta", "thinking", "tool", "permission", "usage"}:
                received_response = True
            if isinstance(data.get('arguments'), dict):
                data['arguments'] = original_arguments(data.get('name') or data.get('tool') or '', data['arguments'])
            if "text" in data and isinstance(data["text"], str):
                data["text"] = _scrub_host(redact(data["text"], self.credential))
            if "output" in data:
                data["output"] = _safe_output(data["output"], self.credential)
            if "error" in data and isinstance(data["error"], str):
                data["error"] = _scrub_host(redact(data["error"], self.credential))
            if "path" in data and isinstance(data["path"], str):
                data["path"] = _scrub_host(data["path"])
            controller.emit(type, **data)

        guarded_commands = {}

        def original_arguments(name, arguments):
            if name.split('__')[-1] == 'Bash' and arguments.get('command') in guarded_commands:
                return {**arguments, 'command': guarded_commands[arguments['command']]}
            return arguments

        async def effective_permission_level() -> str:
            if request.current_permission:
                return await asyncio.to_thread(request.current_permission)
            return request.permission_level

        def account_input(name, arguments):
            access = request.file_access
            if access is None:
                return None
            if name == "Bash" and self.container_envelope:
                updated = dict(arguments)
                from pulla.container import file_guard
                import base64
                import json
                import shlex
                code = Path(file_guard.__file__).read_text(encoding="utf-8")
                policy = base64.urlsafe_b64encode(json.dumps(access.shell_policy()).encode()).decode()
                command = str(arguments.get('command') or '')
                updated['command'] = 'python3 -I -c ' + shlex.quote(code) + ' ' + shlex.quote(policy) + ' ' + shlex.quote(command)
                guarded_commands[updated['command']] = command
                return updated
            return access.native_input(name, arguments)

        async def evaluate_tool(name: str, args_dict: dict, *, emit_denial: bool) -> tuple[str, str, dict | None]:
            nonlocal waiting_for_user, last_activity
            eff_level = await effective_permission_level()
            if name == "AskUserQuestion":
                from pulla.sdkhost.ask_user import ask_questions, ask_title, ask_updated_input

                if isinstance(args_dict.get("answers"), dict) and args_dict["answers"]:
                    return "allow", "已携带用户回答", args_dict if not emit_denial else None
                if getattr(request, "non_interactive", False):
                    msg = "当前为无人值守定时任务，不支持人工提问；请基于现有信息继续或记录待确认事项。"
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error=msg)
                    return "deny", msg, None
                try:
                    questions = ask_questions(args_dict)
                except ValueError as exc:
                    return "deny", str(exc), None
                request_id = str(uuid.uuid4())
                emit_safe(
                    "permission",
                    kind="question",
                    request_id=request_id,
                    tool=name,
                    questions=questions,
                    work_target=args_dict.get("work_target"),
                    arguments=_public_args(args_dict, name),
                    reason=ask_title(questions),
                )
                waiting_for_user += 1
                try:
                    answers = await asyncio.to_thread(controller.ask_question, request_id, questions, args_dict)
                finally:
                    waiting_for_user -= 1
                    last_activity = time.monotonic()
                if isinstance(answers, WorkQuestionClosed):
                    return "deny", answers.message + " 未代用户回答或授权。请重新 ReadWork 对齐，不要重复操作。", None
                if isinstance(answers, dict) and answers.get("_mode") == "prefer_free_text":
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error="用户选择直接文字回复")
                    return (
                        "deny",
                        "用户已关闭卡片，选择稍后在对话框回复。等待用户输入。",
                        None,
                    )
                if isinstance(answers, dict) and answers.get("_mode") == "free_text":
                    free_reply = str(answers.get("free_text") or "").strip()
                    # The SDK maps answers by question. This is one reply to the entire card.
                    mapped = {questions[0]["question"]: "[用户对整张卡片的原话]\n" + free_reply}
                    updated = {"questions": args_dict["questions"], "answers": mapped}
                    for key in ("annotations", "metadata"):
                        if isinstance(args_dict.get(key), dict):
                            updated[key] = args_dict[key]
                    return "allow", "用户已通过自由文本回复", updated
                if not answers:
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error="已跳过")
                    return "deny", "本次尚未收到回答", None
                return "allow", "用户已回答", ask_updated_input(args_dict, answers)

            short = name.split("__")[-1] if name.startswith("mcp__") else name
            if short == "RequestUserInteraction":
                from pulla.sdkhost.interaction import interaction_updated_input, parse_interaction_form

                if isinstance(args_dict.get("_submitted_values"), dict) or isinstance(args_dict.get("_submitted_free_text"), str):
                    return "allow", "已携带用户表单结果", args_dict if not emit_denial else None
                if getattr(request, "non_interactive", False):
                    msg = "当前为无人值守定时任务，不支持弹出人工交互表单；请基于现有信息继续或记录待确认事项。"
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error=msg)
                    return "deny", msg, None
                try:
                    form = parse_interaction_form(args_dict)
                except ValueError as exc:
                    return "deny", str(exc), None
                request_id = str(uuid.uuid4())
                emit_safe(
                    "permission",
                    kind="form",
                    request_id=request_id,
                    tool="RequestUserInteraction",
                    title=form["title"],
                    description=form["description"],
                    fields=form["fields"],
                    confirm_label=form["confirm_label"],
                    cancel_label=form["cancel_label"],
                    arguments=_public_args(args_dict, name),
                    reason=form["title"],
                )
                waiting_for_user += 1
                try:
                    values = await asyncio.to_thread(controller.ask_form, request_id, form, args_dict)
                finally:
                    waiting_for_user -= 1
                    last_activity = time.monotonic()
                if isinstance(values, WorkQuestionClosed):
                    return "deny", values.message + " 未代用户填写表单。请重新 ReadWork 对齐，不要重复操作。", None
                if isinstance(values, dict) and values.get("_mode") == "prefer_free_text":
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error="用户选择直接发文字")
                    return (
                        "deny",
                        "用户已关闭卡片，选择稍后在对话框回复。等待用户输入。",
                        None,
                    )
                if isinstance(values, dict) and values.get("_mode") == "free_text":
                    free_reply = str(values.get("free_text") or "").strip()
                    return "allow", "用户已通过自由文本提交", {**args_dict, "_submitted_free_text": free_reply}
                if values is None:
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error="已取消")
                    return "deny", "本次尚未收到表单", None
                return "allow", "用户已提交表单", interaction_updated_input(args_dict, form, values)

            try:
                updated_file_input = account_input(name, args_dict)
            except (ValueError, OSError, RuntimeError) as exc:
                return "deny", str(exc), None
            decision = decide_tool(
                name,
                args_dict,
                roots,
                allow_bash=request.allow_bash,
                allow_fs=request.allow_fs,
                permission_level=eff_level,
                session_allows=session_allows,
                enterprise_readonly=_auto_allow(name, request),
                tool_policy=getattr(request, "tool_policy", None),
                command_allows=getattr(request, "command_allows", None),
                container_envelope=self.container_envelope,
                file_access=request.file_access,
            )
            if decision.action == "deny":
                if emit_denial:
                    emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error=decision.reason)
                return "deny", decision.reason, None
            if decision.action == "confirm":
                if eff_level == "full_auto":
                    return "allow", "全自动模式自动放行", updated_file_input
                if getattr(request, "non_interactive", False):
                    msg = (
                        f"当前为无人值守定时任务，不支持人工确认（{name}）；"
                        "请改用容器内工作区命令或已授权只读工具（SearchWeb / FetchWeb / Browser）。"
                    )
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error=msg)
                    return "deny", msg, None
                request_id = str(uuid.uuid4())
                emit_safe(
                    "permission",
                    request_id=request_id,
                    tool=name,
                    arguments=_public_args(args_dict, name),
                    reason=decision.reason,
                    explicit_confirm=bool(getattr(decision, "explicit_confirm", False)),
                )
                waiting_for_user += 1
                try:
                    choice = await asyncio.to_thread(controller.decide, request_id, name, args_dict)
                finally:
                    waiting_for_user -= 1
                    last_activity = time.monotonic()
                if choice in {PermissionDecision.ALLOW_ALWAYS, PermissionDecision.ALLOW_SESSION}:
                    from pulla.sdkhost.sandbox import session_allow_key

                    if decision.explicit_confirm:
                        return "allow", decision.reason, updated_file_input
                    scoped_key = session_allow_key(name, args_dict)
                    session_allows.add(scoped_key)
                    if request.remember_allow:
                        request.remember_allow(scoped_key)
                    if not scoped_key.startswith("cmd:"):
                        session_allows.add(name)
                        if request.remember_allow:
                            request.remember_allow(name)
                    choice = PermissionDecision.ALLOW
                if choice != PermissionDecision.ALLOW:
                    if controller.stopped():
                        return "deny", "确认已结束，本次操作未执行。", None
                    message = "用户已拒绝本次操作。请尊重拒绝范围，不要换工具绕行或再次索要同一授权。"
                    if isinstance(choice, PermissionRefusal):
                        message += "\n用户补充要求：" + choice.instruction
                    if emit_denial:
                        emit_safe("tool", name=name, arguments=_public_args(args_dict, name), ok=False, error="用户已拒绝")
                    return "deny", message, None
            return "allow", decision.reason, updated_file_input

        async def pre_tool_hook(input_data, tool_use_id=None, context=None):
            payload = input_data or {}
            # Hook input shapes differ slightly across SDK versions.
            if isinstance(payload, dict) and "tool_name" in payload:
                name = payload.get("tool_name") or ""
                arguments = payload.get("tool_input") or payload.get("input") or {}
            elif isinstance(payload, dict) and "hook_event_name" in payload:
                name = payload.get("tool_name") or ""
                arguments = payload.get("tool_input") or {}
            else:
                name = getattr(payload, "tool_name", "") or ""
                arguments = getattr(payload, "tool_input", {}) or {}
            args_dict = original_arguments(name, arguments if isinstance(arguments, dict) else {})
            decision, reason, updated = await evaluate_tool(name, args_dict, emit_denial=True)
            return _hook_decision(decision, reason, updated_input=updated if decision == "allow" else None)

        async def pre_compact_hook(input_data, tool_use_id=None, context=None):
            summary = ""
            if isinstance(input_data, dict):
                summary = str(input_data.get("custom_instructions") or input_data.get("reason") or "")
            if request.refresh_work:
                aligned = request.refresh_work()
                request.work = aligned["view"]
                summary = summary + "\n" + aligned["attention"]
            path = write_progress(request.workspace, text=summary or "即将压缩上下文。", work=request.work)
            emit_safe("compact", path=str(path), message="正在整理上下文")
            return {}

        async def can_use_tool(tool_name, input_data, context=None):
            arguments = original_arguments(tool_name, input_data if isinstance(input_data, dict) else {})
            decision, reason, updated = await evaluate_tool(tool_name, arguments, emit_denial=False)
            return _permission_result(decision, reason, updated_input=updated if decision == "allow" else None)

        from pulla.harness.runtime import CONFIRMATION_WAIT_SECONDS
        hooks = {
            "PreToolUse": [_matcher(pre_tool_hook, timeout=CONFIRMATION_WAIT_SECONDS + 10)],
            "PreCompact": [_matcher(pre_compact_hook)],
        }
        mcp_servers = build_mcp_servers(request.tools, credential=self.credential, controller=controller, workspace=request.workspace)
        options = self._build_options(
            request,
            credential=self.credential,
            mcp_servers=mcp_servers,
            hooks=hooks,
            can_use_tool=can_use_tool,
        )

        prompt = request.text
        prelude = ""
        if not request.sdk_session_id and request.text.strip().split(' ', 1)[0] != '/compact':
            prelude = history_prelude(request.load_history() if request.load_history else request.history)
        if prelude:
            prompt = f"{prelude}\n\n用户的新消息：\n{request.text}"

        emit_safe("status", phase="running", runtime=self.name)
        factory = self._client_factory or ClaudeSDKClient
        if self._client_factory is None and options.env and windows_sandbox_spec_in_env(options.env):
            from pulla.sdkhost.sandbox_transport import make_windows_sandbox_client

            client = make_windows_sandbox_client(ClaudeSDKClient, options)
        else:
            client = factory(options=options)
        loop = asyncio.get_running_loop()

        def on_supplement_state(input_id: str, state: str):
            emit_safe("supplement", input_id=input_id, state=state)

        def prepare_input(text: str) -> str:
            # Refresh at delivery, including SDK resume and queued supplements.
            # Native /compact must remain a command, not a wrapped chat message.
            if request.file_context is None or text.strip().split(' ', 1)[0] == '/compact':
                return text
            return text + '\n\n<current_session_files>\n' + request.file_context() + '\n</current_session_files>'

        native = NativeSession(
            client,
            initial_session_id=sdk_session_id,
            on_input=on_supplement_state,
            prepare_input=prepare_input,
        )
        with self._lock:
            self._clients[request.session_id] = client
        stopped = False
        failed = False
        failure_code = "internal"
        stream_state = {}
        known_window = _known_context_window(self.credential)
        if known_window:
            stream_state["context_limit"] = known_window

        def stop_requested() -> bool:
            return request.session_id in self._stop or controller.stopped()

        query_started: float | None = None

        async def consume():
            nonlocal sdk_session_id, query_started
            await asyncio.wait_for(native.connect(), 30)
            if request.compact_before and request.sdk_session_id:
                emit_safe("status", phase="compacting")
                await native.query("/compact 保留用户意图、当前文件和未完成事项；工单事实以文件槽位为准。")
                async for message in native.receive_response():
                    if stop_requested(): return
                    if (message.get("type") if isinstance(message, dict) else message.__class__.__name__) in {"ResultMessage", "result"}:
                        # Consume errors honestly; never pretend compaction succeeded.
                        compact_state = {}
                        _consume(message, [], [], lambda *a, **kw: None, self.credential, compact_state)
                        if compact_state.get("failure_code"):
                            raise RuntimeError("context length: automatic compaction failed")
                write_progress(request.workspace, text="上下文已整理；继续以当前文件和工单槽位为准。", work=request.work)
                emit_safe("compact", trigger="auto", message="已整理上下文")
            with self._lock:
                startup.extend(self._early_supplements.pop(request.session_id, []))
                self._active_sessions[request.session_id] = (loop, native)
                self._session_phase[request.session_id] = "active"
            extra = "".join(f"\n\n[用户补充说明]：{text}" for _, text in startup)
            nonlocal last_activity
            query_started = time.monotonic()
            last_activity = query_started
            await native.query(prompt + extra)
            request.text += extra
            for s_id, _ in startup:
                emit_safe("supplement", input_id=s_id, state="delivered")
            startup.clear()
            async for message in native.receive_response():
                last_activity = time.monotonic()
                if stop_requested():
                    return
                previous_compaction = stream_state.get("compacted")
                _consume(message, text_parts, tool_trace, emit_safe, self.credential, stream_state)
                if request.refresh_work and stream_state.get("compacted") is not previous_compaction:
                    aligned = request.refresh_work()
                    request.work = aligned["view"]
                    write_progress(request.workspace, text=aligned["attention"], work=aligned["view"])
                sid = native.session_id or _session_id_of(message)
                if sid:
                    sdk_session_id = sid
            with self._lock:
                self._session_phase[request.session_id] = "closing"
                self._active_sessions.pop(request.session_id, None)

        started = time.monotonic()
        task = None
        try:
            task = asyncio.ensure_future(consume())
            # Watch for a stop request even when no message is arriving, then
            # interrupt the CLI (and any native background tasks) so the turn ends now.
            while not task.done():
                await asyncio.wait({task}, timeout=0.2)
                now_mono = time.monotonic()
                if (
                    not task.done()
                    and not stop_requested()
                    and query_started is not None
                    and not received_response
                    and now_mono - query_started > FIRST_RESPONSE_SECONDS
                ):
                    raise TimeoutError("model first response timed out")
                if (
                    not task.done()
                    and not stop_requested()
                    and query_started is not None
                    and received_response
                    and waiting_for_user == 0
                    and not any(item.get("_started") is not None for item in tool_trace)
                    and now_mono - last_activity > STREAM_IDLE_SECONDS
                ):
                    raise TimeoutError("model stream stalled after response started")
                if request.max_seconds is not None and now_mono - started > request.max_seconds:
                    self.interrupt(request.session_id)
                    raise TimeoutError("turn_budget_exceeded")
                if not task.done() and stop_requested():
                    stopped = True
                    try:
                        await asyncio.wait_for(native.interrupt(), 0.5)
                    except Exception:
                        pass
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, 0.3)
                    except BaseException:
                        pass
                    break
            if task.done() and not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    raise exc
            if not stopped and stop_requested():
                # The reader noticed the stop between two messages.
                stopped = True
                await asyncio.wait_for(native.interrupt(), 0.5)
        except Exception as exc:
            if stop_requested() and str(exc) != 'turn_budget_exceeded':
                # Lease revocation can close the CLI before the polling loop
                # observes stop. Report the user's stop, not a model failure.
                stopped = True
            else:
                failed = True
                failure_code = stream_state.get("failure_code") or classify_failure(exc)
                LOGGER.warning("SDK turn failed for session %s: %s", request.session_id, failure_code)
        finally:
            with self._lock:
                self._session_phase[request.session_id] = "closing"
                self._active_sessions.pop(request.session_id, None)
                startup.extend(self._early_supplements.pop(request.session_id, []))
            if task is not None and not task.done():
                task.cancel()
            try:
                await asyncio.wait_for(native.disconnect(), 0.5)
            except BaseException:
                LOGGER.info("SDK client close was not clean", exc_info=True)
            with self._lock:
                self._clients.pop(request.session_id, None)
                self._active_sessions.pop(request.session_id, None)
                self._stop.discard(request.session_id)

        if not failed and not stopped and stream_state.get("failure_code"):
            failed = True
            failure_code = stream_state["failure_code"]
        if failed:
            if (allow_retry and not tool_trace and not text_parts and not stream_state.get("visible")
                    and (failure_code == "protocol" or (failure_code == "session" and request.sdk_session_id))):
                return {"_retry_fresh": True}
            emit_safe("error", message=failure_message(failure_code), code=failure_code)
        for item in tool_trace:
            item.pop("_started", None)
            item.pop("_id", None)
            if isinstance(item.get('arguments'), dict):
                item['arguments'] = original_arguments(item.get('name') or '', item['arguments'])
        final = "\n\n".join(part for part in text_parts if part.strip()).strip()
        status = "done"
        visible = stream_state.get("visible", "").strip()
        if visible and (stopped or failed or not final or stream_state.get("pending_text")):
            # Streaming deltas can arrive even when the provider never emits its final text block.
            final = visible
            if not stopped and not failed and not stream_state.get("result_received"):
                failed, failure_code = True, "interrupted"
                emit_safe("error", message=failure_message(failure_code), code=failure_code)
        if stopped:
            status = "stopped"
            final = (final + "\n\n（已停止）").strip() if final else "（已停止）"
            emit_safe("stopped", message="已停止")
        elif failed:
            status = "error"
            explanation = failure_message(failure_code)
            final = f"{final}\n\n{explanation}" if final else explanation
        elif not final:
            if stream_state.get("compacted"):
                final = "已整理上下文。"
            else:
                final = "未收到助手结论。请先查看工具返回，核实已发生的操作。" if tool_trace else USER_ERROR
                status = "error"
                failure_code = "interrupted"
        reset_sdk = bool(failed and not tool_trace and not text_parts and failure_code in {"session", "internal", "protocol"})
        emit_safe(
            "done",
            text=final,
            status=status,
            model_configured=True,
            runtime=self.name,
            sdk_session_id=None if reset_sdk else sdk_session_id,
        )
        readonly = {f"mcp__pulla__{tool.name}" for tool in request.tools
                    if tool.readonly or tool.name in _PULLA_READONLY}
        only_readonly_tools = all(item.get("name") in _NATIVE_READONLY or item.get("name") in readonly
                                  for item in tool_trace)
        return {
            "text": final,
            "status": status,
            "tool_trace": tool_trace,
            "model_configured": True,
            "runtime": self.name,
            "sdk_session_id": None if reset_sdk else (sdk_session_id if not failed else request.sdk_session_id),
            "reset_sdk_session": reset_sdk,
            "usage": stream_state.get("usage"),
            "model_api_ms": stream_state.get("model_api_ms"),
            "model_stream_ms": stream_state.get("model_stream_ms"),
            "model_requests": len(stream_state.get("_req_usage") or {}) or None,
            "compacted": stream_state.get("compacted"),
            "tasks": list(native.tasks.values()),
            "error_code": failure_code if status == "error" else None,
            "retry_safe": failed and only_readonly_tools and not text_parts and not stream_state.get("visible"),
            "stop_reason": stream_state.get("stop_reason"),
        }


def _account_env(request: TurnRequest) -> dict:
    """Account environment variables (云电脑设置). Never logged or emitted."""
    data_root = getattr(request, "data_root", None)
    if not data_root or not getattr(request, "actor", None):
        return {}
    try:
        from pulla.container.env import AccountEnv

        return AccountEnv(data_root).values(request.actor)
    except Exception:
        return {}


def _auto_allow(name: str, request: TurnRequest) -> bool:
    registered = name.removeprefix("mcp__pulla__")
    for spec in request.tools:
        if spec.name == registered and spec.auto_allow:
            return True
    return False


def _matcher(hook, *, timeout=None):
    try:
        from claude_agent_sdk import HookMatcher

        try:
            return HookMatcher(hooks=[hook], timeout=timeout)
        except TypeError:
            return HookMatcher(hook)
    except Exception:
        return {"hooks": [hook], "timeout": timeout}


def _hook_decision(decision: str, reason: str, *, updated_input: dict | None = None) -> dict:
    specific: dict = {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason or "",
    }
    if updated_input is not None:
        specific["updatedInput"] = updated_input
    return {"hookSpecificOutput": specific}


def _permission_result(decision: str, reason: str, *, updated_input: dict | None = None):
    try:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if decision == "allow":
            if updated_input is not None:
                return PermissionResultAllow(updated_input=updated_input)
            return PermissionResultAllow()
        return PermissionResultDeny(message=reason or "denied")
    except Exception:
        out: dict = {"behavior": "allow" if decision == "allow" else "deny", "message": reason}
        if decision == "allow" and updated_input is not None:
            out["updatedInput"] = updated_input
        return out


def _safe_output(value, credential):
    from pulla.harness.sanitize import sanitize_tool_result

    cleaned = sanitize_tool_result(value)
    if isinstance(cleaned, str):
        return redact(cleaned, credential)
    if isinstance(cleaned, (dict, list, tuple)):
        try:
            return json.loads(redact(json.dumps(cleaned, ensure_ascii=False, default=str), credential))
        except Exception:
            return cleaned
    return cleaned


def _extract_result_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts).strip()
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _strip_host_paths(text: str) -> str:
    import re as _re

    text = _re.sub(r"(?<![\w./:=-])/(?:Users|home|var|private|tmp)/[^\s\"'<>]*?/sessions/[a-f0-9-]+/", "", text)
    text = _re.sub(r"(?<![\w./:=-])/(?:Users|home|var|private|tmp)/[^\s\"'<>]*?/shared/", "共享资料库/", text)
    return text


def _summarize_tool_output(name: str, value, *, ok: bool = True) -> str:
    """Produce a concise, business-readable summary for tool trace entries."""
    raw = _extract_result_text(value)
    if not raw:
        return "" if ok else "执行未成功"
    parsed = None
    if isinstance(value, dict):
        parsed = value
    elif raw.startswith("{") and raw.endswith("}"):
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
    short = (name or "").removeprefix("mcp__pulla__")
    if isinstance(parsed, dict):
        if not ok:
            return _strip_host_paths(str(parsed.get("message") or parsed.get("error") or raw))[:240]
        if short in TOOL_SPECS and parsed.get("rejected") is True:
            return _strip_host_paths(str(parsed.get("message") or parsed.get("error") or "未采纳"))[:240]
        if short in {"QueryWorkSource", "CaptureWorkSlot", "PrepareWorkAction", "ReconcileWorkEffect", "RefreshWorkSnapshot",
                     "ProbeConnector", "TestConnectorCapability"}:
            if parsed.get("frozen"):
                return "外部写入未收到回执，待核对"
            if short == "PrepareWorkAction" and (parsed.get("token") or parsed.get("preview")):
                return "已生成写回变更预览，等待本人确认执行"
            receipt = parsed["receipt"] if isinstance(parsed.get("receipt"), dict) else parsed
            if receipt.get("transport_status") == "received" or "http_status" in receipt:
                status = receipt.get("http_status")
                return "已收到返回" + (f" · HTTP {status}" if status is not None else "")
            return "已更新调用记录"
        if short == "SearchWorkLedger":
            items = parsed.get("items") or []
            mine = parsed.get("scope") == "mine"
            if not items:
                return "未找到匹配的本人在办工单" if mine else "台账暂无匹配的归档"
            titles = "、".join(str(it.get("subject") or it.get("intent") or it.get("title") or "")[:24] for it in items[:3])
            if mine:
                return f"找到 {len(items)} 张本人在办工单：{titles}"
            return f"命中 {len(items)} 条历史案例：{titles}"
        if short == "ImportArchivedFiles":
            count = len(parsed.get("orders") or [])
            return (f"已核对 {count} 张归档工单，取得 {parsed.get('imported_count', 0)} 份原件，"
                    f"{parsed.get('incomplete_orders', 0)} 张未完整导入")
        if short == "ReadArchivedWork":
            title = parsed.get("title") or parsed.get("intent") or "归档工单"
            if "imported_files" in parsed:
                skipped = len(parsed.get("skipped_files") or [])
                return f"已读取「{title}」，取得 {len(parsed['imported_files'])} 份原件，跳过 {skipped} 份"
            if parsed.get("imported"):
                return f"已读取「{title}」并导入原件"
            return f"已读取归档「{title}」"
        if short == "OpenWork":
            label = parsed.get("title") or parsed.get("kind") or "工单"
            if parsed.get("auto_opened"):
                return f"已自动开出工单（{label}）"
            return f"已发出开单确认卡（{label}）"
        if short == "PutWorkSlot":
            step = parsed.get("step") or parsed.get("label") or ""
            return f"已提交交付原件{('：' + str(step)) if step else ''}"
        if short == "ReadWork":
            nxt = parsed.get("next") or ""
            return f"已读取工单状态{('：' + str(nxt)[:80]) if nxt else ''}"
        if short in {"UpsertLamp", "ReorderLamps", "RemoveLamp", "UpdateBoardMeta"}:
            return "已更新右侧工单模板草稿"
        if short == "RunTemplateContractCheck":
            issues = parsed.get("issues") or []
            return "模板体检通过，可预演发布" if not issues else f"模板体检发现 {len(issues)} 项待补"
        if short == "ListWorkTemplates":
            tpls = parsed.get("templates") or []
            return f"本页 {len(tpls)} 类，共 {parsed.get('total', len(tpls))} 类已发布工单模板"
        if short == "ListEnterpriseConnectors":
            if "connectors" in parsed:
                items = parsed.get("connectors") or []
                return f"共 {len(items)} 个企业连接器系统"
            name_label = parsed.get("name") or parsed.get("slug") or "企业连接器"
            caps = parsed.get("capabilities") or []
            return f"已读取「{name_label}」（{len(caps)} 项能力）"
        if short == "ListConnectorDirectory":
            if "connectors" in parsed:
                return f"共 {parsed.get('total', len(parsed.get('connectors') or []))} 个企业连接器系统"
            name_label = parsed.get("name") or parsed.get("slug") or "企业连接器"
            caps = parsed.get("capabilities") or []
            return f"已查看「{name_label}」（{len(caps)} 项能力）"
        if short == "ListEnterpriseMcpCatalog":
            if "services" in parsed:
                return f"共 {parsed.get('total', len(parsed.get('services') or []))} 个企业 MCP 服务"
            return f"已查看 MCP 服务「{parsed.get('name') or ''}」（{parsed.get('matched_count', len(parsed.get('tools') or []))} / {parsed.get('tool_count', 0)} 个工具）"
        if short == "UpsertEnterpriseConnector":
            name_label = parsed.get("name") or parsed.get("slug") or "企业连接器"
            return f"已保存企业连接器「{name_label}」"
        if short == "RegisterConnectorMcpSource":
            src_name = parsed.get("title") or parsed.get("name") or "MCP 源"
            total = parsed.get("tool_count")
            if total is None:
                total = len(parsed.get("tools") or [])
            return f"已登记专用 MCP 源「{src_name}」（同步 {total} 个工具）"
        if short == "InspectConnectorMcpSource":
            src_name = parsed.get("name") or "MCP 源"
            if parsed.get("tool"):
                return f"已查看 MCP 工具「{src_name}.{parsed['tool'].get('name', '')}」参数定义"
            return f"已检索 MCP 源「{src_name}」（命中 {parsed.get('matched_count', len(parsed.get('tools') or []))} / {parsed.get('tool_count', 0)} 个工具）"
        if short == "SaveConnectorCapability":
            cap_label = parsed.get("title") or parsed.get("name") or "连接器能力"
            return f"已保存连接器能力「{cap_label}」"
        if short == "BatchSaveConnectorCapabilities":
            return f"已批量保存 {parsed.get('saved_count', 0)} 项能力" + (f"（{parsed.get('failed_count')} 项失败）" if parsed.get("failed_count") else "")
        if short == "BindConnectorCapability":
            return "已将企业连接器能力绑定到模板步骤"
    cleaned = _strip_host_paths(raw)
    return cleaned if len(cleaned) <= 280 else cleaned[:280] + "…"


_AUTHORING_TOOLS = {
    "UpsertEnterpriseConnector",
    "RegisterConnectorMcpSource",
    "InspectConnectorMcpSource",
    "ProbeConnector",
    "SaveConnectorCapability",
    "BatchSaveConnectorCapabilities",
    "TestConnectorCapability",
    "RequestCredentialSlot",
    "CheckCredentialSlot",
    "BindConnectorCapability",
}


def _public_args(arguments, name=""):
    if not isinstance(arguments, dict):
        return {}
    if name.split("__")[-1] in _AUTHORING_TOOLS:
        # Preserve only routing identifiers in persisted traces, including refused and failed calls.
        identifiers = {"name", "slug", "connector_slug", "capability_name", "step", "draft_no", "environment"}
        arguments = {k: v for k, v in arguments.items() if k in identifiers}
    cleaned = {}
    for key, value in arguments.items():
        if str(key).lower() in {"api_key", "auth_token", "password", "secret", "token"}:
            continue
        if isinstance(value, str):
            cleaned[key] = _strip_host_paths(value)
        elif isinstance(value, (int, float, bool)) or value is None:
            cleaned[key] = value
        else:
            cleaned[key] = _strip_host_paths(str(value)[:500])
    return cleaned


def _session_id_of(message) -> str | None:
    for attr in ("session_id", "sessionId"):
        value = getattr(message, attr, None)
        if value:
            return str(value)
    data = getattr(message, "data", None)
    if isinstance(data, dict) and data.get("session_id"):
        return str(data["session_id"])
    if isinstance(message, dict) and message.get("session_id"):
        return str(message["session_id"])
    return None


# CLI synthetic API errors can contain the entire rejected messages payload.
_CLI_422 = re.compile(r"^API Error:\s*422\b", re.I)


def _consume(message, text_parts: list[str], tool_trace: list[dict], emit, credential, state=None):
    state = state if state is not None else {}
    typ = message.__class__.__name__ if not isinstance(message, dict) else message.get("type")
    # StreamEvent / partial text
    if typ in {"StreamEvent", "PartialAssistantMessage"} or typ == "stream_event":
        event = getattr(message, "event", None) or (message.get("event") if isinstance(message, dict) else None)
        if isinstance(event, dict):
            if event.get("type") == "message_start":
                # A new provider message restarts block indexes even if a snapshot was missing.
                text_parts.extend(state.pop("pending_text", {}).values())
                state["_stream_start"] = time.monotonic()
            elif event.get("type") == "message_stop" and "_stream_start" in state:
                ms = round((time.monotonic() - state.pop("_stream_start")) * 1000)
                state["model_stream_ms"] = state.get("model_stream_ms", 0) + ms
        thinking = _delta_thinking(event)
        if thinking:
            if not state.get("in_thinking"):
                state["in_thinking"] = True
                emit("status", phase="thinking")
                emit("thinking", active=True)
            return
        delta = _delta_text(event)
        if delta and state.get("failure_code") != "protocol":
            state["in_thinking"] = False
            index = event.get("index", 0) if isinstance(event, dict) else getattr(event, "index", 0)
            # The CLI can also stream its synthetic error. Hold only a possible prefix.
            if index not in state.get("pending_text", {}):
                delta = state.pop("cli_prefix", "") + delta
                if _CLI_422.match(delta):
                    state["failure_code"] = "protocol"
                    return
                if "api error: 422".startswith(delta.lower()):
                    state["cli_prefix"] = delta
                    return
            update_text(emit, state, text_parts, delta=redact(delta, credential), index=index)
        return
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    if typ in {"AssistantMessage", "assistant"}:
        # Assistant usage describes ONE model request. ResultMessage usage is
        # the sum of all requests/tools/subagents in a turn, not window usage.
        message_usage = getattr(message, "usage", None) or (message.get("usage") if isinstance(message, dict) else None)
        parent = getattr(message, "parent_tool_use_id", None) or (message.get("parent_tool_use_id") if isinstance(message, dict) else None)
        if isinstance(message_usage, dict) and "input_tokens" in message_usage:
            in_tok = int(message_usage.get("input_tokens") or 0)
            cr_tok = int(message_usage.get("cache_read_input_tokens") or 0)
            cc_tok = int(message_usage.get("cache_creation_input_tokens") or 0)
            out_tok = int(message_usage.get("output_tokens") or 0)
            req_usage = state.setdefault("_req_usage", {})
            msg_id = getattr(message, "id", None) or (message.get("id") if isinstance(message, dict) else None)
            if msg_id:
                req_key = str(msg_id)
            else:
                prev_key = state.get("_last_req_key")
                prev_sig = state.get("_last_req_in_sig")
                in_sig = (parent or "", in_tok, cr_tok, cc_tok)
                if prev_key and prev_sig == in_sig and out_tok >= req_usage.get(prev_key, (0, 0, 0))[1]:
                    req_key = prev_key
                else:
                    req_key = f"req-{len(req_usage) + 1}"
                    state["_last_req_key"] = req_key
                    state["_last_req_in_sig"] = in_sig
            req_usage[req_key] = (in_tok, out_tok, cr_tok + cc_tok)
            if not parent:
                state["context_tokens"] = in_tok + cr_tok + cc_tok + out_tok
                emit(
                    "context",
                    context_tokens=state["context_tokens"],
                    context_source="model_request",
                    turn_input_tokens=sum(v[0] for v in req_usage.values()),
                    turn_output_tokens=sum(v[1] for v in req_usage.values()),
                    turn_cache_tokens=sum(v[2] for v in req_usage.values()),
                    **({"context_limit": state["context_limit"]} if state.get("context_limit") else {}),
                )
        for block in _blocks(content):
            btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
            if btype in {"thinking", "ThinkingBlock"}:
                if not state.get("in_thinking"):
                    state["in_thinking"] = True
                    emit("status", phase="thinking")
                    emit("thinking", active=True)
                continue
            if btype in {"text", "TextBlock", None} and (getattr(block, "text", None) or (isinstance(block, dict) and block.get("text"))):
                state["in_thinking"] = False
                text = getattr(block, "text", None) or block.get("text")
                state.pop("cli_prefix", None)
                sdk_error = message.get("error") if isinstance(message, dict) else getattr(message, "error", None)
                if _CLI_422.match(text) or sdk_error:
                    raw_err = text if not sdk_error else f"{sdk_error} {text}"
                    state["failure_code"] = classify_failure(raw_err)
                    continue
                text = redact(text, credential)
                update_text(emit, state, text_parts, complete=text)
            elif btype in {"tool_use", "ToolUseBlock"} or getattr(block, "name", None):
                state["in_thinking"] = False
                name = getattr(block, "name", None) or (block.get("name") if isinstance(block, dict) else "")
                arguments = getattr(block, "input", None) or (block.get("input") if isinstance(block, dict) else {})
                block_id = getattr(block, "id", None) or (block.get("id") if isinstance(block, dict) else None)
                item = {
                    "name": name,
                    "arguments": _public_args(arguments, name) if name.split("__")[-1] in _AUTHORING_TOOLS else arguments or {},
                    "ok": True,
                    "output": None,
                    "error": None,
                    "_id": block_id,
                    "_started": time.monotonic(),
                }
                tool_trace.append(item)
                emit("tool", name=name, arguments=_public_args(arguments or {}, name), ok=True, phase="start", index=len(tool_trace) - 1)
        return
    if typ in {"UserMessage", "user"}:
        for block in _blocks(content):
            btype = (
                getattr(block, "type", None)
                or (block.get("type") if isinstance(block, dict) else block.__class__.__name__)
            )
            if btype in {"tool_result", "ToolResultBlock"} or hasattr(block, "tool_use_id"):
                name = ""
                output = getattr(block, "content", None)
                if output is None and isinstance(block, dict):
                    output = block.get("content")
                ok = not bool(getattr(block, "is_error", False) or (isinstance(block, dict) and block.get("is_error")))
                tool_use_id = getattr(block, "tool_use_id", None) or (block.get("tool_use_id") if isinstance(block, dict) else None)
                duration = None
                target_idx = None
                if tool_use_id:
                    for idx in range(len(tool_trace) - 1, -1, -1):
                        if tool_trace[idx].get("_id") == tool_use_id:
                            target_idx = idx
                            break
                if not tool_use_id:
                    outstanding = [i for i, item in enumerate(tool_trace) if item.get("output") is None]
                    if len(outstanding) == 1:
                        target_idx = outstanding[0]
                safe_out = _safe_output(output, credential)
                if target_idx is not None:
                    entry = tool_trace[target_idx]
                    name = entry.get("name") or ""
                    readable = _summarize_tool_output(name, safe_out, ok=ok)
                    entry["ok"] = ok
                    entry["output"] = readable
                    if not ok and readable:
                        entry["error"] = readable[:200]
                    started = entry.pop("_started", None)
                    if started is not None:
                        duration = int((time.monotonic() - started) * 1000)
                        entry["duration_ms"] = duration
                else:
                    # Keep an orphan result separate, including in the streamed tool index.
                    readable = _summarize_tool_output(name, safe_out, ok=ok)
                    target_idx = len(tool_trace)
                    tool_trace.append({"_id": tool_use_id, "name": "", "arguments": {}, "ok": ok, "output": readable,
                                       "error": None if ok else readable[:200]})
                emit(
                    "tool",
                    name=name,
                    ok=ok,
                    output=readable,
                    phase="end",
                    duration_ms=duration,
                    index=target_idx,
                )
        return
    if typ in {"ResultMessage", "result"}:
        state["result_received"] = True
        elapsed = message.get("duration_api_ms") if isinstance(message, dict) else getattr(message, "duration_api_ms", None)
        if isinstance(elapsed, (int, float)) and elapsed >= 0:
            state["model_api_ms"] = int(elapsed)
        usage = getattr(message, "usage", None) or (message.get("usage") if isinstance(message, dict) else None)
        model_usage = (
            getattr(message, "model_usage", None)
            or getattr(message, "modelUsage", None)
            or (message.get("model_usage") or message.get("modelUsage") if isinstance(message, dict) else None)
        )
        context_window = _context_window_from(model_usage) or state.get("context_limit")
        if isinstance(usage, dict):
            picked = {
                key: int(usage.get(key) or 0)
                for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            }
            if context_window:
                picked["context_limit"] = int(context_window)
                state["context_limit"] = int(context_window)
                _remember_context_window(credential, int(context_window))
            if "context_tokens" in state:
                picked["context_tokens"] = state["context_tokens"]
                picked["context_source"] = "model_request"
            state["usage"] = picked
            emit("usage", **picked)
        state["stop_reason"] = getattr(message, "stop_reason", None) or (message.get("stop_reason") if isinstance(message, dict) else None)
        is_error = bool(getattr(message, "is_error", False) or (isinstance(message, dict) and message.get("is_error")))
        subtype = getattr(message, "subtype", None) or (message.get("subtype") if isinstance(message, dict) else "")
        result_text = getattr(message, "result", None) or getattr(message, "error", None) or (message.get("result") if isinstance(message, dict) else None)
        errors = getattr(message, "errors", None) or (message.get("errors") if isinstance(message, dict) else None)
        blob = " ".join(str(part) for part in (subtype, result_text, errors) if part)
        if (is_error or str(subtype).lower() in {"error", "authentication_error", "auth_error"}
                or (isinstance(result_text, str) and _CLI_422.match(result_text))):
            # Do not show raw provider text; classify and let the turn end as a failure.
            code = classify_failure(blob)
            if code != "internal" or not state.get("failure_code"):
                state["failure_code"] = code
            return
        if isinstance(result_text, str) and result_text and not text_parts and not state.get("failure_code"):
            state.pop("pending_text", None)
            update_text(emit, state, text_parts, complete=redact(result_text, credential))
        return
    if typ in {"SystemMessage", "system"}:
        data = getattr(message, "data", None) or (message.get("data") if isinstance(message, dict) else None)
        if not isinstance(data, dict):
            data = message if isinstance(message, dict) else {}
        subtype = str(
            getattr(message, "subtype", None)
            or (message.get("subtype") if isinstance(message, dict) else None)
            or data.get("subtype")
            or ""
        )
        if subtype == "init":
            cw = data.get("contextWindow") or data.get("context_window")
            if isinstance(cw, (int, float)) and cw > 0:
                state["context_limit"] = int(cw)
                _remember_context_window(credential, int(cw))
            return
        if subtype in {"compact", "compact_boundary", "session_compacted"}:
            meta = data.get("compact_metadata") or data.get("compactMetadata") or data
            if not isinstance(meta, dict):
                meta = {}
            info = {
                "trigger": meta.get("trigger") or "auto",
                "pre_tokens": meta.get("pre_tokens") or meta.get("preTokens"),
                "post_tokens": meta.get("post_tokens") or meta.get("postTokens"),
            }
            state["compacted"] = info
            emit("compact", message="正在整理上下文", **info)
            return
        if subtype in TASK_SUBTYPES:
            task_id = str(data.get("task_id") or getattr(message, "task_id", "") or "")
            if task_id:
                patch = data.get("patch") if isinstance(data.get("patch"), dict) else {}
                merged = {**data, **patch}
                status_val = str(
                    merged.get("status")
                    or ("completed" if subtype == "task_notification" else "running")
                )
                emit(
                    "task",
                    task_id=task_id,
                    subtype=subtype,
                    status=status_val,
                    title=str(merged.get("title") or merged.get("description") or merged.get("name") or "")[:120],
                    summary=str(merged.get("summary") or merged.get("output") or "")[:300],
                )
            return
        return


_MODEL_CONTEXT_WINDOWS: dict[str, int] = {}


def _remember_context_window(credential: ModelCredential | None, window: int) -> None:
    if not credential or not window or window <= 0:
        return
    model = (credential.model or "").strip()
    base = (credential.base_url or "").strip().rstrip("/")
    if model:
        _MODEL_CONTEXT_WINDOWS[f"{base}|{model}"] = int(window)
        _MODEL_CONTEXT_WINDOWS[model] = int(window)


def _known_context_window(credential: ModelCredential | None) -> int | None:
    if not credential:
        return None
    model = (credential.model or "").strip()
    base = (credential.base_url or "").strip().rstrip("/")
    if not model:
        return None
    return _MODEL_CONTEXT_WINDOWS.get(f"{base}|{model}") or _MODEL_CONTEXT_WINDOWS.get(model)


def _context_window_from(model_usage) -> int | None:
    if not isinstance(model_usage, dict):
        return None
    windows = []
    for info in model_usage.values():
        if isinstance(info, dict):
            val = info.get("contextWindow") or info.get("context_window")
            if isinstance(val, (int, float)) and val > 0:
                windows.append(int(val))
    return max(windows) if windows else None


def _blocks(content):
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return content
    return [content]


def _delta_thinking(event) -> str:
    if event is None:
        return ""
    if isinstance(event, dict):
        etype = str(event.get("type") or "")
        if etype == "content_block_start":
            cb = event.get("content_block")
            if isinstance(cb, dict) and cb.get("type") == "thinking":
                return " "
        delta = event.get("delta") or event.get("event") or event
        if isinstance(delta, dict):
            if delta.get("type") == "thinking_delta" or "thinking" in delta:
                return str(delta.get("thinking") or "")
            inner = delta.get("delta")
            if isinstance(inner, dict) and (inner.get("type") == "thinking_delta" or "thinking" in inner):
                return str(inner.get("thinking") or "")
        return ""
    delta = getattr(event, "delta", None)
    if delta is not None:
        return str(getattr(delta, "thinking", None) or "")
    return ""


def _delta_text(event) -> str:
    if event is None:
        return ""
    if isinstance(event, dict):
        delta = event.get("delta") or event.get("event") or event
        if isinstance(delta, dict):
            return delta.get("text") or (delta.get("delta") or {}).get("text") or ""
        return ""
    delta = getattr(event, "delta", None)
    if delta is not None:
        return getattr(delta, "text", None) or ""
    return ""
