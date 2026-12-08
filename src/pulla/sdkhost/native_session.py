"""Lifecycle and I/O adapter for one live Claude Agent SDK session.

Claude owns message scheduling, tools, transcripts, compaction, and
resume. This adapter keeps one client alive across a turn so that:

- AnyIO task groups are opened and closed in the same asyncio task.
- Mid-turn user supplements queue safely and flush as normal user queries on
  the next native response boundary (or immediately when only background tasks
  are still running), without interrupting active tools.
- Native background tasks (``task_started`` / ``task_progress`` /
  ``task_updated`` / ``task_notification``) keep the stream alive until every
  task finishes and can be stopped individually via ``stop_task``.
- Global ``interrupt()`` stops active background tasks as well as the
  foreground turn.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

from pulla.harness.runtime import TurnInputClosed

TERMINAL_TASK_STATES = frozenset({"completed", "failed", "stopped", "killed"})
TASK_SUBTYPES = frozenset({"task_started", "task_progress", "task_notification", "task_updated"})


def _msg_type(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("type") or "")
    return message.__class__.__name__


def _msg_attr(message: Any, key: str, default: Any = None) -> Any:
    if isinstance(message, dict):
        return message.get(key, default)
    return getattr(message, key, default)


class NativeSession:
    """Wrap one SDK client (or compatible test double) with live supplement & task tracking."""

    def __init__(
        self,
        client: Any,
        *,
        initial_session_id: str | None = None,
        on_input: Callable[[str, str], Awaitable[None] | None] | None = None,
        prepare_input: Callable[[str], str] | None = None,
    ) -> None:
        self.client = client
        self._entered: Any = client
        self.session_id: str | None = initial_session_id
        self.tasks: dict[str, dict[str, Any]] = {}
        self._owner: asyncio.Task | None = None
        self._ready: asyncio.Future | None = None
        self._close = asyncio.Event()
        self._input_lock = asyncio.Lock()
        self._pending_inputs: set[str] = set()
        self._waiting_result = False
        self._supplements: deque[tuple[str, str]] = deque()
        self._on_input = on_input
        self._prepare_input = prepare_input
        self._receiving = False
        self.accepting_input = False
        self._use_owner_lifecycle = callable(getattr(client, "connect", None)) and callable(
            getattr(client, "disconnect", None)
        )

    @property
    def connected(self) -> bool:
        if self._use_owner_lifecycle:
            return self._owner is not None and not self._owner.done() and not self._close.is_set()
        return self._entered is not None and not self._close.is_set()

    @property
    def active_tasks(self) -> list[dict[str, Any]]:
        return [
            dict(task)
            for task in self.tasks.values()
            if task.get("status") not in TERMINAL_TASK_STATES
        ]

    async def _notify_input(self, input_id: str, state: str) -> None:
        if self._on_input is None or not input_id:
            return
        maybe = self._on_input(input_id, state)
        if asyncio.iscoroutine(maybe):
            await maybe

    async def connect(self) -> None:
        if self._use_owner_lifecycle:
            if self._owner is None:
                self._ready = asyncio.get_running_loop().create_future()
                self._owner = asyncio.create_task(self._own_client(), name="pulla-sdk-session")
            assert self._ready is not None
            await asyncio.shield(self._ready)
            if not self.connected:
                raise RuntimeError("SDK session is closed; reconnect using its native checkpoint")
            return
        if hasattr(self.client, "__aenter__"):
            self._entered = await self.client.__aenter__()

    async def _own_client(self) -> None:
        assert self._ready is not None
        try:
            await self.client.connect()
            self._entered = self.client
            self._ready.set_result(None)
            await self._close.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            else:
                raise
        finally:
            self.accepting_input = False
            try:
                await self.client.disconnect()
            except BaseException:
                pass

    async def query(self, prompt: str) -> None:
        async with self._input_lock:
            if not self.connected:
                raise RuntimeError("SDK session is not connected")
            await self._write_input(prompt)
            self.accepting_input = True

    async def supplement(self, prompt: str, *, input_id: str = "") -> dict[str, Any]:
        """Queue user input at the next native response boundary without interruption."""
        text = (prompt or "").strip()
        if not text:
            raise ValueError("补充内容不能为空")
        input_id = input_id or uuid4().hex
        async with self._input_lock:
            if not self.accepting_input or not self.connected:
                raise TurnInputClosed("本轮已结束，补充未发送；请作为下一条消息发送")
            self._supplements.append((input_id, text))
            if not self._waiting_result and not self._pending_inputs:
                await self._flush_supplement()
                return {"input_id": input_id, "state": "delivered"}
            await self._notify_input(input_id, "queued")
            return {"input_id": input_id, "state": "queued"}

    async def cancel_supplement(self, input_id: str) -> bool:
        async with self._input_lock:
            for queued in self._supplements:
                if queued[0] == input_id:
                    self._supplements.remove(queued)
                    await self._notify_input(input_id, "cancelled")
                    return True
            return False

    async def _flush_supplement(self) -> bool:
        if not self._supplements:
            return False
        input_id, text = self._supplements.popleft()
        await self._write_input(text)
        await self._notify_input(input_id, "delivered")
        return True

    async def _reject_supplements(self) -> None:
        while self._supplements:
            input_id, _ = self._supplements.popleft()
            await self._notify_input(input_id, "rejected")

    async def _write_input(self, prompt: str) -> None:
        if self._prepare_input is not None:
            prompt = self._prepare_input(prompt)
        identity = str(uuid4())
        target = self._entered
        if self._use_owner_lifecycle:
            async def identified():
                self._pending_inputs.add(identity)
                self._waiting_result = True
                yield {"type": "user", "message": {"role": "user", "content": prompt}, "uuid": identity}

            try:
                res = target.query(identified())
                if asyncio.iscoroutine(res):
                    await res
                return
            except TypeError:
                self._pending_inputs.discard(identity)
        self._waiting_result = True
        res = target.query(prompt)
        if asyncio.iscoroutine(res):
            await res

    def observe(self, message: Any) -> dict[str, Any] | None:
        """Observe one SDK message; returns normalized task dict when it's a task event."""
        typ = _msg_type(message)
        if typ in {"UserMessage", "user"}:
            uid = _msg_attr(message, "uuid")
            if uid and str(uid) in self._pending_inputs:
                self._pending_inputs.discard(str(uid))
                self._waiting_result = True
            return None
        if typ in {"ResultMessage", "result"}:
            sid = _msg_attr(message, "session_id") or _msg_attr(message, "sessionId")
            if sid:
                self.session_id = str(sid)
            return None
        if typ in {"SystemMessage", "system"}:
            data = _msg_attr(message, "data") or {}
            if not isinstance(data, dict):
                data = {}
            sid = data.get("session_id") or _msg_attr(message, "session_id")
            if sid:
                self.session_id = str(sid)
            subtype = str(_msg_attr(message, "subtype") or data.get("subtype") or "")
            if subtype not in TASK_SUBTYPES:
                return None
            task_id = str(data.get("task_id") or _msg_attr(message, "task_id") or "")
            if not task_id:
                return None
            default_status = "running"
            if subtype == "task_notification":
                default_status = str(data.get("status") or "completed")
            task = self.tasks.setdefault(task_id, {"task_id": task_id, "status": default_status})
            for key, value in data.items():
                if value is not None and key != "patch":
                    task[key] = value
            patch = data.get("patch")
            if isinstance(patch, dict):
                for key, value in patch.items():
                    if value is not None:
                        task[key] = value
            task["subtype"] = subtype
            if task.get("status") in {"completed", "failed"}:
                # Native CLI feeds completed task notifications back into the
                # model and emits another ResultMessage. Wait for it so the
                # synthesis is not stranded.
                self._waiting_result = True
            return dict(task)
        return None

    async def receive_response(self) -> AsyncIterator[Any]:
        if self._receiving:
            raise RuntimeError("Only one consumer may read a native SDK session")
        self._receiving = True
        if not self._waiting_result:
            self._waiting_result = True
            self.accepting_input = True
        target = self._entered
        has_raw_stream = callable(getattr(target, "receive_messages", None))
        try:
            if has_raw_stream and self._use_owner_lifecycle:
                stream = target.receive_messages()
                if asyncio.iscoroutine(stream):
                    stream = await stream
                async for message in stream:
                    self.observe(message)
                    yield message
                    async with self._input_lock:
                        if _msg_type(message) in {"ResultMessage", "result"}:
                            self._waiting_result = False
                            is_error = bool(_msg_attr(message, "is_error", False))
                            deferred = _msg_attr(message, "deferred_tool_use")
                            if is_error or deferred is not None:
                                self.accepting_input = False
                                await self._reject_supplements()
                                return
                            await self._flush_supplement()
                        if (
                            not self._waiting_result
                            and not self._pending_inputs
                            and not self.active_tasks
                            and not self._supplements
                        ):
                            self.accepting_input = False
                            return
                return

            # Compatibility path for clients exposing receive_response() per query.
            while True:
                receive = getattr(target, "receive_response", None) or getattr(target, "receive_messages", None)
                if receive is None:
                    raise RuntimeError("SDK client has no event stream")
                stream = receive()
                if asyncio.iscoroutine(stream):
                    stream = await stream
                errored = False
                async for message in stream:
                    self.observe(message)
                    yield message
                    if _msg_type(message) in {"ResultMessage", "result"}:
                        if bool(_msg_attr(message, "is_error", False)):
                            errored = True
                async with self._input_lock:
                    self._waiting_result = False
                    if errored:
                        self.accepting_input = False
                        await self._reject_supplements()
                        return
                    flushed = await self._flush_supplement()
                    if not flushed:
                        self.accepting_input = False
                        return
        finally:
            self._receiving = False
            self.accepting_input = False

    async def interrupt(self) -> None:
        self.accepting_input = False
        await self._reject_supplements()
        stop_fn = getattr(self._entered, "stop_task", None)
        if callable(stop_fn):
            await asyncio.gather(
                *(self._call_maybe_async(stop_fn, task["task_id"]) for task in self.active_tasks),
                return_exceptions=True,
            )
        interrupt_fn = getattr(self._entered, "interrupt", None)
        if callable(interrupt_fn):
            try:
                await asyncio.wait_for(self._call_maybe_async(interrupt_fn), timeout=2)
            except Exception:
                pass

    async def stop_task(self, task_id: str) -> dict[str, Any]:
        active_ids = {task["task_id"] for task in self.active_tasks}
        if task_id not in active_ids:
            raise ValueError("后台任务已结束或不属于当前会话")
        stop_fn = getattr(self._entered, "stop_task", None)
        if not callable(stop_fn):
            raise RuntimeError("当前运行时不支持单独停止后台任务")
        await self._call_maybe_async(stop_fn, task_id)
        if task_id in self.tasks:
            self.tasks[task_id]["status"] = "stopped"
        return {"ok": True, "task_id": task_id}

    @staticmethod
    async def _call_maybe_async(fn, *args, **kwargs):
        res = fn(*args, **kwargs)
        if asyncio.iscoroutine(res):
            return await res
        return res

    async def disconnect(self) -> None:
        self.accepting_input = False
        await self._reject_supplements()
        self._close.set()
        if self._use_owner_lifecycle:
            if self._owner is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self._owner), timeout=5)
                except BaseException:
                    pass
            return
        if self.client is not None and hasattr(self.client, "__aexit__"):
            try:
                await asyncio.wait_for(self.client.__aexit__(None, None, None), timeout=5)
            except BaseException:
                pass

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_):
        await self.disconnect()
